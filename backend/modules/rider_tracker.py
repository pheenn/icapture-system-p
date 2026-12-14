"""Lightweight spatial tracker for separating simultaneous violation riders."""

import threading
import time
from collections import defaultdict

import numpy as np


class RiderTracker:
    """Assign stable camera-scoped IDs to nearby detections across frames."""

    def __init__(self, timeout_seconds=4.0, maximum_distance_ratio=0.18):
        self.timeout_seconds = timeout_seconds
        self.maximum_distance_ratio = maximum_distance_ratio
        self._tracks = defaultdict(dict)
        self._next_id = 1
        self._lock = threading.Lock()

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
            # Assign larger/clearer boxes first when several riders coexist.
            ordered = sorted(
                detections,
                key=lambda detection: self._box_properties(
                    self._tracking_bbox(detection, frame_shape))[2],
                reverse=True)

            for detection in ordered:
                bbox = self._tracking_bbox(detection, frame_shape)
                bike_id = detection.get('motorcycle_match', {}).get(
                    'matched_motorcycle', {}).get('_track_id')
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

                if best_id is None:
                    best_id = f"{camera_key}:R{self._next_id}"
                    self._next_id += 1
                else:
                    available_tracks.remove(best_id)

                tracks[best_id] = {
                    'center': (center_x, center_y),
                    'area': area,
                    'updated_at': now,
                    'bike_id': bike_id,
                }
                detection['tracking_id'] = best_id

        return detections
