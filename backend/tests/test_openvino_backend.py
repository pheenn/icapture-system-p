import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from utils import openvino_backend


class FakeCore:
    def __init__(self):
        self.available_devices = ['CPU', 'GPU']
        self.properties = {}

    def set_property(self, properties):
        self.properties.update(properties)


def fake_openvino(devices=('CPU', 'GPU')):
    module = types.ModuleType('openvino')
    module.__version__ = '2025.4.1'
    module.Core = lambda: FakeCore()
    if devices is not None:
        def core():
            value = FakeCore()
            value.available_devices = list(devices)
            return value
        module.Core = core
    return module


class OpenVinoBackendTests(unittest.TestCase):
    def test_disabled_switch_never_selects_openvino(self):
        with patch.dict(openvino_backend.OPENVINO_CONFIG, {'enabled': 'false'}):
            self.assertIsNone(openvino_backend.active_device())

    def test_gpu_is_preferred_when_present(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                sys.modules, {'openvino': fake_openvino()}), patch.dict(
                openvino_backend.OPENVINO_CONFIG, {
                    'enabled': 'auto', 'device': 'GPU',
                    'cache_dir': Path(folder) / 'cache',
                    'compile_cache': True}):
            self.assertEqual(openvino_backend.active_device(), 'intel:gpu')

    def test_cpu_is_opt_in(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                sys.modules, {'openvino': fake_openvino(('CPU',))}), patch.dict(
                openvino_backend.OPENVINO_CONFIG, {
                    'enabled': 'auto', 'device': 'CPU',
                    'cache_dir': Path(folder) / 'cache',
                    'allow_cpu': False}):
            self.assertIsNone(openvino_backend.active_device())
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                sys.modules, {'openvino': fake_openvino(('CPU',))}), patch.dict(
                openvino_backend.OPENVINO_CONFIG, {
                    'enabled': 'auto', 'device': 'CPU',
                    'cache_dir': Path(folder) / 'cache',
                    'allow_cpu': True}):
            self.assertEqual(openvino_backend.active_device(), 'intel:cpu')

    def test_compile_cache_is_installed_once(self):
        ov = fake_openvino()
        original = ov.Core
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, {
                'openvino': ov}), patch.dict(
                openvino_backend.OPENVINO_CONFIG, {
                    'compile_cache': True, 'cache_dir': Path(folder) / 'cache'}):
            openvino_backend._install_compile_cache(ov)
            first = ov.Core
            openvino_backend._install_compile_cache(ov)
            self.assertIs(ov.Core, first)
            self.assertIsNot(ov.Core, original)
            core = ov.Core()
            self.assertEqual(core.properties['CACHE_DIR'], str(Path(folder) / 'cache'))

    @patch.object(openvino_backend, 'version', return_value='test')
    def test_existing_generated_model_is_reused_without_conversion(self, version):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'helmet.onnx'
            source.write_bytes(b'0' * 2048)
            identity = openvino_backend._identity(source, 640, 'fp16')
            target = openvino_backend._cache_path(root, 'helmet', identity)
            target.mkdir()
            files = ['helmet.xml', 'helmet.bin', 'metadata.yaml']
            for name in files:
                (target / name).write_bytes(b'fixture')
            openvino_backend._write_manifest(target, identity, files)
            with patch.object(openvino_backend, 'active_device',
                              return_value='intel:gpu'), patch.dict(
                    openvino_backend.OPENVINO_CONFIG, {
                        'model_dir': root, 'auto_convert': False, 'precision': 'fp16'}):
                result = openvino_backend.prepare_model(
                    source, 'helmet', 640)
            self.assertEqual(result, target)
            (target / 'helmet.bin').write_bytes(b'corrupt')
            self.assertFalse(openvino_backend._valid_model(target, identity, files))
            (target / 'helmet.bin').unlink()
            self.assertFalse(openvino_backend._valid_model(target, identity, files))

    def test_same_size_and_timestamp_checkpoint_change_invalidates_export(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'original.pt'
            source.write_bytes(b'checkpoint.1')
            stat = source.stat()
            first = openvino_backend._identity(source, 640, None)
            source.write_bytes(b'checkpoint.2')
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            second = openvino_backend._identity(source, 640, None)
            self.assertNotEqual(first, second)
            self.assertNotEqual(openvino_backend._cache_path(source.parent, 'bike', first),
                                openvino_backend._cache_path(source.parent, 'bike', second))

    def test_lock_failure_never_writes_a_bundle(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                openvino_backend.OPENVINO_CONFIG, {'model_dir': Path(folder)}), patch(
                    'filelock.FileLock', side_effect=TimeoutError):
            source = Path(folder) / 'original.pt'
            source.write_bytes(b'checkpoint')
            build = MagicMock()
            with self.assertRaises(TimeoutError):
                openvino_backend._prepare_bundle(
                    source, 'bike', openvino_backend._identity(source, 640, None),
                    ['bike.onnx'], build)
            build.assert_not_called()

    def test_requested_gpu_must_exist(self):
        with patch.object(openvino_backend, '_import_openvino', return_value=fake_openvino()), \
                patch.object(openvino_backend, 'available_devices', return_value=['GPU.0']), \
                patch.dict(openvino_backend.OPENVINO_CONFIG,
                           {'enabled': 'true', 'device': 'GPU.1'}):
            self.assertIsNone(openvino_backend.active_device())
            openvino_backend.OPENVINO_CONFIG['device'] = 'GPU'
            self.assertEqual(openvino_backend.active_device(), 'intel:gpu.0')
            openvino_backend.OPENVINO_CONFIG['enabled'] = 'unrecognized'
            self.assertIsNone(openvino_backend.active_device())

    def test_dynamic_export_is_staged_and_reused_without_touching_sibling_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                openvino_backend.OPENVINO_CONFIG, {'model_dir': Path(folder) / 'generated'}):
            source = Path(folder) / 'original.pt'
            sibling = source.with_suffix('.onnx')
            source.write_bytes(b'original')
            sibling.write_bytes(b'unrelated')
            labels = {0: 'person', 3: 'motorcycle'}

            def export(**kwargs):
                copied = Path(yolo.call_args.args[0])
                self.assertNotEqual(copied.parent, source.parent)
                self.assertEqual(copied.read_bytes(), source.read_bytes())
                self.assertTrue(kwargs['dynamic'])
                self.assertFalse(kwargs['simplify'])
                result = copied.with_suffix('.onnx')
                result.write_bytes(b'generated')
                return result

            with patch('ultralytics.YOLO') as yolo, patch.object(
                    openvino_backend, '_onnx_metadata', return_value=(labels, 32)):
                yolo.return_value.names = labels
                yolo.return_value.export.side_effect = export
                first = openvino_backend.prepare_onnx(source, 'motorcycle', 416)
                second = openvino_backend.prepare_onnx(source, 'motorcycle', 416)
                self.assertEqual(first, second)
                self.assertEqual(first.read_bytes(), b'generated')
                self.assertEqual(yolo.call_count, 1)
                self.assertEqual(sibling.read_bytes(), b'unrelated')
                self.assertEqual(source.read_bytes(), b'original')

    def test_conversion_rejects_fixed_spatial_dimensions_and_embedded_nms(self):
        import onnx
        from onnx import helper, TensorProto
        graph = helper.make_graph([], 'model', [helper.make_tensor_value_info(
            'images', TensorProto.FLOAT, ['batch', 3, 'height', 'width'])], [])
        model = helper.make_model(graph)
        metadata = {'names': "{0: 'person', 3: 'motorcycle'}", 'stride': '32',
                    'task': 'detect', 'args': "{'dynamic': True, 'nms': False}"}
        helper.set_model_props(model, metadata)
        with patch.object(onnx, 'load', return_value=model):
            names, stride = openvino_backend._onnx_metadata('candidate', 640, True)
            self.assertEqual((names[3], stride), ('motorcycle', 32))
            metadata['args'] = "{'dynamic': True, 'nms': True}"
            helper.set_model_props(model, metadata)
            with self.assertRaises(ValueError):
                openvino_backend._onnx_metadata('candidate', 640, True)
            metadata['args'] = "{'dynamic': True, 'nms': False}"
            helper.set_model_props(model, metadata)
            model.graph.input[0].type.tensor_type.shape.dim[2].dim_value = 640
            with self.assertRaises(ValueError):
                openvino_backend._onnx_metadata('candidate', 640, True)

    def test_tiny_test_checkpoint_never_triggers_conversion(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'bike.pt'
            source.touch()
            with patch.object(openvino_backend, 'active_device',
                              return_value='intel:gpu'):
                self.assertIsNone(openvino_backend.prepare_model(
                    source, 'motorcycle', 640))

    def test_helmet_detector_uses_openvino_gpu_backend(self):
        from modules.helmet_detection import HelmetDetector
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'helmet.onnx'
            source.write_bytes(b'0' * 2048)
            target = root / 'helmet_ov'
            target.mkdir()
            model = MagicMock()
            model.task = 'detect'
            model.names = {0: 'helmet', 1: 'no-helmet'}
            model.predictor.model.ov_compiled_model.get_property.return_value = ['GPU.0']
            with patch('modules.helmet_detection.openvino_backend.prepare_model',
                       return_value=target) as prepare, \
                    patch('modules.helmet_detection.openvino_backend.active_device',
                          return_value='intel:gpu'), \
                    patch('modules.helmet_detection.openvino_backend.'
                          'model_device_suffix', return_value='gpu'), \
                    patch('ultralytics.YOLO', return_value=model) as yolo:
                detector = HelmetDetector(model_path=str(source))
            self.assertEqual(detector.backend, 'openvino-gpu')
            self.assertEqual(detector.device, 'intel:gpu')
            self.assertEqual(prepare.call_args.args[1], 'helmet')
            yolo.assert_called_once_with(str(target), task='detect')
            self.assertEqual(model.call_args.kwargs['device'], 'intel:gpu')

    def test_motorcycle_detector_uses_openvino_gpu_backend(self):
        from modules.motorcycle_detector import MotorcycleDetector
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'yolov5su.pt'
            source.write_bytes(b'0' * 2048)
            target = root / 'motorcycle_ov'
            target.mkdir()
            model = MagicMock()
            model.task = 'detect'
            model.names = {0: 'person', 3: 'motorcycle'}
            model.predictor.model.ov_compiled_model.get_property.return_value = ['GPU.0']
            model.predictor.model.dynamic = True
            with patch.dict('modules.motorcycle_detector.MOTORCYCLE_GATE_CONFIG',
                            {'model': str(source)}), \
                    patch.dict('modules.motorcycle_detector.PERFORMANCE_CONFIG',
                               {'motorcycle_backend': 'auto'}), \
                    patch('modules.motorcycle_detector.openvino_backend.prepare_model',
                          return_value=target) as prepare, \
                    patch('modules.motorcycle_detector.openvino_backend.active_device',
                          return_value='intel:gpu'), \
                    patch('modules.motorcycle_detector.openvino_backend.'
                          'model_device_suffix', return_value='gpu'), \
                    patch('ultralytics.YOLO', return_value=model) as yolo:
                detector = MotorcycleDetector()
            self.assertEqual(detector.backend, 'openvino-gpu')
            self.assertEqual(detector.device, 'intel:gpu')
            self.assertEqual(prepare.call_args.args[1], 'motorcycle')
            yolo.assert_called_once_with(str(target), task='detect')
            self.assertEqual(model.call_args.kwargs['device'], 'intel:gpu')


if __name__ == '__main__':
    unittest.main()
