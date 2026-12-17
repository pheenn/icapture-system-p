"""Lightweight spatial tracker for separating simultaneous violation riders."""

import threading
import time
from collections import Counter, defaultdict
from math import hypot

import numpy as np


class RiderTracker:
    """Assign stable camera-scoped IDs to nearby detections across frames."""

    def __init__(self, timeout_seconds=4.0, maximum_distance_ratio=0.18):
        self.timeout_seconds = timeout_seconds
        self.maximum_distance_ratio = maximum_distance_ratio
        self._tracks = defaultdict(dict)
        self._next_id = 1
        self._lock = threading.Lock()

    def reset_camera(self, camera_id):
        """Discard a disconnected camera's tracks and keep IDs unique on reconnect."""
        with self._lock:
            self._tracks.pop(camera_id or 'legacy-camera', None)

    @staticmethod
    def _tracking_bbox(detection, frame_shape):
        match = detection.get('motorcycle_match') or {}
        motorcycle = match.get('matched_motorcycle') or {}
        if not motorcycle:
            return detection['bbox']
        # A passenger and driver share a bike but occupy different positions on it.
        x, y, right, bottom = motorcycle['bbox']
        sx = frame_shape[1] / max(1, right - x)
        sy = frame_shape[0] / max(1, bottom - y)
        a, b, c, d = detection['bbox']
        return [(a - x) * sx, (b - y) * sy, (c - x) * sx, (d - y) * sy]

    @staticmethod
    def _box_properties(bbox):
        width = max(1.0, float(bbox[2] - bbox[0]))
        height = max(1.0, float(bbox[3] - bbox[1]))
        return (
            (bbox[0] + bbox[2]) / 2.0,
            (bbox[1] + bbox[3]) / 2.0,
            width * height,
        )

    @staticmethod
    def _continues_at_edge(track, raw, now):
        """Check motion in image coordinates when a clipped bike box changes shape."""
        dt = now - track['updated_at']
        if not 0 < dt <= .6 or track['velocity'] is None:
            return False
        x, y, area = track['raw']
        dx, dy = raw[0] - x, raw[1] - y
        vx, vy = track['velocity']
        scale = area ** .5
        return (.45 <= raw[2] / area <= 2.4 and hypot(dx, dy) <= 2.5 * scale
                and hypot(dx - vx * dt, dy - vy * dt) <= .85 * scale)

    def assign(self, camera_id, detections, frame_shape, now=None):
        """Mutate detections with distinct stable ``tracking_id`` values."""
        if not detections:
            return detections
        now = time.monotonic() if now is None else now
        camera_key = camera_id or 'legacy-camera'
        diagonal = max(1.0, float(np.hypot(frame_shape[1], frame_shape[0])))

        with self._lock:
            tracks = self._tracks[camera_key]
            expired = [
                track_id for track_id, track in tracks.items()
                if now - track['updated_at'] > self.timeout_seconds
            ]
            for track_id in expired:
                del tracks[track_id]

            available_tracks = set(tracks)
            bike_counts = Counter((d.get('motorcycle_match') or {}).get(
                'matched_motorcycle', {}).get('_track_id') for d in detections)
            # Assign larger/clearer boxes first when several riders coexist.
            ordered = sorted(
                detections,
                key=lambda detection: self._box_properties(
                    self._tracking_bbox(detection, frame_shape))[2],
                reverse=True)

            for detection in ordered:
                bbox = self._tracking_bbox(detection, frame_shape)
                bike = (detection.get('motorcycle_match') or {}).get('matched_motorcycle', {})
                bike_id = bike.get('_track_id')
                raw = self._box_properties(detection['bbox'])
                center_x, center_y, area = self._box_properties(bbox)
                best_id = None
                best_distance = float('inf')
                for track_id in available_tracks:
                    track = tracks[track_id]
                    if track['bike_id'] != bike_id:
                        continue
                    area_ratio = area / max(1.0, track['area'])
                    if not 0.30 <= area_ratio <= 3.30:
                        continue
                    distance = np.hypot(
                        center_x - track['center'][0],
                        center_y - track['center'][1]) / diagonal
                    if (distance <= self.maximum_distance_ratio and
                            distance < best_distance):
                        best_id = track_id
                        best_distance = distance

                # Near the image boundary the motorcycle may lose a wheel or
                # half its width. Only bridge a single unambiguous head on the
                # same motorcycle. Never collapse a driver and passenger.
                if best_id is None and bike_id is not None and bike_counts[bike_id] == 1:
                    x, y, right, bottom = bike['bbox']
                    h, w = frame_shape[:2]
                    if min(x/w, y/h, 1-right/w, 1-bottom/h) <= .02:
                        same = [tid for tid in tracks if tracks[tid]['bike_id'] == bike_id]
                        if len(same) == 1 and self._continues_at_edge(tracks[same[0]], raw, now):
                            best_id = same[0]

                velocity = None
                if best_id is None:
                    best_id = f"{camera_key}:R{self._next_id}"
                    self._next_id += 1
                else:
                    available_tracks.remove(best_id)
                    prior = tracks[best_id]
                    gap = now - prior['updated_at']
                    if 0 < gap <= .6:
                        velocity = tuple((raw[i] - prior['raw'][i]) / gap for i in (0, 1))

                tracks[best_id] = {
                    'center': (center_x, center_y),
                    'area': area,
                    'updated_at': now,
                    'bike_id': bike_id,
                    'raw': raw,
                    'velocity': velocity,
                }
                detection['tracking_id'] = best_id

        return detections
