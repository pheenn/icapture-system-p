import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np

from modules import helmet_detection
from modules.motorcycle_detector import MotorcycleDetector
from utils import openvino_backend


class SessionOptions:
    intra_op_num_threads = 0
    inter_op_num_threads = 0


class Session:
    created = []

    def __init__(self, path_or_bytes, sess_options=None, providers=None,
                 provider_options=None, **kwargs):
        self.options = sess_options
        self.providers = providers
        Session.created.append(self)


class OnnxRuntime:
    SessionOptions = SessionOptions
    InferenceSession = Session


class InferenceRuntimeTests(TestCase):
    def test_onnx_session_is_limited_before_a_model_loads(self):
        fake = OnnxRuntime()
        original = helmet_detection._onnx_thread_limit
        try:
            with patch.dict(sys.modules, {'onnxruntime': fake}):
                helmet_detection.limit_onnx_threads(3)
                session = fake.InferenceSession('model.onnx', providers=['CPUExecutionProvider'])
            self.assertEqual(session.options.intra_op_num_threads, 3)
            self.assertEqual(session.options.inter_op_num_threads, 1)
            self.assertEqual(session.providers, ['CPUExecutionProvider'])
            self.assertTrue(fake._icapture_limited)
        finally:
            helmet_detection._onnx_thread_limit = original

    def test_interop_setting_is_applied_without_nesting_factories(self):
        fake = OnnxRuntime()
        with patch.dict(sys.modules, {'onnxruntime': fake}), \
                patch.dict(helmet_detection.PERFORMANCE_CONFIG, {'onnx_inter_threads': 2}), \
                patch.object(helmet_detection, '_onnx_thread_limit', None):
            helmet_detection.limit_onnx_threads(1)
            factory = fake.InferenceSession
            helmet_detection.limit_onnx_threads(4)
            self.assertIs(factory, fake.InferenceSession)
            session = fake.InferenceSession('a.onnx')
            self.assertEqual(session.options.intra_op_num_threads, 4)
            self.assertEqual(session.options.inter_op_num_threads, 2)


def model(names):
    detector = MagicMock(task='detect', names=names)
    detector.return_value = []
    engine = detector.predictor.model
    engine.dynamic = True
    engine.session.get_inputs.return_value = [
        SimpleNamespace(type='tensor(float)', shape=[1, 3, 640, 640])]
    engine.ov_compiled_model.get_property.side_effect = {
        'EXECUTION_DEVICES': ['GPU.0'], 'INFERENCE_PRECISION_HINT': 'f16'}.__getitem__
    return detector


class DetectorRecoveryTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pt = self.root / 'motorcycle.pt'
        self.onnx = self.root / 'helmet.onnx'
        self.pt.touch()
        self.onnx.touch()
        self.frame = np.zeros((360, 640, 3), dtype=np.uint8)
        self.bike_names = {0: 'person', 3: 'motorcycle'}
        self.head_names = {0: 'helmet', 1: 'no-helmet'}
        for mock in (
            patch('torch.cuda.is_available', return_value=False),
            patch.object(helmet_detection, 'limit_onnx_threads'),
            patch.object(openvino_backend, 'prepare_model', return_value=self.root),
            patch.object(openvino_backend, 'active_device', return_value='intel:gpu'),
            patch.dict('modules.motorcycle_detector.MOTORCYCLE_GATE_CONFIG',
                       model=str(self.pt), image_size=640),
            patch.dict(helmet_detection.PERFORMANCE_CONFIG, motorcycle_backend='auto'),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_failed_warmup_reloads_original_helmet_once(self):
        candidate, reference = model(self.head_names), model(self.head_names)
        candidate.side_effect = RuntimeError('kernel compile failed')
        with patch('ultralytics.YOLO', side_effect=[candidate, reference]) as load:
            detector = helmet_detection.HelmetDetector(model_path=self.onnx)
        self.assertIs(detector.model, reference)
        self.assertEqual(detector.backend, 'onnxruntime-cpu')
        self.assertEqual(load.call_args.args[0], str(self.onnx))
        self.assertEqual(detector.runtime_stats()['fallbacks'], 1)
        self.assertEqual(detector.runtime_stats()['calls'], 0)

    def test_wrong_class_or_implicit_device_redirect_reloads_original(self):
        bad_target = model(self.bike_names)
        bad_target.predictor.model.ov_compiled_model.get_property.return_value = ['CPU']
        bad_target.predictor.model.ov_compiled_model.get_property.side_effect = None
        for bad in (bad_target, model({3: 'truck'})):
            with self.subTest(target=bad), patch(
                    'ultralytics.YOLO', side_effect=[bad, model(self.bike_names)]) as load:
                detector = MotorcycleDetector()
                self.assertEqual(detector.backend, 'torch-cpu')
                self.assertEqual(load.call_args.args[0], str(self.pt))
                self.assertIsNone(detector.error)

    def test_runtime_error_retries_original_frame_once_and_stays_on_reference(self):
        candidate, reference = model(self.bike_names), model(self.bike_names)
        candidate.side_effect = [[], RuntimeError('GPU lost')]
        with patch('ultralytics.YOLO', side_effect=[candidate, reference]) as load:
            detector = MotorcycleDetector()
            self.assertEqual(detector.runtime_stats()['device'], 'gpu.0')
            self.assertEqual(detector.runtime_stats()['precision'], 'fp16')
            detector.detect_motorcycles(self.frame)
            self.assertIs(reference.call_args.args[0], self.frame)
            self.assertEqual(reference.call_args.kwargs['classes'], [3])
            self.assertEqual(reference.call_args.kwargs['conf'], detector.confidence)
            detector.detect_motorcycles(self.frame)
            self.assertEqual(load.call_count, 2)
            self.assertEqual(candidate.call_count, 2)
            self.assertEqual(reference.call_count, 3)
            self.assertEqual(detector.backend, 'torch-cpu')
            self.assertIsNone(detector.error)
            stats = detector.runtime_stats()
            self.assertEqual((stats['calls'], stats['errors'], stats['fallbacks']), (2, 1, 1))

    def test_failed_reference_leaves_no_backend_claim(self):
        candidate = model(self.head_names)
        candidate.side_effect = RuntimeError('compile failed')
        with patch('ultralytics.YOLO', side_effect=[candidate, RuntimeError('ORT failed')]):
            detector = helmet_detection.HelmetDetector(model_path=self.onnx)
        self.assertIsNone(detector.model)
        self.assertIsNotNone(detector.error)
        self.assertEqual(detector.runtime_stats()['backend'], 'unavailable')
        self.assertIsNone(detector.runtime_stats()['precision'])

    def test_onnx_path_requires_dynamic_letterbox(self):
        for dynamic in (True, False):
            candidate = model(self.bike_names)
            candidate.predictor.model.dynamic = dynamic
            candidate.predictor.model.session.get_inputs.return_value[0].shape = [
                'batch', 3, 'height', 'width']
            with patch.dict(helmet_detection.PERFORMANCE_CONFIG, motorcycle_backend='onnx'), \
                    patch.object(openvino_backend, 'prepare_onnx', return_value=self.onnx), \
                    patch('ultralytics.YOLO', side_effect=[candidate, model(self.bike_names)]):
                detector = MotorcycleDetector()
                self.assertEqual(detector.backend, 'onnxruntime-cpu' if dynamic else 'torch-cpu')

    def test_stats_track_measured_stages_and_exclude_warmup(self):
        candidate = model(self.head_names)
        with patch('ultralytics.YOLO', return_value=candidate):
            detector = helmet_detection.HelmetDetector(model_path=self.onnx)
        self.assertEqual(detector.runtime_stats()['calls'], 0)
        for index in range(1, 242):
            candidate.return_value = [SimpleNamespace(boxes=None, speed={
                'preprocess': 1.25, 'inference': index, 'postprocess': float('nan')})]
            detector.detect_helmets(self.frame)
        stats = detector.runtime_stats()
        self.assertEqual(stats['calls'], 241)
        self.assertEqual(stats['last_ms']['inference'], 241)
        self.assertEqual(stats['median_ms']['inference'], 121.5)
        self.assertEqual(stats['p95_ms']['inference'], 229)
        self.assertEqual(stats['p95_ms']['preprocess'], 1.25)
        self.assertIsNone(stats['p95_ms']['postprocess'])
        self.assertGreaterEqual(stats['last_ms']['total'], 0)
