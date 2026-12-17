"""Compare a motorcycle export to its checkpoint on identical, real preprocessed tensors."""
import argparse
import json
import os
from pathlib import Path

import cv2
import numpy as np

from benchmark import samples


def iou(a, b):
    x = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    y = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = sum(max(0, r-l) * max(0, d-t) for l, t, r, d in (a, b)) - x*y
    return x*y / union if union else 0


def agreement(reference, candidate):
    """One-to-one, same-label matching. This does not measure field accuracy."""
    if [i for i, _ in reference] != [i for i, _ in candidate]:
        raise ValueError('Mismatched sample positions')
    matches, extra, missing, identical = [], 0, 0, 0
    for (_, expected), (_, actual) in zip(reference, candidate):
        unused = set(range(len(actual)))
        ok = True
        for label, confidence, box in sorted(expected, key=lambda det: -det[1]):
            candidates = [(iou(box, actual[j][2]), j) for j in unused if actual[j][0] == label]
            score, index = max(candidates, default=(0, None))
            if score < .5:
                missing += 1
                ok = False
                continue
            unused.remove(index)
            matches.append((score, abs(actual[index][1] - confidence)))
        extra += len(unused)
        identical += int(ok and not unused)
    return dict(frames=len(reference), frames_agreeing=identical, matched=len(matches),
                extra=extra, missing=missing, min_iou=min((s for s, _ in matches), default=None),
                max_confidence_delta=max((d for _, d in matches), default=None))


def check_raw(path, count):
    import torch
    from config import PERFORMANCE_CONFIG, MOTORCYCLE_GATE_CONFIG
    from modules.motorcycle_detector import MotorcycleDetector
    cv2.setNumThreads(1)
    torch.set_num_threads(PERFORMANCE_CONFIG['cpu_torch_threads'])
    torch.set_num_interop_threads(1)
    models = []
    for selection in ('torch', 'onnx'):
        PERFORMANCE_CONFIG['motorcycle_backend'] = selection
        model = MotorcycleDetector()
        if model.error or not model.backend.startswith(selection):
            raise RuntimeError('Unable to validate requested backend ' + selection)
        models.append(model.model.predictor)
    if models[0].model.names != models[1].model.names:
        raise RuntimeError('Class order changed')
    result = []
    with torch.inference_mode():
        for index, _, frame in samples(path, 1, limit=count):
            inputs = [p.preprocess([frame]) for p in models]
            if not torch.equal(*inputs):
                raise RuntimeError('Preprocessing mismatch')
            raw = []
            for predictor, tensor in zip(models, inputs):
                value = predictor.inference(tensor)
                if isinstance(value, (list, tuple)):
                    value = value[0]
                raw.append(value.cpu().numpy())
            if raw[0].shape != raw[1].shape or not all(np.isfinite(r).all() for r in raw):
                raise RuntimeError('Shape or finite output mismatch')
            diff = np.abs(raw[0] - raw[1])
            result.append(dict(index=index, tensor=list(inputs[0].shape),
                               max_box=float(diff[:, :4].max()), max_score=float(diff[:, 4:].max()),
                               mean_abs=float(diff.mean())))
    if not result:
        raise RuntimeError('No samples')
    return dict(size=MOTORCYCLE_GATE_CONFIG['image_size'], same_classes=True, same_inputs=True,
                samples=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--count', type=int, default=8)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    os.environ.setdefault('YOLO_OFFLINE', 'true')
    with args.output.open('x', encoding='utf8') as out:
        print(json.dumps(check_raw(args.video, args.count)), file=out)
