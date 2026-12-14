import tempfile
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from modules.motorcycle_detector import MotorcycleDetector
from replay import replay_video


class VideoTests(unittest.TestCase):
    def setUp(self):
        # Running tests with the web app imported also enables RTSP low-latency options.
        self.enterContext(patch.dict(os.environ, OPENCV_FFMPEG_CAPTURE_OPTIONS=''))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clip = Path(tmp.name) / 'sample.avi'
        video = cv2.VideoWriter(str(self.clip), cv2.VideoWriter_fourcc(*'MJPG'), 10, (640, 480))
        for x in range(0, 110, 10):
            video.write(np.full((480, 640, 3), x, np.uint8))
        video.release()
        with patch.object(MotorcycleDetector, '_load_model'):
            self.motorcycles = MotorcycleDetector()
        self.motorcycles.config = dict(self.motorcycles.config, virtual_line_enabled=False)
        self.motorcycles.detect_motorcycles = lambda f: [{
            'bbox': [100 + int(f[0, 0, 0]), 250, 210 + int(f[0, 0, 0]), 380],
            'confidence': .90, 'class_name': 'motorcycle'}]

    @staticmethod
    def heads(frame):
        x = int(frame[0, 0, 0])
        return [{'bbox': [140 + x, 165, 175 + x, 200], 'confidence': .8,
                 'class_name': 'no_helmet', 'is_violation': True}]

    def test_replay_times_motion_using_the_clip_clock_and_does_not_save(self):
        with patch('modules.database.get_database', side_effect=AssertionError):
            result = replay_video(self.clip, self.heads, self.motorcycles, fps=5)
        self.assertEqual(result['sampled_frames'], 6)
        self.assertEqual(result['detections']['no_helmet'], 6)
        self.assertEqual(len(result['alerts']), 1)
        self.assertAlmostEqual(result['alerts'][0]['confirmed_seconds'], .8)
        self.assertEqual(list(self.clip.parent.iterdir()), [self.clip])

    def test_replay_time_limit(self):
        result = replay_video(self.clip, self.heads, self.motorcycles, fps=5, max_seconds=.5)
        self.assertEqual(result['sampled_frames'], 3)
        self.assertFalse(result['alerts'])

    def test_bad_video_fails_instead_of_reporting_no_alerts(self):
        with self.assertRaises(ValueError):
            replay_video(self.clip.with_name('missing.avi'), self.heads, self.motorcycles, fps=4)

    def test_failed_detector_cannot_be_reported_as_zero_detections(self):
        self.motorcycles.error = 'Motorcycle inference failed'
        with self.assertRaises(RuntimeError):
            replay_video(self.clip, self.heads, self.motorcycles, fps=4)
