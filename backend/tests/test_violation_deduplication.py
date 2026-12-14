import unittest

from modules.violation_logic import DuplicationChecker


class ViolationDeduplicationTests(unittest.TestCase):
    def setUp(self):
        self.checker = DuplicationChecker(time_window=30, db_repository=None)
        self.checker.get_effective_cooldown = lambda: 30

    def test_post_ocr_plate_does_not_lose_pre_ocr_camera_key(self):
        self.checker.mark_logged(
            plate_number='Q3897C', camera_id='CAM-1', tracking_id=None)

        self.assertTrue(self.checker.is_duplicate(
            plate_number=None, camera_id='CAM-1', tracking_id=None))

    def test_mark_logged_records_all_available_identifiers(self):
        self.checker.mark_logged(
            plate_number='Q3897C', camera_id='CAM-1',
            tracking_id='CAM-1:TRACK-7')

        self.assertIn('Q3897C', self.checker.recent_violations)
        self.assertNotIn('CAM_CAM-1', self.checker.recent_violations)
        self.assertIn('CAM-1:TRACK-7', self.checker.recent_violations)

    def test_different_rider_ids_are_not_camera_wide_duplicates(self):
        self.checker.mark_logged(
            plate_number=None, camera_id='CAM-1', tracking_id='CAM-1:R1')

        self.assertFalse(self.checker.is_duplicate(
            plate_number=None, camera_id='CAM-1', tracking_id='CAM-1:R2'))


if __name__ == '__main__':
    unittest.main()
