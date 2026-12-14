import unittest
from unittest.mock import Mock, patch
import sys

import numpy as np

try:
    import cv2  # noqa: F401
except ImportError:
    sys.modules['cv2'] = Mock()

from modules.motorcycle_detector import MotorcycleDetector


class MotorcycleGateTests(unittest.TestCase):
    def setUp(self):
        self.detector = MotorcycleDetector.__new__(MotorcycleDetector)
        self.detector.config = {
            'allow_helmet_only_fallback': False,
            'minimum_rider_width': 48,
            'minimum_rider_height': 48,
            'minimum_rider_area_ratio': 0.0012,
            'maximum_head_to_motorcycle_gap_ratio': 1.50,
            'head_horizontal_margin_ratio': 0.25,
            'confirmation_confidence_threshold': 0.30,
            'low_confidence_min_relationship': 0.27,
            'recent_detection_max_age_seconds': 1.0,
        }
        self.detector.overlap_threshold = 0.15
        self.detector._recent_motorcycles = {}
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    @staticmethod
    def violation(confidence=0.70, bbox=None):
        return {
            'bbox': bbox or [200, 150, 300, 280],
            'confidence': confidence,
            'class_name': 'no_helmet',
            'is_violation': True,
        }

    def test_rejects_strong_detection_when_motorcycle_is_missed(self):
        self.detector.detect_motorcycles = Mock(return_value=[])

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation()], self.frame, camera_id='CAM-1')

        self.assertEqual(filtered, [])
        self.assertEqual(stats['violations_on_motorcycle'], 0)
        self.assertEqual(stats['violations_filtered_out'], 1)

    def test_recent_motorcycle_cannot_authorize_new_violation(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.8}
        with patch('modules.motorcycle_detector.time.monotonic', return_value=10.0):
            self.detector._remember_motorcycles('CAM-1', [motorcycle])

        self.detector.detect_motorcycles = Mock(return_value=[])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True, 'matched_motorcycle': motorcycle,
            'relationship_score': 0.8, 'method': 'above_motorcycle',
        })
        self.detector._confirm_moving_motorcycle = Mock(
            return_value=(True, 'moving_motorcycle_confirmed', 2, 0.02))

        with patch('modules.motorcycle_detector.time.monotonic', return_value=10.5):
            filtered, motorcycles, stats = (
                self.detector.filter_violations_by_motorcycle(
                    [self.violation()], self.frame, camera_id='CAM-1'))

        self.assertEqual(filtered, [])
        self.assertEqual(motorcycles, [motorcycle])
        self.assertTrue(stats['motorcycles_from_recent_history'])
        self.assertEqual(stats['violations_filtered_out'], 1)
        self.detector._confirm_moving_motorcycle.assert_not_called()

    def test_rejects_expired_motorcycle_history(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.8}
        with patch('modules.motorcycle_detector.time.monotonic', return_value=10.0):
            self.detector._remember_motorcycles('CAM-1', [motorcycle])
        self.detector.detect_motorcycles = Mock(return_value=[])

        with patch('modules.motorcycle_detector.time.monotonic', return_value=11.1):
            filtered, motorcycles, stats = (
                self.detector.filter_violations_by_motorcycle(
                    [self.violation()], self.frame, camera_id='CAM-1'))

        self.assertEqual(filtered, [])
        self.assertEqual(motorcycles, [])
        self.assertFalse(stats['motorcycles_from_recent_history'])

    def test_with_helmet_remains_non_violation_without_motorcycle(self):
        self.detector.detect_motorcycles = Mock(return_value=[])
        compliant = self.violation()
        compliant.update(class_name='with_helmet', is_violation=False)

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [compliant], self.frame, camera_id='CAM-1')

        self.assertEqual(filtered, [compliant])
        self.assertEqual(stats['violations_on_motorcycle'], 0)

    def test_cached_motorcycle_reuses_confirmed_motion_without_reobserving(self):
        motorcycle = {
            'bbox': [180, 250, 380, 500], 'confidence': 0.8,
            '_motion_confirmed': True,
            '_motion_method': 'moving_motorcycle_confirmed',
            '_motion_observations': 2,
            '_motion_ratio': 0.02,
        }
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True, 'matched_motorcycle': motorcycle,
            'relationship_score': 0.8, 'method': 'above_motorcycle',
        })
        self.detector._confirm_moving_motorcycle = Mock(
            side_effect=AssertionError('cached bbox must not be reobserved'))

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation()], self.frame, camera_id='CAM-1',
            motorcycles=[motorcycle])

        self.assertEqual(len(filtered), 1)
        self.assertEqual(stats['violations_on_motorcycle'], 1)

    def test_confirms_small_distant_motorcycle_movement(self):
        self.detector.config.update({
            'required_consecutive_frames': 2,
            'minimum_observation_seconds': 0.5,
            'minimum_motion_ratio': 0.003,
            'track_match_ratio': 0.25,
            'track_timeout_seconds': 4.0,
        })
        self.detector._motion_histories = {}
        frame = np.zeros((600, 800, 3), dtype=np.uint8)

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 10.6]):
            first = self.detector._confirm_moving_motorcycle(
                'CAM-1', [100, 200, 300, 400], frame.shape)
            second = self.detector._confirm_moving_motorcycle(
                'CAM-1', [104, 200, 304, 400], frame.shape)

        self.assertFalse(first[0])
        self.assertTrue(second[0])
        self.assertAlmostEqual(second[3], 0.004, places=3)

    def test_rejects_small_detection_even_with_high_confidence(self):
        self.detector.detect_motorcycles = Mock(return_value=[])

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation(0.90, [10, 10, 35, 35])], self.frame)

        self.assertEqual(filtered, [])
        self.assertEqual(stats['violations_filtered_out'], 1)

    def test_rejects_strong_detection_when_association_fails(self):
        motorcycle = {'bbox': [600, 400, 850, 650], 'confidence': 0.8}
        self.detector.detect_motorcycles = Mock(return_value=[motorcycle])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': False,
            'matched_motorcycle': None,
            'relationship_score': 0.0,
            'method': 'none',
        })

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation(0.68)], self.frame, camera_id='CAM-1')

        self.assertEqual(filtered, [])
        self.assertEqual(stats['violations_on_motorcycle'], 0)
        self.assertEqual(stats['violations_filtered_out'], 1)

    def test_rejects_low_confidence_motorcycle_candidate(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.22}
        self.detector.detect_motorcycles = Mock(return_value=[motorcycle])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True,
            'matched_motorcycle': motorcycle,
            'relationship_score': 0.24,
            'method': 'above_motorcycle',
        })

        filtered, motorcycles, stats = (
            self.detector.filter_violations_by_motorcycle(
                [self.violation()], self.frame, camera_id='CAM-1'))

        self.assertEqual(filtered, [])
        self.assertEqual(motorcycles, [motorcycle])
        self.assertEqual(stats['motorcycles_detected'], 1)
        self.assertEqual(stats['violations_filtered_out'], 1)

    def test_rejects_low_confidence_unmatched_detection(self):
        motorcycle = {'bbox': [600, 400, 850, 650], 'confidence': 0.8}
        self.detector.detect_motorcycles = Mock(return_value=[motorcycle])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': False,
            'matched_motorcycle': None,
            'relationship_score': 0.0,
            'method': 'none',
        })

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation(0.59)], self.frame, camera_id='CAM-1')

        self.assertEqual(filtered, [])
        self.assertEqual(stats['violations_filtered_out'], 1)

    def test_accepts_low_confidence_motorcycle_with_strong_geometry_and_motion(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.22}
        self.detector.detect_motorcycles = Mock(return_value=[motorcycle])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True,
            'matched_motorcycle': motorcycle,
            'relationship_score': 0.30,
            'method': 'above_and_overlapping',
        })
        self.detector._confirm_moving_motorcycle = Mock(
            return_value=(True, 'moving_motorcycle_confirmed', 2, 0.02))

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation()], self.frame, camera_id='CAM-1')

        self.assertEqual(len(filtered), 1)
        self.assertEqual(stats['violations_on_motorcycle'], 1)

    def test_rejects_stationary_matched_motorcycle(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.8}
        self.detector.detect_motorcycles = Mock(return_value=[motorcycle])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True, 'matched_motorcycle': motorcycle,
            'relationship_score': 0.8, 'method': 'above_and_overlapping',
        })
        self.detector._confirm_moving_motorcycle = Mock(
            return_value=(False, 'motorcycle_stationary', 3, 0.001))

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation()], self.frame, camera_id='CAM-1')

        self.assertEqual(filtered, [])
        self.assertEqual(stats['violations_filtered_out'], 1)

    def test_accepts_only_matched_moving_motorcycle(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.8}
        self.detector.detect_motorcycles = Mock(return_value=[motorcycle])
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True, 'matched_motorcycle': motorcycle,
            'relationship_score': 0.8, 'method': 'above_and_overlapping',
        })
        self.detector._confirm_moving_motorcycle = Mock(
            return_value=(True, 'moving_motorcycle_confirmed', 3, 0.03))

        filtered, _, stats = self.detector.filter_violations_by_motorcycle(
            [self.violation()], self.frame, camera_id='CAM-1')

        self.assertEqual(len(filtered), 1)
        self.assertTrue(filtered[0]['motorcycle_match']['motion_confirmed'])
        self.assertEqual(stats['violations_on_motorcycle'], 1)

    def test_associates_head_above_motorcycle_body_box(self):
        # COCO often boxes only the lower motorcycle body, leaving a full
        # rider torso between the detected head and bike.
        motorcycle = {'bbox': [180, 360, 380, 560], 'confidence': 0.8}

        match = self.detector.is_rider_on_motorcycle(
            [245, 170, 305, 230], [motorcycle])

        self.assertTrue(match['on_motorcycle'])
        self.assertEqual(match['matched_motorcycle'], motorcycle)

    def test_reuses_precomputed_motorcycle_observation(self):
        motorcycle = {'bbox': [180, 250, 380, 500], 'confidence': 0.8}
        self.detector.detect_motorcycles = Mock(
            side_effect=AssertionError('must not run inference twice'))
        self.detector.is_rider_on_motorcycle = Mock(return_value={
            'on_motorcycle': True, 'matched_motorcycle': motorcycle,
            'relationship_score': 0.8, 'method': 'above_motorcycle',
        })
        self.detector._confirm_moving_motorcycle = Mock(
            return_value=(True, 'moving_motorcycle_confirmed', 2, 0.02))

        filtered, _, _ = self.detector.filter_violations_by_motorcycle(
            [self.violation()], self.frame, camera_id='CAM-1',
            motorcycles=[motorcycle])

        self.assertEqual(len(filtered), 1)

    def test_stationary_detection_jitter_does_not_confirm_motion(self):
        self.detector.config.update({
            'required_consecutive_frames': 3,
            'minimum_observation_seconds': 1.5,
            'minimum_motion_box_ratio': 0.30,
            'minimum_direction_consistency': 0.75,
            'virtual_line_enabled': False,
            'track_timeout_seconds': 4.0,
        })
        self.detector._motion_histories = {}
        frame = np.zeros((600, 800, 3), dtype=np.uint8)

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 11.0, 12.0]):
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [100, 200, 300, 400], frame.shape, track_id=1)
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [103, 198, 303, 398], frame.shape, track_id=1)
            result = self.detector._confirm_moving_motorcycle(
                'CAM-1', [101, 202, 301, 402], frame.shape, track_id=1)

        self.assertFalse(result[0])
        self.assertEqual(result[1], 'motorcycle_stationary')

    def test_previously_moving_motorcycle_must_still_move_latest_frame(self):
        self.detector.config.update({
            'required_consecutive_frames': 4,
            'minimum_observation_seconds': 2.0,
            'minimum_motion_box_ratio': 0.30,
            'minimum_direction_consistency': 0.75,
            'minimum_meaningful_motion_steps': 2,
            'minimum_latest_step_box_ratio': 0.08,
            'virtual_line_enabled': False,
            'track_timeout_seconds': 5.0,
        })
        self.detector._motion_histories = {}
        frame = np.zeros((600, 800, 3), dtype=np.uint8)

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 11.0, 12.0, 13.0]):
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [100, 200, 300, 400], frame.shape, track_id=1)
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [140, 200, 340, 400], frame.shape, track_id=1)
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [180, 200, 380, 400], frame.shape, track_id=1)
            result = self.detector._confirm_moving_motorcycle(
                'CAM-1', [181, 200, 381, 400], frame.shape, track_id=1)

        self.assertFalse(result[0])
        self.assertEqual(result[1], 'motorcycle_stopped')

    def test_motion_must_cross_configured_virtual_line(self):
        self.detector.config.update({
            'required_consecutive_frames': 3,
            'minimum_observation_seconds': 1.5,
            'minimum_motion_box_ratio': 0.30,
            'minimum_direction_consistency': 0.75,
            'virtual_line_enabled': True,
            'virtual_line_axis': 'y',
            'virtual_line_position': 0.62,
            'virtual_line_hysteresis': 0.01,
            'virtual_line_direction': 'either',
            'track_timeout_seconds': 4.0,
        })
        self.detector._motion_histories = {}
        frame = np.zeros((600, 800, 3), dtype=np.uint8)

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 11.0, 12.0]):
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [200, 100, 400, 250], frame.shape, track_id=1)
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [200, 140, 400, 290], frame.shape, track_id=1)
            result = self.detector._confirm_moving_motorcycle(
                'CAM-1', [200, 180, 400, 330], frame.shape, track_id=1)

        self.assertFalse(result[0])
        self.assertEqual(result[1], 'awaiting_virtual_line_crossing')

    def test_consistent_tracked_motion_crossing_line_is_confirmed(self):
        self.detector.config.update({
            'required_consecutive_frames': 3,
            'minimum_observation_seconds': 1.5,
            'minimum_motion_box_ratio': 0.30,
            'minimum_direction_consistency': 0.75,
            'virtual_line_enabled': True,
            'virtual_line_axis': 'y',
            'virtual_line_position': 0.62,
            'virtual_line_hysteresis': 0.01,
            'virtual_line_direction': 'positive',
            'track_timeout_seconds': 4.0,
        })
        self.detector._motion_histories = {}
        frame = np.zeros((600, 800, 3), dtype=np.uint8)

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 11.0, 12.0]):
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [250, 240, 450, 340], frame.shape, track_id=7)
            self.detector._confirm_moving_motorcycle(
                'CAM-1', [250, 290, 450, 390], frame.shape, track_id=7)
            result = self.detector._confirm_moving_motorcycle(
                'CAM-1', [250, 340, 450, 440], frame.shape, track_id=7)

        self.assertTrue(result[0])
        self.assertEqual(result[1], 'tracked_motorcycle_crossed_line')

    def test_motorcycles_do_not_share_motion_history(self):
        self.detector.config.update({
            'required_consecutive_frames': 3,
            'minimum_observation_seconds': 1.0,
            'minimum_motion_box_ratio': 0.20,
            'minimum_direction_consistency': 0.5,
            'virtual_line_enabled': False,
            'track_timeout_seconds': 4.0,
        })
        self.detector._motion_histories = {}
        frame = np.zeros((600, 800, 3), dtype=np.uint8)

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 10.1, 11.0, 11.1]):
            first_a = self.detector._confirm_moving_motorcycle(
                'CAM-1', [50, 200, 200, 400], frame.shape, track_id=1)
            first_b = self.detector._confirm_moving_motorcycle(
                'CAM-1', [500, 200, 650, 400], frame.shape, track_id=2)
            second_a = self.detector._confirm_moving_motorcycle(
                'CAM-1', [100, 200, 250, 400], frame.shape, track_id=1)
            second_b = self.detector._confirm_moving_motorcycle(
                'CAM-1', [450, 200, 600, 400], frame.shape, track_id=2)

        self.assertFalse(first_a[0])
        self.assertFalse(first_b[0])
        self.assertFalse(second_a[0])
        self.assertFalse(second_b[0])
        self.assertEqual(len(self.detector._motion_histories[('CAM-1', 1)]), 2)
        self.assertEqual(len(self.detector._motion_histories[('CAM-1', 2)]), 2)

    def test_track_assignment_keeps_two_motorcycles_separate(self):
        self.detector.config.update({
            'track_timeout_seconds': 4.0,
            'track_assignment_max_distance_ratio': 0.18,
        })
        self.detector._active_tracks = {}
        self.detector._motion_details = {}
        self.detector._motion_histories = {}
        self.detector._next_track_id = 1
        frame = np.zeros((600, 800, 3), dtype=np.uint8)
        first = [
            {'bbox': [50, 200, 200, 400], 'confidence': 0.9},
            {'bbox': [500, 200, 650, 400], 'confidence': 0.8},
        ]
        second = [
            {'bbox': [80, 200, 230, 400], 'confidence': 0.9},
            {'bbox': [470, 200, 620, 400], 'confidence': 0.8},
        ]

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 11.0]):
            self.detector._assign_motorcycle_tracks(
                'CAM-1', first, frame.shape)
            self.detector._assign_motorcycle_tracks(
                'CAM-1', second, frame.shape)

        self.assertNotEqual(first[0]['_track_id'], first[1]['_track_id'])
        self.assertEqual(second[0]['_track_id'], first[0]['_track_id'])
        self.assertEqual(second[1]['_track_id'], first[1]['_track_id'])

    def test_fast_approaching_motorcycle_keeps_same_track(self):
        self.detector.config.update({
            'track_timeout_seconds': 4.0,
            'track_assignment_max_distance_ratio': 0.25,
            'track_assignment_max_scale_ratio': 4.0,
        })
        self.detector._active_tracks = {}
        self.detector._motion_details = {}
        self.detector._motion_histories = {}
        self.detector._next_track_id = 1
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        distant = [{'bbox': [850, 400, 950, 500], 'confidence': 0.45}]
        approaching = [{'bbox': [760, 330, 1060, 630], 'confidence': 0.70}]

        with patch(
                'modules.motorcycle_detector.time.monotonic',
                side_effect=[10.0, 11.0]):
            self.detector._assign_motorcycle_tracks(
                'CAM-1', distant, frame.shape)
            self.detector._assign_motorcycle_tracks(
                'CAM-1', approaching, frame.shape)

        self.assertEqual(
            approaching[0]['_track_id'], distant[0]['_track_id'])


if __name__ == '__main__':
    unittest.main()
