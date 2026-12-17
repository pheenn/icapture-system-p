"""One detector's active runtime, failover and bounded, warm-up-free timings."""
from collections import deque
import math
from statistics import median
from threading import Lock
import time

import numpy as np

from utils.logger import get_logger
from utils.run_metadata import fingerprint

logger = get_logger('inference_runtime')
_STAGES = ('preprocess', 'inference', 'postprocess', 'total')


def _openvino_details(model, device):
    """Report the compiled target and precision hint, not IR weight storage."""
    engine = model.predictor.model.ov_compiled_model
    devices = engine.get_property('EXECUTION_DEVICES')
    if not isinstance(devices, (tuple, list)) or len(devices) != 1:
        raise ValueError('OpenVINO did not confirm a single execution device')
    target = str(devices[0]).lower()
    requested = device.split(':', 1)[1]
    if target != requested and not target.startswith(requested + '.'):
        raise ValueError(f'OpenVINO selected {target} instead of {requested}')
    try:
        hint = str(engine.get_property('INFERENCE_PRECISION_HINT')).lower()
    except Exception:
        hint = ''
    precision = next((name for token, name in (
        ('bfloat16', 'bf16'), ('bf16', 'bf16'), ('float16', 'fp16'),
        ('f16', 'fp16'), ('float32', 'fp32'), ('f32', 'fp32'))
        if token in hint), None)
    return target, precision


class InferenceRuntime:
    """Shared lifecycle for the two local detectors, each owned by one worker."""

    def _init_runtime(self, label, image_size):
        self._label = label
        self.image_size = int(image_size)
        self._stats_lock = Lock()
        self._timings = deque(maxlen=240)
        self._source_sha256 = self._loaded_sha256 = None
        self._calls = self._errors = self._fallbacks = 0
        self._deactivate()

    def _deactivate(self):
        with self._stats_lock:
            self.model = self.device = self.precision = self.weights_precision = None
            self._execution_device = None
            self._loaded_sha256 = None
            self.backend = 'unavailable'
            self._accelerated = False
            self._timings.clear()

    def _activate(self, model, backend, device, *, accelerated=False,
                  weights_precision=None, artifact=None, **kwargs):
        """Only advertise a model after warm-up, shape and label validation pass."""
        size = self.image_size
        model(np.zeros((size, size, 3), dtype=np.uint8),
              imgsz=size, device=device, verbose=False, **kwargs)
        self._validate_model(model)
        target, precision = device, 'fp32'
        if backend.startswith('openvino-'):
            target, precision = _openvino_details(model, device)
        elif backend == 'onnxruntime-cpu':
            onnx_input = model.predictor.model.session.get_inputs()[0]
            precision = 'fp16' if onnx_input.type == 'tensor(float16)' else 'fp32'
            shape = onnx_input.shape
            if len(shape) != 4 or any(isinstance(d, int) and d != expected
                                      for d, expected in zip(shape, (1, 3, size, size))):
                raise ValueError('Unexpected ONNX input shape')
            if accelerated and any(isinstance(d, int) for d in shape[2:]):
                raise ValueError('Motorcycle ONNX must support both dynamic spatial dimensions')
        if accelerated and self._label == 'motorcycle':
            # Ultralytics only applies the PyTorch minimum-rectangle letterbox
            # to exported models when their dynamic flag is set.
            if not model.predictor.model.dynamic:
                raise ValueError('Motorcycle export requires dynamic spatial dimensions')
        loaded = fingerprint(artifact) if artifact else self._source_sha256
        with self._stats_lock:
            self._loaded_sha256 = loaded
            self.model, self.backend, self.device = model, backend, device
            self._execution_device = target
            self.precision, self.weights_precision = precision, weights_precision
            self._accelerated = accelerated
            self._timings.clear()
            self.error = None
        logger.info('%s model ready using %s (%s)', self._label, backend, target)

    def _fallback(self, exc):
        logger.warning('%s acceleration failed, loading original model: %s',
                       self._label, exc)
        with self._stats_lock:
            self._fallbacks += 1
        self._deactivate()
        self._load_reference()

    def _start_runtime(self):
        try:
            source = getattr(self, 'model_path', None) or getattr(self, 'config', {}).get('model')
            self._source_sha256 = fingerprint(source)
            try:
                if self._load_accelerated():
                    return
            except Exception as exc:
                self._fallback(exc)
                return
            self._load_reference()
        except Exception as exc:
            self._deactivate()
            self.error = f'{self._label.capitalize()} model missing or incompatible'
            logger.error('Failed to load %s model: %s', self._label, exc)

    def _predict(self, frame, **kwargs):
        # Retry a failed accelerator exactly once with the same unmodified
        # source frame. Tracking and evidence handling happen only on return.
        for attempt in range(2):
            start = time.perf_counter()
            try:
                results = self.model(frame, imgsz=self.image_size, device=self.device,
                                     verbose=False, **kwargs)
            except Exception as exc:
                with self._stats_lock:
                    self._errors += 1
                if attempt or not self._accelerated:
                    raise
                self._fallback(exc)
                continue
            sample = {'total': (time.perf_counter() - start) * 1000}
            speed = getattr(results[0], 'speed', None) if results else None
            if isinstance(speed, dict):
                for stage in _STAGES[:-1]:
                    value = speed.get(stage)
                    if isinstance(value, (float, int)) and math.isfinite(value) and value >= 0:
                        sample[stage] = value
            with self._stats_lock:
                self._calls += 1
                self._timings.append(sample)
            return results

    def runtime_stats(self):
        with self._stats_lock:
            samples = tuple(self._timings)
            stats = dict(backend=self.backend, device=self._execution_device,
                         precision=self.precision, weights_precision=self.weights_precision,
                         image_size=self.image_size, calls=self._calls, errors=self._errors,
                         fallbacks=self._fallbacks, source_sha256=self._source_sha256,
                         loaded_sha256=self._loaded_sha256)
            stats['precision_source'] = (
                None if not self.precision else
                'runtime_hint' if self.backend.startswith('openvino-') else 'input_dtype')
        last, med, p95 = {}, {}, {}
        for stage in _STAGES:
            values = sorted(sample[stage] for sample in samples if stage in sample)
            last[stage] = (round(samples[-1][stage], 3)
                           if samples and stage in samples[-1] else None)
            med[stage] = round(median(values), 3) if values else None
            p95[stage] = round(values[math.ceil(.95 * len(values)) - 1], 3) if values else None
        stats.update(last_ms=last, median_ms=med, p95_ms=p95)
        return stats
