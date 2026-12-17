import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from modules.plate_recognition import PlateRecognizer


class PlateEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.recognizer = PlateRecognizer.__new__(PlateRecognizer)
        self.recognizer.min_confidence = 0.5

    def test_uncertain_text_keeps_only_the_crop(self):
        reader = self.recognizer
        reader.plate_pattern = __import__('re').compile(r'^\d{3}[A-Z]{3}$')
        frame = np.zeros((70, 120, 3), np.uint8)
        reader._detect_plate_candidates = Mock(return_value=[(5, 5, 105, 44, .96, 'yolo')])
        for raw, confidence in [('529VXI', .49), ('529VX1', .95), ('AA1234', .9)]:
            reader.recognize_text = Mock(return_value=dict(raw_text=raw,
                                         text=reader.clean_plate_text(raw), confidence=confidence))
            result = reader.recognize_best_frame([frame], save_image_file=False)
            self.assertFalse(result['is_valid'])
            self.assertIsNone(result['plate_number'])
            self.assertEqual(result['plate_crop'].shape[:2], (44, 105))
        reader.recognize_text = Mock(side_effect=RuntimeError('OCR unavailable'))
        self.assertIn('plate_crop', reader.recognize_plate(frame))
        reader._detect_plate_candidates.return_value *= 2
        self.assertNotIn('plate_crop', reader.recognize_plate(frame))
        reader.recognize_text.assert_called_once()

    def test_conflicting_clear_readings_never_select_a_number(self):
        frame = np.zeros((40, 110, 3), np.uint8)
        self.recognizer.recognize_plate = Mock(side_effect=[
            dict(regions_found=1, is_valid=True, plate_number=text, confidence=.9, plate_crop=frame)
            for text in ('529VXL', '529VXI')])
        result = self.recognizer.recognize_best_frame([frame, frame], save_image_file=False)
        self.assertIsNone(result['plate_number'])
        self.assertFalse(result['is_valid'])
        self.assertIs(result['plate_crop'], frame)

    def test_aligned_plate_uses_both_words_and_rejects_extra_glyph(self):
        reader = self.recognizer
        plate = np.full((80, 180, 3), 238, np.uint8)
        for i, x in enumerate((19, 40, 61, 99, 120, 141)):
            y = 29 - i*2
            plate[y:y+31, x:x+13] = 50
        clean = reader._aligned_line(plate)
        self.assertIsNotNone(clean)
        # Measure whole glyphs. A tilted stem can have just one dark pixel
        # in its outermost column even when the row is perfectly level.
        centers = cv2.connectedComponentsWithStats((clean < 128).astype(np.uint8))[3][1:]
        self.assertEqual(len(centers), 6)
        self.assertLess(np.ptp(centers[:, 1]), 5)
        reader.ocr_ready = True
        reader._read_line = Mock(return_value=dict(raw_text='163 DEF', text='163DEF', confidence=.89))
        self.assertEqual(reader.recognize_text(plate)['text'], '163DEF')
        self.assertEqual(reader._read_line.call_count, 1)
        plate[18:49, 159:171] = 50
        self.assertIsNone(reader._aligned_line(plate))

    def test_plate_burst_keeps_best_candidate_despite_blurry_background(self):
        reader = self.recognizer
        reader.plate_pattern = __import__('re').compile(r'^\d{3}[A-Z]{3}$')
        images = [np.full((75, 190, 3), i, np.uint8) for i in range(9)]
        reader._detect_plate_candidates = Mock(side_effect=lambda f:
            [(5, 5, 108, 48, .86, 'yolo')] if f is images[-1] else [])
        reader.recognize_text = Mock(return_value=dict(raw_text='167 ZXX', text='167ZXX', confidence=.79))
        result = reader.recognize_best_frame(images, save_image_file=False)
        self.assertEqual(result['plate_number'], '167ZXX')
        self.assertIs(result['source_frame'], images[-1])
        self.assertEqual(reader._detect_plate_candidates.call_count, len(images))
        reader.recognize_text.assert_called_once()

    def test_saves_detected_crop_even_when_ocr_is_not_valid(self):
        frame = np.zeros((120, 240, 3), dtype=np.uint8)
        frame[30:70, 50:170] = 255
        self.recognizer._detect_plate_candidates = Mock(return_value=[
            (50, 30, 120, 40, 0.82, 'yolo')
        ])
        self.recognizer.recognize_text = Mock(return_value={
            'text': '', 'confidence': 0.0, 'raw_text': ''
        })
        self.recognizer.validate_philippine_format = Mock(return_value=False)
        self.recognizer.save_plate_image = Mock(return_value='/plate.jpg')

        result = self.recognizer.recognize_plate(
            frame, violation_code='V-1', save_image_file=True)

        self.assertFalse(result['is_valid'])
        self.assertEqual(result['plate_image_path'], '/plate.jpg')
        saved_crop = self.recognizer.save_plate_image.call_args.args[0]
        self.assertEqual(saved_crop.shape[:2], (40, 120))

    def test_best_frame_saves_returned_plate_crop_without_second_detection(self):
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        crop = np.ones((30, 90, 3), dtype=np.uint8)
        self.recognizer.recognize_plate = Mock(return_value={
            'plate_number': None,
            'confidence': 0.0,
            'is_valid': False,
            'plate_image_path': None,
            'regions_found': 1,
            'plate_detection_confidence': 0.75,
            'detection_source': 'yolo',
            'plate_crop': crop,
        })
        self.recognizer.save_plate_image = Mock(return_value='/best.jpg')

        result = self.recognizer.recognize_best_frame(
            [frame], violation_code='V-2', save_image_file=True)

        self.assertEqual(result['plate_image_path'], '/best.jpg')
        self.assertEqual(self.recognizer.recognize_plate.call_count, 1)
        self.assertIs(self.recognizer.save_plate_image.call_args.args[0], crop)

    def test_saves_full_plate_camera_frame_when_no_crop_is_detected(self):
        older = np.zeros((100, 200, 3), dtype=np.uint8)
        passing_motorcycle = older.copy()
        passing_motorcycle[20:80, 50:160] = 255
        newest = passing_motorcycle.copy()
        newest[20:80, 50:160] = 220
        self.recognizer.recognize_plate = Mock(return_value={
            'plate_number': None,
            'confidence': 0.0,
            'is_valid': False,
            'plate_image_path': None,
            'regions_found': 0,
            'plate_detection_confidence': 0.0,
            'detection_source': None,
        })
        self.recognizer.save_plate_image = Mock(return_value='/full.jpg')

        result = self.recognizer.recognize_best_frame(
            [newest, passing_motorcycle, older],
            violation_code='V-3', save_image_file=True)

        self.assertEqual(result['plate_image_path'], '/full.jpg')
        self.assertEqual(
            result['detection_source'], 'full_frame_motion_fallback')
        saved = self.recognizer.save_plate_image.call_args.args[0]
        self.assertEqual(saved.shape, passing_motorcycle.shape)

    def test_full_frame_selector_prefers_frame_with_largest_change(self):
        empty = np.zeros((80, 120, 3), dtype=np.uint8)
        vehicle = empty.copy()
        vehicle[15:70, 30:100] = 255

        selected = self.recognizer.select_full_frame_evidence(
            [empty.copy(), vehicle, empty.copy()])

        self.assertIs(selected, vehicle)

    def test_accepts_digits_first_motorcycle_plate(self):
        self.recognizer.plate_pattern = __import__('re').compile(
            r'^\d{3}[A-Z]{3}$')
        self.assertTrue(self.recognizer.validate_philippine_format('529-VXI'))

    def test_rejects_letters_first_plate(self):
        self.recognizer.plate_pattern = __import__('re').compile(
            r'^\d{3}[A-Z]{3}$')
        self.assertFalse(self.recognizer.validate_philippine_format('ABC1234'))

    def test_corrects_common_ocr_error_in_motorcycle_plate(self):
        self.assertEqual(self.recognizer.clean_plate_text('529-VX1'), '529VXI')


if __name__ == '__main__':
    unittest.main()
