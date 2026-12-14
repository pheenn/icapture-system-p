import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.helmet_detection import HelmetDetector, normalize_model_class
from modules.motorcycle_detector import MotorcycleDetector


class LocalModelTests(unittest.TestCase):
    def test_missing_checkpoint_cannot_fall_back_to_generic_yolo(self):
        with patch('ultralytics.YOLO') as yolo:
            detector = HelmetDetector(model_path='/missing/helmet.pt')
            self.assertIsNone(detector.model)
            self.assertFalse(yolo.called)

    def test_incompatible_labels_disable_detector(self):
        with tempfile.TemporaryDirectory() as folder, patch('ultralytics.YOLO') as yolo:
            model = Path(folder) / 'best.pt'
            model.touch()
            yolo.return_value.task = 'detect'
            for labels in ({0: 'person', 1: 'bicycle'}, {0: 'helmet'}, {0: '0', 1: '1'}):
                yolo.return_value.names = labels
                self.assertIsNone(HelmetDetector(model_path=model).model)

    def test_spaces_in_real_labels(self):
        self.assertEqual(normalize_model_class(' No Helmet '), 'no_helmet')
        self.assertEqual(normalize_model_class('With Helmet'), 'with_helmet')

    def test_wrong_motorcycle_class_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder, patch('ultralytics.YOLO') as yolo:
            model = Path(folder) / 'bike.pt'
            model.touch()
            yolo.return_value.task = 'detect'
            yolo.return_value.names = {3: 'car'}
            with patch.dict('modules.motorcycle_detector.MOTORCYCLE_GATE_CONFIG', model=str(model)):
                self.assertIsNone(MotorcycleDetector().model)

    def test_downloader_rejects_corrupt_and_preserves_existing_files(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('setup_models'), 'No verified installer')
        from setup_models import fetch_checked
        with tempfile.TemporaryDirectory() as folder:
            origin = Path(folder) / 'source'
            origin.write_bytes(b'checkpoint')
            target = Path(folder) / 'weights'
            with self.assertRaises(ValueError):
                fetch_checked(origin.as_uri(), '0' * 64, target)
            self.assertFalse(target.exists())
            digest = hashlib.sha256(b'checkpoint').hexdigest()
            fetch_checked(origin.as_uri(), digest, target)
            self.assertEqual(target.read_bytes(), b'checkpoint')
            target.write_bytes(b'my custom model')
            with self.assertRaises(FileExistsError):
                fetch_checked(origin.as_uri(), digest, target)
            self.assertEqual(target.read_bytes(), b'my custom model')
