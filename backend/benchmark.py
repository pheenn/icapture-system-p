"""Reproducible local benchmarks. Never opens a camera, connects to MySQL or saves evidence."""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

import cv2
import numpy as np
import psutil


def distribution(values):
    if not values:
        return None
    return {'n': len(values), 'median': round(statistics.median(values), 3),
            'p95': round(float(np.percentile(values, 95)), 3)}


@contextmanager
def measure(row):
    process = psutil.Process()
    process.cpu_percent()
    psutil.cpu_percent()
    start = time.perf_counter()
    yield
    elapsed = time.perf_counter() - start
    row.update(seconds=round(elapsed, 3), cpu_percent=psutil.cpu_percent(),
               process_cpu_percent=round(process.cpu_percent() / (psutil.cpu_count() or 1), 2),
               rss_mib=round(process.memory_info().rss / 2**20, 1),
               ram_percent=psutil.virtual_memory().percent)
    if 'count' in row:
        row['fps'] = round(row['count'] / elapsed, 3)


def timed(call, times):
    def run(*args, **kwargs):
        start = time.perf_counter()
        result = call(*args, **kwargs)
        times.append((time.perf_counter() - start) * 1000)
        return result
    return run


def samples(path, hz, offset=0, limit=None):
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS)
    i = taken = 0
    try:
        if not cap.isOpened() or not np.isfinite(fps) or fps <= 0:
            raise ValueError('Expected a readable constant-frame-rate recording')
        while limit is None or taken < limit:
            ok, frame = cap.read()
            if not ok:
                break
            if i >= offset and (i - offset) * hz + 1e-6 >= taken * fps:
                yield i, i / fps, frame
                taken += 1
            i += 1
    finally:
        cap.release()


def capture(path, trials):
    for trial in range(trials):
        row = dict(test='A', trial=trial, count=0)
        with measure(row):
            for _, _, _frame in samples(path, float('1e6')):
                row['count'] += 1
        yield row


def preview(trials, count=30):
    # A deterministic 720p texture avoids upscaling any private source.
    base = np.random.default_rng(42).integers(0, 256, (720, 1280, 3), np.uint8)
    frame = cv2.GaussianBlur(base, (7, 7), 1.6)
    for trial in range(trials):
        for width in (640, 960, 1280):
            for quality in (75, 85, 90):
                encode, resize, sizes = [], [], []
                row = dict(test='B-encode', trial=trial, count=count, width=width, quality=quality)
                def one():
                    small = (timed(cv2.resize, resize)(frame, (width, width * 9 // 16),
                                                       interpolation=(cv2.INTER_LINEAR if 1280 < 2 * width
                                                                      else cv2.INTER_AREA))
                             if width != 1280 else frame)
                    ok, jpeg = timed(cv2.imencode, encode)('.jpg', small, [cv2.IMWRITE_JPEG_QUALITY, quality])
                    if not ok:
                        raise RuntimeError('JPEG encoding failed')
                    sizes.append(len(jpeg))
                one()
                resize.clear()
                encode.clear()
                sizes.clear()
                with measure(row):
                    for _ in range(count):
                        one()
                row.update(encode_ms=distribution(encode), resize_ms=distribution(resize),
                           mean_bytes=round(statistics.mean(sizes)))
                yield row


def models(args):
    import torch
    from config import MOTORCYCLE_GATE_CONFIG as gate_config, PERFORMANCE_CONFIG as cfg
    from modules.motorcycle_detector import MotorcycleDetector
    from modules.helmet_detection import HelmetDetector
    torch.set_num_threads(cfg['cpu_torch_threads'])
    torch.set_num_interop_threads(1)
    cv2.setNumThreads(args.cv_threads)
    frames = list(samples(args.video, args.hz, args.offset, args.count))
    if not frames:
        raise ValueError('No samples')
    helmet = None
    if 'D' in args.tests or 'E' in args.tests:
        helmet = HelmetDetector()
        if helmet.error:
            raise RuntimeError(helmet.error)
    for size in args.sizes:
        gate_config['image_size'] = size
        gate = MotorcycleDetector() if set('CE') & set(args.tests) else None
        if gate and gate.error:
            raise RuntimeError(gate.error)
        info = dict(motorcycle=getattr(gate, 'backend', None), helmet=getattr(helmet, 'backend', None),
                    motorcycle_size=size, helmet_size=getattr(helmet, 'image_size', None),
                    torch_threads=torch.get_num_threads(), onnx_threads=cfg['onnx_threads'],
                    onnx_inter_threads=cfg.get('onnx_inter_threads', 1), cv_threads=cv2.getNumThreads())
        for model, key, method in ((gate, 'C', 'detect_motorcycles'), (helmet, 'D', 'detect_helmets')):
            if model is None:
                continue
            detect = getattr(model, method)
            for _ in range(2):
                detect(frames[0][2])
            if key not in args.tests or (key == 'D' and size != args.sizes[0]):
                continue
            for trial in range(args.trials):
                latencies, boxes = [], []
                row = dict(info, test=key, trial=trial, count=len(frames))
                with measure(row):
                    for index, _, frame in frames:
                        found = timed(detect, latencies)(frame)
                        if model.error:
                            raise RuntimeError(model.error)
                        boxes.append([index, [[obj['class_name'], round(float(obj['confidence']), 6),
                                              list(map(int, obj['bbox']))] for obj in found]])
                row.update(latency_ms=distribution(latencies), detections=sum(len(b) for _, b in boxes),
                           active=model.backend, runtime=getattr(model, 'runtime_stats', lambda: {})())
                if trial == 0:
                    row['boxes'] = boxes
                yield row
        if 'E' in args.tests:
            from modules.frame_sync import FramePair
            from modules.rider_pipeline import RiderPipeline
            for trial in range(args.trials):
                pipeline = RiderPipeline(gate)
                moto, head, latency, alerts, other = [], [], [], [], []
                reasons = Counter()
                original = gate.detect_motorcycles
                gate.detect_motorcycles = timed(original, moto)
                row = dict(info, test='E', trial=trial, count=len(frames))
                try:
                    with measure(row):
                        for index, stamp, frame in frames:
                            pair = FramePair(frame, None, stamp, camera_info=dict(
                                camera_id='bench', captured_at=stamp, sequence=index))
                            before = len(head)
                            decision = timed(pipeline.analyze, latency)(
                                pair, timed(helmet.detect_helmets, head), review_pass=True)
                            if helmet.error or gate.error:
                                raise RuntimeError(helmet.error or gate.error)
                            other.append(latency[-1] - moto[-1] - (head[-1] if len(head) > before else 0))
                            reasons[decision.reason] += 1
                            alerts.extend(decision.alerts)
                        alerts.extend(pipeline.finish_reviews('bench'))
                finally:
                    gate.detect_motorcycles = original
                row.update(latency_ms=distribution(latency), motorcycle_ms=distribution(moto),
                           helmet_ms=distribution(head), association_tracking_ms=distribution(other),
                           decisions=dict(reasons), reviews=[
                               [round(pair.timestamp, 3), obj['class_name'], obj['review_reason'],
                                round(float(obj['confidence']), 4), list(map(int, obj['bbox']))]
                               for pair, obj in alerts])
                yield row
        del gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--tests', default='ABCDE', help='A decode, B JPEG grid, C motorcycle, D helmet, E full replay')
    parser.add_argument('--sizes', type=int, nargs='+', default=[640])
    parser.add_argument('--count', type=int, default=37)
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--hz', type=float, default=4)
    parser.add_argument('--trials', type=int, default=2)
    parser.add_argument('--cv-threads', type=int, default=1)
    parser.add_argument('--output', type=Path, required=True, help='New private JSONL file')
    parser.add_argument('--backend-dir', type=Path, default=Path(__file__).resolve().parent,
                        help='Trusted code snapshot for a before run')
    args = parser.parse_args()
    if (not args.video.is_file() or not args.tests or set(args.tests) - set('ABCDE')
            or min(args.trials, args.count, args.cv_threads, *args.sizes) <= 0
            or not np.isfinite(args.hz) or args.hz <= 0 or args.offset < 0):
        parser.error('Invalid source or trial parameters')
    sys.path.insert(0, str(args.backend_dir.resolve()))
    os.environ.pop('OPENCV_FFMPEG_CAPTURE_OPTIONS', None)
    os.environ.setdefault('YOLO_OFFLINE', 'true')
    cv2.setNumThreads(args.cv_threads)
    with args.video.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    with args.output.open('x', encoding='utf8') as output:
        def record(row):
            row.update(sha256=digest if row['test'] != 'B-encode' else None,
                       hz=args.hz, offset=args.offset, opencv_threads=args.cv_threads)
            print(json.dumps(row), file=output, flush=True)
            print({k: v for k, v in row.items() if k in ('test', 'trial', 'motorcycle_size', 'active',
                                                          'fps', 'latency_ms', 'reviews')}, flush=True)
        if 'A' in args.tests:
            for row in capture(args.video, args.trials):
                record(row)
        if 'B' in args.tests:
            for row in preview(args.trials):
                record(row)
        if set('CDE') & set(args.tests):
            for row in models(args):
                record(row)


if __name__ == '__main__':
    main()
