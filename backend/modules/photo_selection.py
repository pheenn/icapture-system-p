"""Find a clearer exposure between detector samples without updating tracking state."""
from dataclasses import dataclass

import cv2
import numpy as np

from modules.frame_sync import FramePair, TimestampedFrame
from utils.image_processing import assess_quality

SEARCH_SECONDS = .25
MIN_GAIN = .02


def photo_rank(crop, confidence):
    # A tiny, high-contrast patch can score well on sharpness alone. Reward
    # actual source pixels up to the point where the head already fills the detail view.
    size = min(1.0, min(crop.shape[:2]) / 80)
    score = float(assess_quality(crop)) * (.7 + .3 * size)
    return round(score, 2), crop.size, confidence


def _shift(box, dx, dy):
    x, y, right, bottom = box
    return x + dx, y + dy, right + dx, bottom + dy


def _match(frame, target, box, radius, threshold):
    """Search locally and reject a second, similarly strong match elsewhere."""
    x, y, right, bottom = box
    left, top = max(0, x - radius), max(0, y - radius)
    area = frame[top:bottom + radius, left:right + radius]
    if not area.size or any(a < b for a, b in zip(area.shape[:2], target.shape)):
        return None
    gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(gray, target, cv2.TM_CCOEFF_NORMED)
    _, best, _, (px, py) = cv2.minMaxLoc(scores)
    if best < threshold:
        return None
    gap = max(3, min(target.shape) // 3)
    scores[max(0, py-gap):py+gap+1, max(0, px-gap):px+gap+1] = -1
    if cv2.minMaxLoc(scores)[1] >= best - .055:
        return None
    return left + px - x, top + py - y


@dataclass
class Candidate:
    sample: TimestampedFrame
    head_box: tuple
    bike_box: tuple
    label: str
    score: float

    def as_pair(self, origin):
        info = dict(origin.camera_info, sequence=self.sample.sequence,
                    captured_at=self.sample.captured_at, timestamp=self.sample.timestamp)
        return FramePair(self.sample.frame, None, self.sample.timestamp, camera_info=info,
                         is_synchronized=False)


class PhotoSearch:
    """One active reference and at most one shortlisted frame per tracked rider."""

    def __init__(self):
        self.best = None
        self.buffer = None

    def start(self, pair, head, earlier, minimum):
        if self.best and self.best.score < minimum + MIN_GAIN:
            self.best = None
        self.buffer = None
        if pair.photo_buffer is None:
            return
        x, y, right, bottom = map(int, head['bbox'])
        bike = head['motorcycle_match']['matched_motorcycle']
        bx, by, br, bb = map(int, bike['bbox'])
        frame = pair.wide_frame
        height, width = frame.shape[:2]
        if not (0 <= x < right <= width and 0 <= y < bottom <= height
                and 0 <= bx < br <= width and 0 <= by < bb <= height):
            return
        # Include the shoulders to distinguish similar helmets in a crowd.
        pad = (right - x) // 3
        self.patch = (max(0, x - pad), y, min(width, right + pad), min(height, bottom + (bottom - y)))
        left, top, end, base = self.patch
        self.subject = cv2.cvtColor(frame[top:base, left:end], cv2.COLOR_BGR2GRAY)
        # Use a central patch to avoid road markings and neighboring vehicles.
        cx, cy = (bx + br) // 2, (by + bb) // 2
        rx, ry = min(64, (br-bx)//3), min(64, (bb-by)//3)
        if not rx or not ry:
            return
        self.motor = (cx-rx, cy-ry, cx+rx, cy+ry)
        self.vehicle = cv2.cvtColor(frame[cy-ry:cy+ry, cx-rx:cx+rx], cv2.COLOR_BGR2GRAY)
        if self.subject.std() < 5 or self.vehicle.std() < 5:
            return
        self.head_box, self.bike_box = (x, y, right, bottom), (bx, by, br, bb)
        self.label = head['class_name']
        self.shape = frame.shape
        self.at = pair.camera_info['captured_at']
        self.through = self.at - SEARCH_SECONDS - 1e-6
        self.buffer = pair.photo_buffer
        self.scan(minimum, earlier)

    def scan(self, minimum, samples=None):
        if self.buffer is None:
            return
        if samples is None:
            samples = self.buffer.snapshot()
        for sample in samples:
            if sample.captured_at <= self.through:
                continue
            self.through = sample.captured_at
            if sample.captured_at > self.at + SEARCH_SECONDS:
                self.buffer = None
                break
            if sample.captured_at == self.at or sample.frame.shape != self.shape:
                continue
            self._consider(sample, minimum)

    def _consider(self, sample, minimum):
        x, y, right, bottom = self.head_box
        radius = min(120, max(16, 2 * (right-x)))
        shift = _match(sample.frame, self.subject, self.patch, radius, .72)
        if shift is None:
            return
        head_box = _shift(self.head_box, *shift)
        left, top, end, base = head_box
        crop = sample.frame[top:base, left:end]
        score = photo_rank(crop, 0)[0]
        if score < minimum + MIN_GAIN or (self.best and score <= self.best.score):
            return
        # The motorcycle must still be present and move with the head.
        offset = _match(sample.frame, self.vehicle, _shift(self.motor, *shift),
                        max(6, min(32, (right-x)//2)), .65)
        if offset is None:
            return
        bike_box = _shift(self.bike_box, shift[0] + offset[0], shift[1] + offset[1])
        self.best = Candidate(sample, head_box, bike_box, self.label, score)
