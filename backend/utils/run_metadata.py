"""Record measured inference state without model paths, input names or credentials."""
from collections import Counter, deque
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import file_digest, sha256
from importlib import metadata
import json
from pathlib import Path
from threading import Lock

from config import (MOTORCYCLE_GATE_CONFIG, OPENVINO_CONFIG, PERFORMANCE_CONFIG,
                    TEMP_BYPASS_MOTORCYCLE_GATE, TEMP_FORCE_RECORDED_VIOLATION_TYPE, YOLO_CONFIG)


def fingerprint(source):
    """Direct file SHA-256 or a deterministic digest of an OpenVINO export."""
    if not source:
        return None
    path = Path(source)
    if path.is_file():
        with path.open('rb') as stream:
            return file_digest(stream, 'sha256').hexdigest()
    if path.is_dir():
        members = {p.name: fingerprint(p) for p in sorted(path.iterdir())
                   if p.suffix in {'.bin', '.xml', '.yaml'} and p.is_file()}
        if members:
            return sha256(json.dumps(members, sort_keys=True).encode()).hexdigest()
    return None


@lru_cache(maxsize=1)
def _versions():
    versions = {}
    for package in ('torch', 'ultralytics', 'onnxruntime', 'openvino', 'opencv-python', 'av'):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            pass
    return versions


def _snapshot(detectors):
    result = {}
    for name, detector in detectors.items():
        if callable(getattr(type(detector), 'runtime_stats', None)):
            stats = detector.runtime_stats()
            result[name] = {key: stats.get(key) for key in (
                'backend', 'device', 'precision', 'weights_precision', 'image_size',
                'source_sha256', 'loaded_sha256', 'calls', 'errors', 'fallbacks')}
    return result


class RunMetadata:
    def __init__(self, helmet, gate, *, fps=None, drops=None):
        self.detectors = {'helmet': getattr(helmet, 'local_detector', helmet), 'motorcycle': gate}
        self.started = datetime.now(timezone.utc).isoformat()
        self.initial = _snapshot(self.detectors)
        self.drops = Counter(drops or {})
        self.settings = dict(performance=dict(PERFORMANCE_CONFIG),
                             requested_fps=fps or PERFORMANCE_CONFIG['processing_fps'],
                             helmet={k: v for k, v in YOLO_CONFIG.items() if k != 'model_path'},
                             gate={k: v for k, v in MOTORCYCLE_GATE_CONFIG.items() if k != 'model'},
                             openvino={k: v for k, v in OPENVINO_CONFIG.items() if not k.endswith('_dir')},
                             gate_bypass=TEMP_BYPASS_MOTORCYCLE_GATE,
                             recorded_type=TEMP_FORCE_RECORDED_VIOLATION_TYPE)
        self._lock = Lock()
        self._samples = deque(maxlen=64)
        self.count = 0

    def sample(self, timestamp):
        with self._lock:
            self._samples.append(round(float(timestamp), 6))
            self.count += 1

    def report(self, drops=None):
        current = _snapshot(self.detectors)
        for name, model in current.items():
            before = self.initial[name]
            for key in ('calls', 'errors', 'fallbacks'):
                model[key + '_during_run'] = (model[key] or 0) - (before[key] or 0)
        with self._lock:
            return dict(started_utc=self.started, versions=_versions(), settings=self.settings,
                        initial=self.initial, final=current, samples=self.count,
                        last_sample_times=list(self._samples),
                        drops=dict(Counter(drops or {}) - self.drops))
