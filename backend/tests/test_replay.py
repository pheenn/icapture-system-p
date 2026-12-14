import json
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

    def test_review_exports_sampled_video_and_the_earlier_best_evidence(self):
        def higher_score_before_confirmation(frame):
            head = self.heads(frame)[0]
            if 55 < frame[0, 0, 0] < 65:
                head['confidence'] = .97
            return [head]

        folder = self.clip.parent / 'my review'
        result = replay_video(self.clip, higher_score_before_confirmation, self.motorcycles,
                              fps=5, review_dir=folder)
        self.assertEqual(json.loads((folder / 'report.json').read_text()), result)
        self.assertEqual(len(result['alerts']), 1)
        self.assertAlmostEqual(result['alerts'][0]['confirmed_seconds'], .8)
        self.assertAlmostEqual(result['alerts'][0]['evidence_seconds'], .6)
        page = (folder / 'index.html').read_text(encoding='utf-8')
        self.assertIn('review.mp4', page)
        self.assertIn('alert-001.jpg', page)
        photo = cv2.imread(str(folder / 'alert-001.jpg'))
        # The selected source frame is gray 60, the confirmation frame gray 80.
        self.assertAlmostEqual(float(photo[400, 500, 0]), 60, delta=3)
        self.assertGreater(int(photo[185, 200, 2]), 140)  # red head outline
        cap = cv2.VideoCapture(str(folder / 'review.mp4'))
        try:
            self.assertAlmostEqual(cap.get(cv2.CAP_PROP_FPS), 5, places=2)
            frames = []
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                frames.append(frame)
            self.assertEqual(len(frames), 6)
            self.assertGreater(int(frames[4][185, 220, 2]), 140)
        finally:
            cap.release()

    def test_review_with_no_alerts_still_shows_video(self):
        folder = self.clip.parent / 'results'
        result = replay_video(self.clip, lambda _: [], self.motorcycles, fps=4,
                              max_seconds=.5, review_dir=folder)
        self.assertFalse(result['alerts'])
        self.assertFalse(list(folder.glob('*.jpg')))
        self.assertIn('review.mp4', (folder / 'index.html').read_text(encoding='utf-8'))
        self.assertGreater((folder / 'review.mp4').stat().st_size, 0)

    def test_failed_inference_leaves_no_partial_review(self):
        folder = self.clip.parent / 'incomplete'

        def interrupted(frame):
            if frame[0, 0, 0] > 10:
                raise RuntimeError('inference interrupted')
            return self.heads(frame)

        with self.assertRaisesRegex(RuntimeError, 'inference interrupted'):
            replay_video(self.clip, interrupted, self.motorcycles, fps=5, review_dir=folder)
        self.assertEqual(list(self.clip.parent.iterdir()), [self.clip])

    def test_review_never_replaces_an_existing_result(self):
        folder = self.clip.parent / 'existing'
        folder.mkdir()
        report = folder / 'report.json'
        report.write_text('keep me')
        with self.assertRaises(FileExistsError):
            replay_video(self.clip, self.heads, self.motorcycles, fps=4, review_dir=folder)
        self.assertEqual(report.read_text(), 'keep me')

    def test_failed_detector_cannot_be_reported_as_zero_detections(self):
        self.motorcycles.error = 'Motorcycle inference failed'
        with self.assertRaises(RuntimeError):
            replay_video(self.clip, self.heads, self.motorcycles, fps=4)
