"""Follow display boxes on untouched video frames. Positions here never enter alert logic."""
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from threading import RLock

import cv2
import numpy as np


HISTORY_SECONDS = 2.0
LOST_SECONDS = 0.5
CLASS_FRESH_SECONDS = 1.0
VOTE_SECONDS = 1.5
DETECTOR_RECHECK_SECONDS = 1.5
MAX_SIDE = 640


@dataclass
class _Track:
    key: str
    parent: str | None
    box: np.ndarray
    points: np.ndarray | None
    velocity: np.ndarray
    supported_at: float
    measured_at: float
    raw_class: str
    label: str
    confidence: float
    misses: int = 0


@dataclass
class _Frame:
    sequence: int
    time: float
    gray: np.ndarray
    stages: dict = field(default_factory=dict)
    # Snapshot after this frame. Track arrays are replaced, never modified in place.
    tracks: dict | None = None


def _corners(gray, box):
    size = box[2:] - box[:2]
    left, top = np.maximum(0, np.ceil(box[:2] + size * .08)).astype(int)
    right, bottom = np.minimum(gray.shape[::-1], np.floor(box[2:] - size * .08)).astype(int)
    if right - left < 4 or bottom - top < 4:
        return None
    points = cv2.goodFeaturesToTrack(gray[top:bottom, left:right], maxCorners=32,
                                     qualityLevel=.025, minDistance=3, blockSize=3)
    if points is None or len(points) < 4:
        return None
    return points.reshape(-1, 2) + np.float32([left, top])


def _flow(previous, current):
    """One forward/backward LK calculation for all bikes and heads in the image."""
    groups = [(key, track.points) for key, track in previous.tracks.items()
              if track.points is not None]
    if not groups:
        return {}
    before = np.concatenate([points for _, points in groups]).reshape(-1, 1, 2)
    opts = dict(winSize=(15, 15), maxLevel=3,
                criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, .03))
    after, ok, error = cv2.calcOpticalFlowPyrLK(previous.gray, current.gray, before, None, **opts)
    back, reverse, _ = cv2.calcOpticalFlowPyrLK(current.gray, previous.gray, after, None, **opts)
    before, after, back = (points.reshape(-1, 2) for points in (before, after, back))
    h, w = current.gray.shape
    valid = (ok.ravel().astype(bool) & reverse.ravel().astype(bool) & (error.ravel() < 30)
             & (np.linalg.norm(back - before, axis=1) < 1.5)
             & (after[:, 0] >= 0) & (after[:, 0] < w) & (after[:, 1] >= 0) & (after[:, 1] < h))
    result = {}
    start = 0
    for key, points in groups:
        stop = start + len(points)
        mask = valid[start:stop]
        old, new = points[mask], after[start:stop][mask]
        start = stop
        if len(old) < max(4, len(points) * .45):
            continue
        moves = new - old
        residual = np.linalg.norm(moves - np.median(moves, axis=0), axis=1)
        inliers = residual <= max(2.0, np.median(residual) * 2.5)
        old, new = old[inliers], new[inliers]
        if len(old) < 4:
            continue
        old_center, new_center = np.median(old, axis=0), np.median(new, axis=0)
        radii = np.linalg.norm(old - old_center, axis=1)
        spread = np.median(radii)
        scale = 1.0
        if len(old) >= 6 and spread > 4:
            scale = np.clip(np.median(np.linalg.norm(new - new_center, axis=1)) / spread, .8, 1.25)
        box = previous.tracks[key].box.reshape(2, 2)
        result[key] = (((box - old_center) * scale + new_center).reshape(4), new)
    return result


def _overlap(a, b):
    """Fraction of the smaller box covered by both boxes."""
    intersection = np.maximum(0, np.minimum(a[2:], b[2:]) - np.maximum(a[:2], b[:2]))
    area = min(np.prod(a[2:] - a[:2]), np.prod(b[2:] - b[:2]))
    return np.prod(intersection) / max(1, area)


def _follow_parent(box, before, after):
    relative = (box.reshape(2, 2) - before[:2]) / np.maximum(1, before[2:] - before[:2])
    return (after[:2] + relative * (after[2:] - after[:2])).reshape(4)


def _propagate(previous, current):
    elapsed = current.time - previous.time
    if elapsed <= 0 or elapsed > HISTORY_SECONDS or not previous.tracks:
        return {}
    motion = _flow(previous, current)
    tracks = {}
    # Move parents before a head that may need its parent's displacement.
    for key, track in sorted(previous.tracks.items(), key=lambda item: item[1].parent is not None):
        parent = tracks.get((None, track.parent))
        if track.parent is not None and parent is None:
            continue
        if key in motion:
            box, points = motion[key]
            velocity = (box.reshape(2, 2) - track.box.reshape(2, 2)).mean(axis=0) / elapsed
            moved = replace(track, box=box, points=points, velocity=velocity, supported_at=current.time)
        elif current.time - track.supported_at > LOST_SECONDS + 1e-8:
            continue
        else:
            if parent is None:
                box = track.box + np.tile(track.velocity * elapsed, 2)
            else:
                old = previous.tracks[(None, track.parent)].box
                box = _follow_parent(track.box, old, parent.box)
            moved = replace(track, box=box, points=None)
        h, w = current.gray.shape
        x, y, right, bottom = moved.box
        if right > 0 and bottom > 0 and x < w and y < h:
            tracks[key] = moved
    # When a lost track coincides with another of its kind, its identity is ambiguous.
    lost = {key for key, track in tracks.items() if key not in motion and any(
        other != key and (track.parent is None) == (candidate.parent is None)
        and _overlap(track.box, candidate.box) > .55 for other, candidate in tracks.items())}
    return {key: track for key, track in tracks.items()
            if key not in lost and (None, track.parent) not in lost}


def _retire(tracks, subject):
    tracks.pop(subject, None)
    parent, key = subject
    if parent is None:
        for child in [k for k in tracks if k[0] == key]:
            del tracks[child]


def _same_position(a, b):
    intersection = np.prod(np.maximum(0, np.minimum(a[2:], b[2:]) - np.maximum(a[:2], b[:2])))
    union = np.prod(a[2:] - a[:2]) + np.prod(b[2:] - b[:2]) - intersection
    return intersection >= .65 * union


def _apply_observations(frame, tracks):
    for stage in ('motorcycles', 'heads'):
        if stage not in frame.stages:
            continue
        observations = frame.stages[stage]
        measured = {(parent, key): box for key, parent, _, box, _, _ in observations if key is not None}
        conflicts = set()
        for key, parent, _, box, _, invalidation in observations:
            if key is not None:
                continue
            affected = [subject for subject, track in tracks.items()
                        if track.parent is not None and (parent is None or track.parent == parent)
                        and _overlap(box, track.box) > .3]
            if invalidation == 'ambiguous_parent' or len(affected) > 1:
                for subject in affected:
                    _retire(tracks, subject)
            for subject in affected:
                if subject in tracks:
                    tracks[subject] = replace(tracks[subject], raw_class='checking', label='checking',
                                              misses=0)
                    conflicts.add(subject)
        for subject, track in list(tracks.items()):
            if (track.parent is None) != (stage == 'motorcycles') or subject in measured or subject in conflicts:
                continue
            # Flow can remain on background texture after a vehicle leaves. Use
            # actual detector misses, and allow a short gap before retiring it.
            misses = track.misses + 1
            replaced = any(_same_position(track.box, box) for box in measured.values())
            if replaced or (misses >= 2 and frame.time - track.measured_at > DETECTOR_RECHECK_SECONDS):
                _retire(tracks, subject)
            else:
                tracks[subject] = replace(track, misses=misses)
        for key, parent, name, box, confidence, _ in observations:
            if key is None:
                continue
            if parent is not None and (None, parent) not in tracks:
                continue
            subject = (parent, key)
            last = tracks.get(subject)
            # A detector can recycle an ID across a jump. Never carry a helmet vote with it.
            if last is not None and not _overlap(box, last.box):
                distance = np.linalg.norm((box[:2] + box[2:] - last.box[:2] - last.box[2:]) * .5)
                if distance > max(8., np.linalg.norm(box[2:] - box[:2]) * .8):
                    _retire(tracks, subject)
                    last = None
            if parent is None and last is not None:
                for child_key, child in list(tracks.items()):
                    if child.parent == key and child.points is None:
                        tracks[child_key] = replace(child, box=_follow_parent(child.box, last.box, box))
            label = name
            if name in ('no_helmet', 'improper_helmet'):
                agrees = (last is not None and last.raw_class == name
                          and 0 < frame.time - last.measured_at <= VOTE_SECONDS)
                label = name if agrees else 'checking'
            velocity = last.velocity if last is not None else np.zeros(2, dtype=np.float32)
            tracks[subject] = _Track(key, parent, box, _corners(frame.gray, box), velocity,
                                     frame.time, frame.time, name, label, confidence)


class DisplayTimeline:
    """One source generation. Delayed observations replay only the bounded, affected history."""
    def __init__(self):
        self._lock = RLock()
        self.clear()

    def clear(self):
        with self._lock:
            self._frames = []
            self._anchor = None
            self._size = None

    def _ensure(self, index):
        start = index
        while start >= 0 and self._frames[start].tracks is None:
            start -= 1
        previous = self._frames[start] if start >= 0 else self._anchor
        for pos in range(start + 1, index + 1):
            frame = self._frames[pos]
            tracks = _propagate(previous, frame) if previous else {}
            _apply_observations(frame, tracks)
            frame.tracks = tracks
            previous = frame

    def _locate(self, image, sequence, timestamp):
        if self._frames and timestamp < self._frames[-1].time - HISTORY_SECONDS:
            return None
        if self._anchor and sequence <= self._anchor.sequence:
            return None
        frames = self._frames
        index = bisect_left(frames, sequence, key=lambda frame: frame.sequence)
        if index < len(frames) and frames[index].sequence == sequence:
            return index
        if (index and frames[index - 1].time >= timestamp) or (index < len(frames) and frames[index].time <= timestamp):
            return None
        h, w = image.shape[:2]
        if self._size is None:
            scale = min(1, MAX_SIDE / max(w, h))
            self._size = (max(1, round(w * scale)), max(1, round(h * scale)))
        # Optical flow uses only intensity. Resize one channel, not three.
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image.copy()
        if (w, h) != self._size:
            gray = cv2.resize(gray, self._size, interpolation=cv2.INTER_AREA)
        frames.insert(index, _Frame(sequence, timestamp, gray))
        for later in frames[index + 1:]:
            later.tracks = None
        while frames[0].time < frames[-1].time - HISTORY_SECONDS or len(frames) > 128:
            self._ensure(0)
            self._anchor = frames.pop(0)
            index -= 1
        return index if index >= 0 else None

    def observe(self, image, sequence, timestamp, stage, observations):
        """Accept one detector stage per source frame. Boxes use the input image's coordinates."""
        with self._lock:
            index = self._locate(image, sequence, timestamp)
            if index is None or stage in self._frames[index].stages:
                return
            h, w = image.shape[:2]
            sx, sy = self._size[0] / w, self._size[1] / h
            factor = np.float32([sx, sy, sx, sy])
            records = []
            for obs in observations:
                box = np.asarray(obs['bbox'], dtype=np.float32) * factor
                if np.all(np.isfinite(box)) and np.all(box[2:] > box[:2]):
                    records.append((obs['track_id'], obs['parent_id'], obs.get('display_class', obs['class_name']), box,
                                    obs['confidence'], obs.get('invalidation')))
            for frame in self._frames[index:]:
                frame.tracks = None
            self._frames[index].stages[stage] = records

    def advance(self, image, sequence, timestamp):
        """Return display boxes in this image's coordinates, including on repeat reads."""
        with self._lock:
            index = self._locate(image, sequence, timestamp)
            if index is None:
                return []
            self._ensure(index)
            frame = self._frames[index]
            h, w = image.shape[:2]
            scale = np.array([w / self._size[0], h / self._size[1]] * 2)
            limit = np.array([w - 1, h - 1] * 2)
            output = []
            for track in frame.tracks.values():
                label = track.label
                if track.parent is not None and timestamp - track.measured_at > CLASS_FRESH_SECONDS:
                    label = 'checking'
                box = np.clip(np.rint(track.box * scale), 0, limit).astype(int).tolist()
                output.append(dict(track_id=track.key, parent_id=track.parent, bbox=box, class_name=label,
                                   confidence=track.confidence, measured=track.measured_at == frame.time))
            return output
