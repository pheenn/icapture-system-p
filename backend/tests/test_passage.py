"""Camera-free replay with synthetic YOLO boxes and real motion and rider decisions."""
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from modules.frame_sync import FramePair
from modules.motorcycle_detector import MotorcycleDetector
from modules.ip_camera_manager import IPCameraManager, RTSPCameraWorker
from modules.rider_pipeline import RiderPipeline


class PassageTests(TestCase):
    def setUp(self):
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with patch.object(MotorcycleDetector, '_load_model'):
            self.gate = MotorcycleDetector()
        self.gate.config = dict(self.gate.config, virtual_line_enabled=False)
        self.pipeline = RiderPipeline(self.gate)

    def sample(self, t, label='N', x=None, fixed=False, bike=True, camera='main', sequence=None):
        x = x if x is not None else 100 + round(t * 160)
        bikes = [{'bbox': [x, 360, x + 160, 540], 'confidence': .9,
                  'class_name': 'motorcycle'}] if bike else []
        heads = []
        for i, kind in enumerate(label):
            if kind == '?':
                continue
            left = 300 if fixed else x + 60 - i * 55
            heads.append({'bbox': [left, 245, left + 40, 285], 'confidence': .91,
                          'class_name': 'no_helmet' if kind == 'N' else 'with_helmet',
                          'is_violation': kind == 'N'})
        pair = FramePair(self.frame, None, 5000 + t, camera_info={
            'camera_id': camera, 'captured_at': 10 + t,
            'sequence': sequence if sequence is not None else int(t * 100) + 1,
        })
        self.gate.detect_motorcycles = lambda frame: bikes
        # Simulate a slow worker, unrelated to the elapsed time in the clip.
        with patch('time.monotonic', return_value=30 + t * 10):
            return self.pipeline.process(pair, heads).alerts

    def test_short_pass_keeps_early_evidence_with_its_original_frame(self):
        self.assertFalse(self.sample(0))
        self.assertFalse(self.sample(.4))
        alerts = self.sample(.8, '?')
        self.assertEqual(len(alerts), 1)
        pair, head = alerts[0]
        self.assertEqual(pair.timestamp, 5000.4)
        self.assertEqual(head['bbox'][0], 224)

    def test_two_clear_votes_with_an_occlusion(self):
        self.sample(0)
        self.sample(.4, '?')
        self.assertEqual(len(self.sample(.8)), 1)

    def test_one_bare_head_after_two_helmets_is_inconclusive(self):
        self.sample(0, 'H')
        self.sample(1, 'H')
        self.assertFalse(self.sample(2))

    def test_helmet_and_bare_head_conflict(self):
        self.sample(0)
        self.sample(.4, 'H')
        self.assertFalse(self.sample(.8))

    def test_conflicting_current_boxes_cannot_count_as_an_occlusion(self):
        self.sample(0)
        self.sample(.4)
        self.assertFalse(self.sample(.8, 'NH', fixed=True))

    def test_save_failure_allows_retry_on_the_next_good_frame(self):
        self.sample(0)
        self.sample(.4)
        rider = self.sample(.8)[0][1]
        self.pipeline.retry(rider['tracking_id'])
        self.assertEqual(len(self.sample(1.2)), 1)

    def test_fixed_head_and_moving_motorcycle_are_not_a_rider(self):
        self.sample(0, x=140, fixed=True)
        self.sample(1, x=200, fixed=True)
        self.assertFalse(self.sample(2, x=260, fixed=True))

    def test_duplicate_frames_never_confirm_motion(self):
        self.sample(0, sequence=8)
        self.sample(1, sequence=8)
        self.assertFalse(self.sample(2, sequence=8))

    def test_decisions_use_capture_time_even_if_cpu_stalls(self):
        self.sample(0, x=100)
        self.sample(.1, x=170)
        self.assertFalse(self.sample(.2, x=240))

    def test_parked_vehicle_and_last_frame_dropout(self):
        for t in [0, 1, 2]:
            self.assertFalse(self.sample(t, x=100))
        self.sample(3, x=150)
        self.assertFalse(self.sample(4, bike=False))

    def test_each_moving_rider_has_independent_votes(self):
        self.sample(0, 'HN')
        self.sample(.4, 'HN')
        alerts = self.sample(.8, 'HN')
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0][1]['bbox'][0], 233)

    def test_two_bare_heads_keep_separate_ids_across_a_pass(self):
        self.sample(0, 'NN')
        self.sample(.4, 'NN')
        results = self.sample(.8, 'NN')
        self.assertEqual(len({d['tracking_id'] for _, d in results}), 2)
        self.assertFalse(self.sample(1.1, 'NN'))

    def test_votes_do_not_cross_cameras_or_revive_old_heads(self):
        self.sample(0)
        self.sample(.4)
        self.assertFalse(self.sample(.8, camera='other'))
        self.assertFalse(self.sample(3, '?', x=250))


class CaptureTests(TestCase):
    def test_do_not_resubmit_a_frozen_stream(self):
        manager = IPCameraManager(ai_fps=4)
        worker = RTSPCameraWorker({'camera_id': 'a', 'camera_type': 'wide_angle',
                                   'location': 'road'})
        manager.workers['a'] = worker
        worker.online = True
        worker.frame = np.zeros((16, 16, 3), dtype=np.uint8)
        worker.frame_sequence = 1
        worker.captured_at = 50
        with patch('time.monotonic', return_value=50.01):
            self.assertEqual(len(manager.paired_ai_frames()), 1)
        with patch('time.monotonic', return_value=50.4):
            self.assertEqual(manager.paired_ai_frames(), [])

    def test_ai_cadence_keeps_fractional_rate_across_polling_ticks(self):
        manager = IPCameraManager(ai_fps=8)
        worker = RTSPCameraWorker({'camera_id': 'a', 'camera_type': 'wide_angle',
                                   'location': 'road'})
        manager.workers['a'] = worker
        worker.online = True
        worker.frame = np.zeros((16, 16, 3), dtype=np.uint8)
        submitted = []
        for tick in range(31):
            now = 50 + tick / 30
            worker.frame_sequence += 1
            worker.captured_at = now
            with patch('time.monotonic', return_value=now):
                if manager.paired_ai_frames():
                    submitted.append(tick)
        self.assertEqual(submitted, [0, 4, 8, 12, 15, 19, 23, 27, 30])
