"""Check a local constant-frame-rate clip. Optionally export a private visual review."""
import argparse
from collections import Counter
from contextlib import redirect_stdout
import json
import math
import os
from pathlib import Path
import sys
import time

import cv2

from config import PERFORMANCE_CONFIG


def replay_video(path, detect_heads, gate, fps, max_seconds=None, *, review_dir=None):
    """Use source frame numbers for motion timing even on slow machines."""
    if not Path(path).is_file():
        raise ValueError('Provide a local video file')
    if any(v is not None and (not math.isfinite(v) or v <= 0) for v in (fps, max_seconds)):
        raise ValueError('Frame rate and duration must be positive')
    if review_dir is None:
        return _analyze(path, detect_heads, gate, fps, max_seconds)

    from modules.replay_review import export_review
    with export_review(Path(review_dir)) as review:
        report = _analyze(path, detect_heads, gate, fps, max_seconds, review)
        review.save_report(report)
    return report


def _analyze(path, detect_heads, gate, fps, max_seconds, review=None):
    from modules.frame_sync import FramePair
    from modules.rider_pipeline import RiderPipeline

    pipeline = RiderPipeline(gate)
    clip = cv2.VideoCapture(str(path))
    counts, reasons = Counter(), Counter()
    alerts = []
    index = sampled = 0
    started = time.monotonic()
    try:
        source_fps = clip.get(cv2.CAP_PROP_FPS)
        if not clip.isOpened() or not math.isfinite(source_fps) or source_fps <= 0:
            raise ValueError('Cannot read video or determine its frame rate')
        while True:
            seconds = index / source_fps
            if max_seconds is not None and seconds >= max_seconds:
                break
            ok, frame = clip.read()
            if not ok:
                break
            index += 1
            if seconds + 1e-8 < sampled / fps:
                continue
            sampled += 1
            pair = FramePair(frame, None, seconds, camera_info={
                'camera_id': 'replay', 'sequence': index, 'captured_at': seconds,
            }, is_synchronized=False)
            heads = detect_heads(frame)
            decision = pipeline.process(pair, heads)
            if gate.error:
                raise RuntimeError(gate.error)
            if review:
                review.sample(pair, decision, min(fps, source_fps))
                if sampled == 1 or sampled % 10 == 0:
                    print(f'Analyzed {sampled} samples through {seconds:.2f} s',
                          file=sys.stderr, flush=True)
            counts.update(d['class_name'] for d in heads)
            counts['motorcycle'] += sum(d['class_name'] == 'motorcycle'
                                         for d in decision.overlays)
            reasons[decision.reason] += 1
            for evidence, head in decision.alerts:
                alerts.append({'confirmed_seconds': round(seconds, 3),
                               'evidence_seconds': round(evidence.timestamp, 3),
                               'type': head['class_name'], 'track': head['tracking_id'],
                               'confidence': round(head['confidence'], 3)})
    finally:
        clip.release()
    if not sampled:
        raise ValueError('Video has no readable frames')
    return {'source_fps': source_fps, 'sampled_frames': sampled,
            'processing_fps': round(sampled / max(.001, time.monotonic() - started), 2),
            'detections': dict(counts), 'decisions': dict(reasons), 'alerts': alerts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--fps', type=float, default=PERFORMANCE_CONFIG['processing_fps'])
    parser.add_argument('--max-seconds', type=float)
    parser.add_argument('--review-dir', type=Path,
                        help='New folder for a local HTML review, MP4, alert photos and JSON')
    args = parser.parse_args()
    # A live RTSP nobuffer option can discard the first frame of a local video.
    os.environ.pop('OPENCV_FFMPEG_CAPTURE_OPTIONS', None)
    try:
        # Keep standard output machine-readable even when a library logs to it.
        with redirect_stdout(sys.stderr):
            import torch
            from modules.helmet_detection import HelmetDetector
            from modules.motorcycle_detector import MotorcycleDetector
            torch.set_num_threads(PERFORMANCE_CONFIG['cpu_torch_threads'])
            torch.set_num_interop_threads(1)
            cv2.setNumThreads(1)
            helmet, gate = HelmetDetector(), MotorcycleDetector()
            if helmet.error or gate.error:
                raise RuntimeError(helmet.error or gate.error)

            def detect_heads(frame):
                detections = helmet.detect_helmets(frame)
                if helmet.error:
                    raise RuntimeError(helmet.error)
                return detections

            report = replay_video(args.video, detect_heads, gate, args.fps, args.max_seconds,
                                  review_dir=args.review_dir)
        if args.review_dir:
            print(f'Open {args.review_dir.resolve() / "index.html"}', file=sys.stderr)
        print(json.dumps(report, indent=2))
    except (ValueError, RuntimeError, OSError, cv2.error) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
