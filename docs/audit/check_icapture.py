"""Offline audit for Codieeee/icapture-system at 376e654.

Run with Python 3.10+ and NumPy from the root of the trusted checkout:
    python check_icapture.py .
or point the script at the checkout as its first argument.

Runs four existing test modules and feeds synthetic detections to the real
decision code. No weights, .env, RTSP streams, images or database are opened.
All generated directories and logs live in a temporary copy. Results describe
rule behaviour, not computer vision accuracy. Exit status reflects unit tests
only. The scenario outputs are observations for comparison across revisions.
"""

import argparse
import logging
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np


TESTS = ("helmet_class_mapping", "motorcycle_fallback", "rider_tracker",
         "violation_deduplication")
MODULES = ("helmet_detection", "motorcycle_detector", "rider_tracker",
           "storage_settings", "violation_logic")


def inspect_files(root):
    print("Configured default files (existence only)")
    for path in ("models/yolov5/best.pt", "yolov5su.pt", "models/plate/best.pt"):
        status = "present" if (root / "backend" / path).is_file() else "absent"
        print(f"  {status:8} backend/{path}")
    schema = (root / "database/schema.sql").read_text(encoding="utf-8")
    source = (root / "backend/modules/database.py").read_text(encoding="utf-8")
    table = re.search(r"CREATE TABLE violations\s*\((.*?)\) ENGINE", schema, re.S | re.I)
    insert = re.search(r"INSERT INTO violations\s*\((.*?)\)\s*VALUES", source, re.S | re.I)
    if table and insert:
        fields = set(re.findall(r"^\s*([a-z_]\w*)\s", table[1], re.M))
        used = {name.strip() for name in insert[1].split(",")}
        print("INSERT columns missing from the base schema (before migrations):",
              len(used - fields), ", ".join(sorted(used - fields)))
    else:
        print("Could not compare the base schema and insert statement")


def isolated_copy(root, tmp):
    backend = tmp / "backend"
    files = ["config.py", "utils/__init__.py", "utils/logger.py", "modules/__init__.py"]
    files.extend(f"modules/{name}.py" for name in MODULES)
    files.extend(f"tests/test_{name}.py" for name in TESTS)
    for file in files:
        dest = backend / file
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "backend" / file, dest)
    return backend


def label_probe():
    """Exercise the real parser with named classes at a fixed mock ID of 1."""
    from modules.helmet_detection import HelmetDetector

    def field(value):
        item = Mock()
        item.cpu.return_value.numpy.return_value = np.array(value)
        return [item]

    sys.modules["torch"].cuda.is_available.return_value = False
    detector = HelmetDetector()
    print("\nModel requested in an empty directory (mock loader):",
          sys.modules["ultralytics"].YOLO.call_args)
    print("Synthetic names at ID 1, score 0.98 (not predictions from weights)")
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    box = SimpleNamespace(xyxy=field([200, 200, 240, 240]), cls=field(1), conf=field(0.98))
    detector.model.return_value = [SimpleNamespace(boxes=[box])]
    for name in ("bicycle", "person", "motorcycle", "helmet", "no-helmet", "no_helmet", "No Helmet", "1"):
        detector.model.names = {1: name}
        result = detector.process_frame(frame)
        parsed = result["detections"][0]["class_name"]
        print(f"  {name!r:15} -> {parsed:15} candidate={result['has_violation']}")


def replay(labels, *, fps=1, moving=True, head_fixed=False,
           last_bike_missing=False, processing_scale=1.0, min_seconds=None):
    """N = bare head, H = helmet, ? = unknown. Times are simulated seconds."""
    from config import HELMET_DETECTION_CONFIG
    from modules.helmet_detection import normalize_model_class, is_confirmed_violation
    from modules.motorcycle_detector import MotorcycleDetector
    from modules.rider_tracker import RiderTracker
    from modules.violation_logic import Detection, get_violation_manager

    with patch.object(MotorcycleDetector, "_load_model"):
        gate = MotorcycleDetector()
    gate.config = gate.config.copy()
    if min_seconds is not None:
        gate.config["minimum_observation_seconds"] = min_seconds
    tracker = RiderTracker()
    db = Mock()
    db.insert_violation.return_value = 1
    manager = get_violation_manager(db)
    manager.deduplicator.get_effective_cooldown = lambda: 30
    frame = np.zeros((720, 1280, 3), np.uint8)
    cam = "demo"
    local = HELMET_DETECTION_CONFIG["local"]
    accepted = []
    for i, label in enumerate(labels):
        captured = i / fps
        processed = 100 + captured * processing_scale
        x = 100 + (round(120 * captured) if moving else 0)
        boxes = [{"bbox": [x, 360, x + 160, 540], "confidence": 0.90,
                  "class_name": "motorcycle"}]
        if last_bike_missing and i == len(labels) - 1:
            boxes = []
        gate.detect_motorcycles = Mock(return_value=boxes)
        with patch("time.monotonic", return_value=processed), patch("time.time", return_value=processed):
            observed = gate.observe_motorcycles(frame, camera_id=cam)
            if label == "?":
                continue
            cls = normalize_model_class({"H": "helmet", "N": "no_helmet"}[label])
            confidence = 0.90
            if not is_confirmed_violation(cls, confidence, local["violation_classes"],
                                          local["class_confidence_thresholds"]):
                continue
            left = 400 if head_fixed else x + 60
            head = {"bbox": [left, 245, left + 40, 285], "confidence": confidence,
                    "class_name": cls, "is_violation": True}
            filtered, _, _ = gate.filter_violations_by_motorcycle(
                [head], frame, camera_id=cam, motorcycles=observed)
            tracker.assign(cam, filtered, frame.shape)
            for item in filtered:
                detection = Detection(cls, confidence, item["bbox"], captured,
                                      tracking_id=item["tracking_id"])
                decision = manager.process_detection(detection, {"camera_id": cam})
                if decision["should_log"]:
                    accepted.append(round(captured, 3))
                    manager.log_violation({"violation_code": decision["violation_code"],
                                           "camera_id": cam, "tracking_id": item["tracking_id"]})
    return accepted


def scenarios():
    print("\nSynthetic observations. Times indicate permission to log, not actual database writes.")
    print("N = no helmet, H = helmet, ? = unknown. Defaults are 1 Hz and a moving bike.")
    cases = [
        ("Moving bike, consistent bare head", "NNN", {}),
        ("Short pass, 1 second visible", "NN", {}),
        ("Same short pass, 5 Hz", "NNNNNN", {"fps": 5}),
        ("5 Hz with experimental 0.8 s minimum", "NNNNNN", {"fps": 5, "min_seconds": 0.8}),
        ("Bare head seen early only", "NN?", {}),
        ("Helmet twice, bare head once", "HHN", {}),
        ("Fixed bare head, bike passes behind", "NNN", {"head_fixed": True}),
        ("Helmet throughout", "HHH", {}),
        ("Parked bike", "NNN", {"moving": False}),
        ("Bike missing on final frame", "NNN", {"last_bike_missing": True}),
        ("One second of motion processed over two", "NNN", {"fps": 2, "processing_scale": 2}),
        ("One second of motion processed in one", "NNN", {"fps": 2}),
        ("Repeated positives, same continuous pass", "NNNNN", {}),
    ]
    for name, labels, opts in cases:
        times = replay(labels, **opts)
        result = ", ".join(f"{t:g}s" for t in times) or "none"
        print(f"  {name:42} {labels:6} {result}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", nargs="?", default=".", type=Path)
    root = parser.parse_args().repo.resolve()
    if not (root / "backend/modules/motorcycle_detector.py").is_file():
        parser.error("Supply the path to the iCapture repository root")
    inspect_files(root)
    stubs = {name: Mock() for name in ("cv2", "torch", "ultralytics", "dotenv", "modules.db_pool")}
    env = {k: v for k, v in os.environ.items() if k in
           ("SYSTEMROOT", "PATH", "TMP", "TEMP", "HOME", "WINDIR")}
    with TemporaryDirectory() as tmp, patch.dict(sys.modules, stubs), patch.dict(os.environ, env, clear=True):
        backend = isolated_copy(root, Path(tmp))
        sys.path.insert(0, str(backend))
        previous = Path.cwd()
        os.chdir(tmp)
        logging.disable(logging.CRITICAL)
        try:
            suite = unittest.TestSuite()
            for name in TESTS:
                tests = unittest.defaultTestLoader.discover(str(backend / "tests"),
                                                            pattern=f"test_{name}.py")
                if not tests.countTestCases():
                    raise RuntimeError(f"No unit tests for {name}")
                suite.addTests(tests)
            result = unittest.TextTestRunner(stream=sys.stdout).run(suite)
            label_probe()
            scenarios()
            return int(not result.wasSuccessful())
        finally:
            logging.shutdown()
            os.chdir(previous)


if __name__ == "__main__":
    sys.exit(main())
