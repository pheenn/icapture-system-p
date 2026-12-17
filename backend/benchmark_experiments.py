"""Offline-only scheduling and crop experiments. No predicted box can create a review."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import time

import cv2

from benchmark import distribution, measure, samples
from benchmark_parity import agreement


def head_region(shape, bikes):
    """One padded union keeps passengers and overlapping motorcycles together."""
    h, w = shape[:2]
    bounds = []
    for bike in bikes:
        x, y, r, b = bike['bbox']
        if r <= x or b <= y:
            continue
        dx, dy = .5 * (r - x), b - y
        bounds.append((x - dx, y - 2 * dy, r + dx, b + .2 * dy))
    if not bounds:
        return None
    left, top, right, bottom = zip(*bounds)
    box = (max(0, math.floor(min(left))), max(0, math.floor(min(top))),
           min(w, math.ceil(max(right))), min(h, math.ceil(max(bottom))))
    return box if box[2] > box[0] and box[3] > box[1] else None


def crop_heads(frame, bikes, detect):
    box = head_region(frame.shape, bikes)
    if not box:
        return []
    x, y, r, b = box
    out = []
    for head in detect(frame[y:b, x:r]):
        a, t, c, d = head['bbox']
        out.append(dict(head, bbox=[a + x, t + y, c + x, d + y]))
    return out


def run(path, trials):
    import torch
    from config import PERFORMANCE_CONFIG as cfg
    from modules.helmet_detection import HelmetDetector
    from modules.motorcycle_detector import MotorcycleDetector
    from modules.rider_pipeline import RiderPipeline
    from modules.frame_sync import FramePair
    torch.set_num_threads(cfg['cpu_torch_threads'])
    torch.set_num_interop_threads(1)
    cv2.setNumThreads(cfg['opencv_threads'])
    helmet, gate = HelmetDetector(), MotorcycleDetector()
    frames = list(samples(path, 4, limit=37))
    if not frames or helmet.error or gate.error:
        raise RuntimeError('Check recording and installed models')
    gate.detect_motorcycles(frames[0][-1])
    helmet.detect_helmets(frames[0][-1])
    reference = None
    with ThreadPoolExecutor(max_workers=2) as pool:
        for trial in range(trials):
            for mode in ('gated', 'crop', 'parallel'):
                latencies, boxes, alerts = [], [], []
                row = dict(mode=mode, trial=trial, count=len(frames))
                pipeline = RiderPipeline(gate)
                original = gate.detect_motorcycles
                try:
                    with measure(row):
                        for index, stamp, frame in frames:
                            start = time.perf_counter()
                            # Precompute exactly one real motorcycle measurement. Let the
                            # normal tracker associate it once and own all review decisions.
                            future = pool.submit(helmet.detect_helmets, frame) if mode == 'parallel' else None
                            bikes = original(frame)
                            heads = (future.result() if future else
                                     crop_heads(frame, bikes, helmet.detect_helmets) if mode == 'crop'
                                     else helmet.detect_helmets(frame) if bikes else [])
                            if gate.error or helmet.error:
                                raise RuntimeError(gate.error or helmet.error)
                            gate.detect_motorcycles = lambda _: bikes
                            pair = FramePair(frame, None, stamp, camera_info=dict(
                                camera_id='experiment', sequence=index, captured_at=stamp))
                            decision = pipeline.analyze(pair, lambda _: heads, review_pass=True)
                            latencies.append((time.perf_counter() - start) * 1000)
                            alerts.extend(decision.alerts)
                            boxes.append([index, [[h['class_name'], float(h['confidence']), h['bbox']]
                                                 for h in heads if bikes]])
                        alerts.extend(pipeline.finish_reviews('experiment'))
                finally:
                    gate.detect_motorcycles = original
                if reference is None:
                    reference = boxes
                row.update(models=[gate.backend, helmet.backend], latency_ms=distribution(latencies),
                           agreement=agreement(reference, boxes), reviews=[
                               [p.timestamp, h['review_reason'], h['bbox']] for p, h in alerts])
                yield row


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--trials', type=int, default=2)
    options = parser.parse_args()
    os.environ.setdefault('YOLO_OFFLINE', 'true')
    if not options.video.is_file() or options.trials < 1:
        parser.error('Supply a local CFR recording and positive trial count')
    with options.output.open('x', encoding='utf8') as output:
        for result in run(options.video, options.trials):
            print(json.dumps(result), file=output, flush=True)
