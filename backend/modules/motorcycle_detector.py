"""
Motorcycle Detection Gate for iCapture System
Uses pretrained YOLOv5 (COCO) to verify motorcycle presence in frame
before allowing helmet violation capture.

PURPOSE: Prevents false violations on pedestrians, cyclists, etc.
Only riders ON a motorcycle should trigger helmet violation capture.
"""

import cv2
import numpy as np
import sys
import time
from collections import deque
from pathlib import Path

sys.path.append(str(Path(__file__).parent.parent))

from utils.logger import get_logger
from utils import openvino_backend
from utils.inference_runtime import InferenceRuntime
from utils.performance import observe
from config import MOTORCYCLE_GATE_CONFIG, PERFORMANCE_CONFIG

logger = get_logger('motorcycle_detector')

# COCO class index for motorcycle = 3
# Also detect bicycle (1) to explicitly EXCLUDE it
MOTORCYCLE_CLASS_ID = 3
BICYCLE_CLASS_ID = 1

# Detection thresholds
DEFAULT_MOTORCYCLE_CONFIDENCE = 0.35  # Lower threshold to avoid missing motorcycles
DEFAULT_OVERLAP_IOU_THRESHOLD = 0.15  # Minimum overlap between helmet bbox and motorcycle bbox


def _compute_iou(box_a, box_b):
    """
    Compute Intersection over Union (IoU) between two bounding boxes.
    
    Args:
        box_a: [x1, y1, x2, y2]
        box_b: [x1, y1, x2, y2]
    
    Returns:
        float: IoU value (0-1)
    """
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])
    
    inter_area = max(0, x2 - x1) * max(0, y2 - y1)
    
    area_a = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
    area_b = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
    
    union_area = area_a + area_b - inter_area
    
    if union_area == 0:
        return 0.0
    
    return inter_area / union_area


def _compute_containment(inner_box, outer_box):
    """
    Compute how much of inner_box is contained within outer_box.
    This is more useful than IoU when the helmet bbox is much smaller
    than the motorcycle bbox.
    
    Args:
        inner_box: [x1, y1, x2, y2] - the helmet/rider bbox
        outer_box: [x1, y1, x2, y2] - the motorcycle bbox
    
    Returns:
        float: Fraction of inner_box area that overlaps with outer_box (0-1)
    """
    x1 = max(inner_box[0], outer_box[0])
    y1 = max(inner_box[1], outer_box[1])
    x2 = min(inner_box[2], outer_box[2])
    y2 = min(inner_box[3], outer_box[3])
    
    inter_area = max(0, x2 - x1) * max(0, y2 - y1)
    
    inner_area = (inner_box[2] - inner_box[0]) * (inner_box[3] - inner_box[1])
    
    if inner_area == 0:
        return 0.0
    
    return inter_area / inner_area


def _is_above_motorcycle(helmet_box, moto_box, vertical_tolerance=0.5):
    """
    Check if the helmet/rider bbox is positioned above or overlapping
    with the motorcycle bbox (rider sits ON the motorcycle).
    
    A rider's head/helmet is typically above the motorcycle body, so we
    check if the helmet bbox is vertically near/above the motorcycle top.
    
    Args:
        helmet_box: [x1, y1, x2, y2] - helmet/rider detection
        moto_box: [x1, y1, x2, y2] - motorcycle detection
        vertical_tolerance: How far above the motorcycle top the helmet can be
                           (as fraction of motorcycle height)
    
    Returns:
        bool: True if helmet is positioned above/on the motorcycle
    """
    moto_height = moto_box[3] - moto_box[1]
    moto_width = moto_box[2] - moto_box[0]
    
    helmet_center_x = (helmet_box[0] + helmet_box[2]) / 2
    helmet_bottom = helmet_box[3]
    
    # Helmet center X should be within motorcycle horizontal span (with margin)
    x_margin = moto_width * 0.3
    if helmet_center_x < (moto_box[0] - x_margin) or helmet_center_x > (moto_box[2] + x_margin):
        return False
    
    # Helmet bottom should be above motorcycle bottom, and not too far above motorcycle top
    max_above = moto_box[1] - (moto_height * vertical_tolerance)
    if helmet_bottom < max_above:
        return False  # Too far above the motorcycle
    
    if helmet_box[1] > moto_box[3]:
        return False  # Helmet is entirely below motorcycle (unlikely rider)
    
    return True


class MotorcycleDetector(InferenceRuntime):
    """
    Detects motorcycles in frames using a pretrained COCO YOLOv5 model.
    Acts as a gate: only allows helmet violation capture when a motorcycle
    is confirmed in the scene near the detected helmet violation.
    """
    
    def __init__(self, confidence=None, overlap_threshold=None):
        """
        Initialize motorcycle detector.
        
        Args:
            confidence: Minimum confidence for motorcycle detection
            overlap_threshold: Minimum spatial relationship score between
                             helmet bbox and motorcycle bbox
        """
        self.config = MOTORCYCLE_GATE_CONFIG
        self.confidence = (confidence if confidence is not None else
                           self.config.get('confidence_threshold',
                                           DEFAULT_MOTORCYCLE_CONFIDENCE))
        self.overlap_threshold = (
            overlap_threshold if overlap_threshold is not None else
            self.config.get('overlap_threshold', DEFAULT_OVERLAP_IOU_THRESHOLD))
        self._init_runtime('motorcycle', self.config.get('image_size', 640))
        self._motion_histories = {}
        self._motion_details = {}
        self._active_tracks = {}
        self._next_track_id = 1
        self._recent_motorcycles = {}
        self.error = None
        self._load_model()

    def reset_camera(self, camera_id):
        """Start a fresh tracking and motion history for this camera connection."""
        key = camera_id or 'legacy-camera'
        self._active_tracks.pop(key, None)
        self._recent_motorcycles.pop(key, None)
        for state in (self._motion_histories, self._motion_details):
            for track in list(state):
                if track[0] == key:
                    del state[track]

    def _remember_motorcycles(self, camera_id, motorcycles):
        """Keep the latest real detections for brief detector dropouts."""
        if not motorcycles:
            return
        key = camera_id or 'legacy-camera'
        self._recent_motorcycles[key] = (
            time.monotonic(),
            [dict(motorcycle) for motorcycle in motorcycles],
        )

    def _get_recent_motorcycles(self, camera_id):
        """Return an unexpired motorcycle snapshot for this camera only."""
        cache = getattr(self, '_recent_motorcycles', {})
        key = camera_id or 'legacy-camera'
        snapshot = cache.get(key)
        if snapshot is None:
            return []
        detected_at, motorcycles = snapshot
        max_age = self.config.get('recent_detection_max_age_seconds', 1.0)
        if time.monotonic() - detected_at > max_age:
            cache.pop(key, None)
            return []
        return [dict(motorcycle) for motorcycle in motorcycles]

    def _valid_rider_evidence(self, bbox, frame_shape):
        """Reject head/helmet boxes too small to be reliable evidence."""
        frame_height, frame_width = frame_shape[:2]
        width = max(0, bbox[2] - bbox[0])
        height = max(0, bbox[3] - bbox[1])
        area_ratio = (width * height) / float(max(1, frame_width * frame_height))
        return (
            width >= self.config.get('minimum_rider_width', 48) and
            height >= self.config.get('minimum_rider_height', 48) and
            area_ratio >= self.config.get('minimum_rider_area_ratio', 0.0012)
        )

    @staticmethod
    def _bbox_center(bbox):
        return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)

    def _assign_motorcycle_tracks(self, camera_id, motorcycles, frame_shape, now=None):
        """Assign detections to independent, short-lived motorcycle tracks."""
        if not hasattr(self, '_active_tracks'):
            self._active_tracks = {}
        if not hasattr(self, '_next_track_id'):
            self._next_track_id = 1
        if not hasattr(self, '_motion_details'):
            self._motion_details = {}
        camera_key = camera_id or 'legacy-camera'
        now = time.monotonic() if now is None else now
        frame_height, frame_width = frame_shape[:2]
        frame_diagonal = max(1.0, float(np.hypot(frame_width, frame_height)))
        timeout = self.config.get('track_timeout_seconds', 4.0)
        max_distance = self.config.get(
            'track_assignment_max_distance_ratio', 0.18)
        tracks = self._active_tracks.setdefault(camera_key, {})

        for track_id in list(tracks):
            if now - tracks[track_id]['seen_at'] > timeout:
                tracks.pop(track_id, None)
                self._motion_histories.pop((camera_key, track_id), None)
                self._motion_details.pop((camera_key, track_id), None)

        unused_track_ids = set(tracks)
        for motorcycle in sorted(
                motorcycles, key=lambda item: item.get('confidence', 0.0),
                reverse=True):
            bbox = motorcycle['bbox']
            center = self._bbox_center(bbox)
            width = max(1.0, bbox[2] - bbox[0])
            height = max(1.0, bbox[3] - bbox[1])
            best_track_id = None
            best_score = float('-inf')

            for track_id in unused_track_ids:
                previous = tracks[track_id]
                previous_bbox = previous['bbox']
                previous_width = max(1.0, previous_bbox[2] - previous_bbox[0])
                previous_height = max(1.0, previous_bbox[3] - previous_bbox[1])
                scale_ratio = max(
                    width / previous_width, previous_width / width,
                    height / previous_height, previous_height / height)
                if scale_ratio > self.config.get(
                        'track_assignment_max_scale_ratio', 4.0):
                    continue
                distance_ratio = np.hypot(
                    center[0] - previous['center'][0],
                    center[1] - previous['center'][1]) / frame_diagonal
                overlap = _compute_iou(bbox, previous_bbox)
                if overlap < 0.05 and distance_ratio > max_distance:
                    continue
                score = (overlap * 2.0) - distance_ratio
                if score > best_score:
                    best_score = score
                    best_track_id = track_id

            if best_track_id is None:
                best_track_id = self._next_track_id
                self._next_track_id += 1
            else:
                unused_track_ids.remove(best_track_id)

            tracks[best_track_id] = {
                'bbox': list(bbox), 'center': center, 'seen_at': now,
            }
            motorcycle['_track_id'] = best_track_id

        return motorcycles

    def _crossed_virtual_line(self, observations, frame_shape):
        if not self.config.get('virtual_line_enabled', False):
            return True
        axis = self.config.get('virtual_line_axis', 'y')
        coordinate_index = 0 if axis == 'x' else 1
        dimension = frame_shape[1] if axis == 'x' else frame_shape[0]
        position = min(1.0, max(
            0.0, self.config.get('virtual_line_position', 0.62)))
        hysteresis = max(
            0.0, self.config.get('virtual_line_hysteresis', 0.015))
        coordinates = [item[1][coordinate_index] / max(1.0, dimension)
                       for item in observations]
        crossed_positive = any(value <= position - hysteresis
                               for value in coordinates[:-1]) and (
                                   coordinates[-1] >= position + hysteresis)
        crossed_negative = any(value >= position + hysteresis
                               for value in coordinates[:-1]) and (
                                   coordinates[-1] <= position - hysteresis)
        direction = self.config.get('virtual_line_direction', 'either')
        if direction == 'positive':
            return crossed_positive
        if direction == 'negative':
            return crossed_negative
        return crossed_positive or crossed_negative

    def _confirm_moving_motorcycle(self, camera_id, motorcycle_bbox,
                                    frame_shape, track_id=None, now=None):
        """Require one tracked bike to travel consistently and cross the line."""
        if not hasattr(self, '_motion_details'):
            self._motion_details = {}
        camera_key = camera_id or 'legacy-camera'
        key = (camera_key, track_id if track_id is not None else 'legacy-track')
        now = time.monotonic() if now is None else now
        frame_height, frame_width = frame_shape[:2]
        frame_diagonal = max(1.0, float(np.hypot(frame_width, frame_height)))
        center = self._bbox_center(motorcycle_bbox)
        box_width = max(1.0, motorcycle_bbox[2] - motorcycle_bbox[0])
        box_height = max(1.0, motorcycle_bbox[3] - motorcycle_bbox[1])
        history = self._motion_histories.setdefault(key, deque(maxlen=32))
        timeout = self.config.get('track_timeout_seconds', 4.0)
        while history and now - history[0][0] > timeout:
            history.popleft()

        if history:
            previous_center = history[-1][1]
            center_jump = np.hypot(
                center[0] - previous_center[0], center[1] - previous_center[1]
            ) / frame_diagonal
            if center_jump > self.config.get('track_match_ratio', 0.25):
                history.clear()

        # Do not count the same processed frame twice if multiple helmet boxes
        # happen to match one motorcycle.
        if not history or now - history[-1][0] > 0.05:
            history.append((now, center, box_width, box_height))

        required = self.config.get('required_consecutive_frames', 3)
        if len(history) < required:
            self._motion_details[key] = {
                'track_id': track_id, 'line_crossed': False,
                'direction_consistency': 0.0, 'box_displacement_ratio': 0.0,
            }
            return False, 'waiting_for_consecutive_frames', len(history), 0.0

        observations = list(history)
        elapsed = observations[-1][0] - observations[0][0]
        displacement_pixels = np.hypot(
            observations[-1][1][0] - observations[0][1][0],
            observations[-1][1][1] - observations[0][1][1],
        )
        displacement = displacement_pixels / frame_diagonal
        median_box_width = float(np.median([item[2] for item in observations]))
        box_displacement_ratio = displacement_pixels / max(1.0, median_box_width)

        net_vector = np.array(observations[-1][1]) - np.array(observations[0][1])
        net_length = float(np.linalg.norm(net_vector))
        consistent_steps = 0
        meaningful_steps = 0
        if net_length > 0:
            direction = net_vector / net_length
            for previous, current in zip(observations, observations[1:]):
                step = np.array(current[1]) - np.array(previous[1])
                step_length = float(np.linalg.norm(step))
                if step_length < median_box_width * 0.02:
                    continue
                meaningful_steps += 1
                if float(np.dot(step, direction)) > 0:
                    consistent_steps += 1
        direction_consistency = (
            consistent_steps / meaningful_steps if meaningful_steps else 0.0)
        latest_step = (
            np.array(observations[-1][1]) - np.array(observations[-2][1]))
        latest_step_ratio = float(np.linalg.norm(latest_step)) / max(
            1.0, median_box_width)
        latest_step_forward = bool(
            net_length > 0 and float(np.dot(latest_step, direction)) > 0)
        latest_motion_confirmed = (
            latest_step_forward and
            latest_step_ratio >= self.config.get(
                'minimum_latest_step_box_ratio', 0.0))
        line_crossed = self._crossed_virtual_line(observations, frame_shape)

        if 'minimum_motion_box_ratio' in self.config:
            sufficient_displacement = box_displacement_ratio >= self.config.get(
                'minimum_motion_box_ratio', 0.30)
        else:
            sufficient_displacement = displacement >= self.config.get(
                'minimum_motion_ratio', 0.015)
        moving = (
            elapsed >= self.config.get('minimum_observation_seconds', 0.8) and
            sufficient_displacement and
            meaningful_steps >= self.config.get(
                'minimum_meaningful_motion_steps', 1) and
            direction_consistency >= self.config.get(
                'minimum_direction_consistency', 0.0) and
            latest_motion_confirmed and
            line_crossed
        )
        self._motion_details[key] = {
            'track_id': track_id,
            'elapsed_seconds': elapsed,
            'line_crossed': line_crossed,
            'direction_consistency': direction_consistency,
            'box_displacement_ratio': box_displacement_ratio,
            'meaningful_motion_steps': meaningful_steps,
            'latest_step_box_ratio': latest_step_ratio,
            'latest_motion_confirmed': latest_motion_confirmed,
        }
        if moving:
            method = 'tracked_motorcycle_crossed_line'
        elif not line_crossed:
            method = 'awaiting_virtual_line_crossing'
        elif direction_consistency < self.config.get(
                'minimum_direction_consistency', 0.0):
            method = 'inconsistent_motion'
        elif not latest_motion_confirmed:
            method = 'motorcycle_stopped'
        else:
            method = 'motorcycle_stationary'
        return moving, method, len(observations), displacement
        
    def _load_model(self):
        self._start_runtime()

    @staticmethod
    def _validate_model(model):
        if model.task != 'detect' or model.names.get(MOTORCYCLE_CLASS_ID) != 'motorcycle':
            raise ValueError('Motorcycle detector must use COCO class 3')

    def _load_accelerated(self):
        from ultralytics import YOLO
        path = Path(self.config['model'])
        if not path.is_file():
            return False
        selected = PERFORMANCE_CONFIG.get('motorcycle_backend', 'auto')
        if selected == 'onnx':
            from modules.helmet_detection import limit_onnx_threads
            target = openvino_backend.prepare_onnx(path, 'motorcycle', self.image_size)
            limit_onnx_threads(PERFORMANCE_CONFIG.get('onnx_threads', 2))
            backend, device, weights = 'onnxruntime-cpu', 'cpu', 'fp32'
        elif selected in ('auto', 'openvino'):
            target = openvino_backend.prepare_model(path, 'motorcycle', self.image_size)
            device = openvino_backend.active_device() if target else None
            if not device:
                if selected == 'openvino':
                    raise RuntimeError('Requested OpenVINO backend is unavailable')
                return False
            backend = 'openvino-' + openvino_backend.model_device_suffix(device)
            weights = openvino_backend.OPENVINO_CONFIG['precision']
        else:
            return False
        self._activate(YOLO(str(target), task='detect'), backend, device,
                       accelerated=True, weights_precision=weights, artifact=target,
                       conf=self.confidence, classes=[MOTORCYCLE_CLASS_ID])
        return True

    def _load_reference(self):
        import torch
        from ultralytics import YOLO
        path = Path(self.config['model'])
        if not path.is_file():
            raise FileNotFoundError(f'Missing motorcycle weights at {path}')
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        self._activate(YOLO(str(path)), 'torch-' + device, device,
                       conf=self.confidence, classes=[MOTORCYCLE_CLASS_ID])
    
    def detect_motorcycles(self, frame):
        """
        Detect motorcycles in the given frame.
        
        Args:
            frame: numpy array (BGR image)
        
        Returns:
            list: Motorcycle detections, each with:
                - bbox: [x1, y1, x2, y2]
                - confidence: float
                - class_name: 'motorcycle'
        """
        if self.model is None:
            logger.warning("Motorcycle model not loaded, skipping detection")
            return []
        
        try:
            # Run inference - only detect motorcycle class (3)
            results = self._predict(frame, conf=self.confidence,
                                    classes=[MOTORCYCLE_CLASS_ID])
            
            motorcycles = []
            for result in results:
                if result.boxes is None:
                    continue
                    
                for box in result.boxes:
                    x1, y1, x2, y2 = box.xyxy[0].cpu().numpy()
                    conf = float(box.conf[0].cpu().numpy())
                    
                    motorcycles.append({
                        'bbox': [int(x1), int(y1), int(x2), int(y2)],
                        'confidence': conf,
                        'class_name': 'motorcycle'
                    })
            
            if motorcycles:
                logger.debug(f"Detected {len(motorcycles)} motorcycle(s) in frame")
            
            self.error = None
            return motorcycles

        except Exception as e:
            self.error = 'Motorcycle inference failed'
            logger.error(f"Motorcycle detection error: {e}")
            return []
    
    def is_rider_on_motorcycle(self, helmet_bbox, motorcycles):
        """
        Check if a detected helmet/no-helmet bbox is associated with a motorcycle.
        Uses spatial relationship (containment + vertical positioning) to determine
        if the person is actually riding a motorcycle.
        
        Args:
            helmet_bbox: [x1, y1, x2, y2] from helmet detection
            motorcycles: List of motorcycle detections from detect_motorcycles()
        
        Returns:
            dict: {
                'on_motorcycle': bool,
                'matched_motorcycle': dict or None,
                'relationship_score': float,
                'method': str  # how the match was determined
            }
        """
        if not motorcycles:
            return {
                'on_motorcycle': False,
                'matched_motorcycle': None,
                'relationship_score': 0.0,
                'method': 'no_motorcycles_detected'
            }
        
        best_score = 0.0
        best_motorcycle = None
        best_method = 'none'
        
        for moto in motorcycles:
            moto_bbox = moto['bbox']

            helmet_width = max(1, helmet_bbox[2] - helmet_bbox[0])
            helmet_height = max(1, helmet_bbox[3] - helmet_bbox[1])
            moto_width = max(1, moto_bbox[2] - moto_bbox[0])
            moto_height = max(1, moto_bbox[3] - moto_bbox[1])

            # Perspective guard: a real rider's head is substantially smaller
            # than the motorcycle beneath it.  Without this check, a large
            # foreground face can be paired with a small parked motorcycle in
            # the background merely because their X positions overlap.
            width_ratio = helmet_width / float(moto_width)
            height_ratio = helmet_height / float(moto_height)
            helmet_center_x = (helmet_bbox[0] + helmet_bbox[2]) / 2.0
            horizontal_margin = moto_width * self.config.get(
                'head_horizontal_margin_ratio', 0.25)
            horizontally_aligned = (
                moto_bbox[0] - horizontal_margin <= helmet_center_x <=
                moto_bbox[2] + horizontal_margin
            )
            plausible_scale = 0.05 <= width_ratio <= 1.10 and height_ratio <= 1.50
            if not (plausible_scale and horizontally_aligned):
                logger.debug(
                    'Rejected rider/motorcycle association: implausible scale '
                    '(head/motor width=%.2f, height=%.2f, aligned=%s)',
                    width_ratio, height_ratio, horizontally_aligned)
                continue
            
            # Method 1: Check containment (helmet inside motorcycle bbox area)
            containment = _compute_containment(helmet_bbox, moto_bbox)
            
            # Method 2: Check if helmet is positioned above motorcycle
            max_vertical_gap = self.config.get(
                'maximum_head_to_motorcycle_gap_ratio', 1.50)
            above = _is_above_motorcycle(
                helmet_bbox, moto_bbox, vertical_tolerance=max_vertical_gap)
            
            # Method 3: IoU overlap
            iou = _compute_iou(helmet_bbox, moto_bbox)
            
            # The COCO motorcycle box commonly excludes the rider.  Allow the
            # head to be above the bike by up to roughly one rider-body length;
            # the independent motion gate still rejects parked motorcycles.
            vertical_gap = max(0, moto_bbox[1] - helmet_bbox[3]) / float(moto_height)
            if above:
                proximity_score = max(
                    0.0, 0.30 * (1.0 - vertical_gap / max_vertical_gap))
                score = max(containment, iou, proximity_score)
            else:
                score = max(containment, iou)
            
            if score > best_score:
                best_score = score
                best_motorcycle = moto
                if above and containment > 0:
                    best_method = 'above_and_overlapping'
                elif above:
                    best_method = 'above_motorcycle'
                elif containment > self.overlap_threshold:
                    best_method = 'contained_in_motorcycle'
                elif iou > self.overlap_threshold:
                    best_method = 'iou_overlap'
                else:
                    best_method = 'weak_association'
        
        on_motorcycle = best_motorcycle is not None and best_score >= self.overlap_threshold
        
        if on_motorcycle:
            logger.debug(
                f"Rider-motorcycle match: score={best_score:.2f}, method={best_method}"
            )
        else:
            logger.debug(
                f"No rider-motorcycle match: best_score={best_score:.2f} < threshold={self.overlap_threshold}"
            )
        
        return {
            'on_motorcycle': on_motorcycle,
            'matched_motorcycle': best_motorcycle,
            'relationship_score': best_score,
            'method': best_method
        }
    
    def observe_motorcycles(self, frame, camera_id=None, captured_at=None):
        """Detect motorcycles and update motion history before a violation.

        Helmet detections are intermittent. Observing every AI sample means a
        valid rider can use motion already seen in the preceding frames instead
        of requiring multiple no-helmet detections in a row.
        """
        motorcycles = self.detect_motorcycles(frame)
        tracking_started = time.perf_counter()
        self._assign_motorcycle_tracks(camera_id, motorcycles, frame.shape, now=captured_at)
        for motorcycle in motorcycles:
            # Track sensitive detections too. They cannot authorize a record
            # unless the later spatial-association check is strong enough.
            moving, method, observations, displacement = (
                self._confirm_moving_motorcycle(
                    camera_id, motorcycle['bbox'], frame.shape,
                    track_id=motorcycle.get('_track_id'), now=captured_at))
            detail_key = (
                camera_id or 'legacy-camera', motorcycle.get('_track_id'))
            motorcycle.update({
                '_motion_confirmed': moving,
                '_motion_method': method,
                '_motion_observations': observations,
                '_motion_ratio': displacement,
                '_motion_details': dict(self._motion_details.get(detail_key, {})),
            })
        # Cache after motion metadata is attached so a detector dropout cannot
        # turn a stale bounding box into a fresh movement observation.
        self._remember_motorcycles(camera_id, motorcycles)
        observe('motorcycle_tracking', (time.perf_counter() - tracking_started) * 1000, camera_id)
        return motorcycles

    def filter_violations_by_motorcycle(self, helmet_detections, frame,
                                        camera_id=None, motorcycles=None):
        """
        Filter helmet violation detections to only include those where a 
        motorcycle is present and the rider is on it.
        
        This is the main gate function used by the AI processing pipeline.
        
        Args:
            helmet_detections: List of detection dicts from helmet detector
            frame: The current video frame (for motorcycle detection)
        
        Returns:
            tuple: (filtered_detections, motorcycle_detections, filter_stats)
                - filtered_detections: Only violations confirmed on motorcycles
                - motorcycle_detections: All detected motorcycles
                - filter_stats: dict with filtering statistics
        """
        # Reuse the observation made by the processing loop so YOLO is not run
        # twice for a frame. Legacy callers can still omit it.
        if motorcycles is None:
            motorcycles = self.detect_motorcycles(frame)
            self._remember_motorcycles(camera_id, motorcycles)

        used_recent_history = False
        if not motorcycles:
            motorcycles = self._get_recent_motorcycles(camera_id)
            used_recent_history = bool(motorcycles)
            if used_recent_history:
                logger.info(
                    "Motorcycle gate: using recent motorcycle detection after "
                    "a current-frame detector miss"
                )

        # Keep sensitive current-frame candidates for adaptive confirmation.
        # Low-confidence boxes still need stronger geometry below.
        confirmation_confidence = self.config.get(
            'confirmation_confidence_threshold',
            getattr(self, 'confidence', DEFAULT_MOTORCYCLE_CONFIDENCE))
        
        stats = {
            'total_helmet_detections': len(helmet_detections),
            'motorcycles_detected': len(motorcycles),
            'motorcycles_from_recent_history': used_recent_history,
            'violations_on_motorcycle': 0,
            'violations_filtered_out': 0
        }
        
        if not motorcycles:
            # Fail closed: a face/head/no-helmet box is not evidence that the
            # person is riding. Keep only non-violation overlays and never
            # enqueue a violation without an actual motorcycle detection.
            filtered = [det for det in helmet_detections
                        if not det.get('is_violation', False)]
            stats['violations_filtered_out'] = sum(
                1 for det in helmet_detections if det.get('is_violation', False)
            )
            logger.info(
                "Motorcycle gate: no motorcycle found; filtered %s helmet "
                "violation candidate(s)", stats['violations_filtered_out']
            )
            return filtered, motorcycles, stats
        
        # Check each violation against detected motorcycles
        filtered = []
        for det in helmet_detections:
            if not det.get('is_violation', False):
                # Non-violations (with_helmet) pass through
                filtered.append(det)
                continue

            if not self._valid_rider_evidence(det['bbox'], frame.shape):
                stats['violations_filtered_out'] += 1
                logger.info(
                    "Violation filtered: rider evidence is too small or low quality"
                )
                continue
            
            # Check if this violation is associated with a motorcycle
            match = self.is_rider_on_motorcycle(det['bbox'], motorcycles)
            
            if match['on_motorcycle']:
                if used_recent_history:
                    # A stale, previously-moving box must never authorize a
                    # new record after the motorcycle has stopped or left.
                    stats['violations_filtered_out'] += 1
                    logger.info(
                        "Violation held: current-frame motorcycle detection "
                        "required before recording")
                    continue
                motorcycle_confidence = match['matched_motorcycle'].get(
                    'confidence', 0.0)
                minimum_relationship = self.config.get(
                    'low_confidence_min_relationship', 0.27)
                if (motorcycle_confidence < confirmation_confidence and
                        match['relationship_score'] < minimum_relationship):
                    stats['violations_filtered_out'] += 1
                    logger.info(
                        "Violation filtered: weak low-confidence motorcycle "
                        "association (motorcycle=%.2f, relationship=%.2f)",
                        motorcycle_confidence, match['relationship_score'])
                    continue
                matched_motorcycle = match['matched_motorcycle']
                if '_motion_confirmed' in matched_motorcycle:
                    moving = matched_motorcycle['_motion_confirmed']
                    motion_method = matched_motorcycle['_motion_method']
                    observations = matched_motorcycle['_motion_observations']
                    displacement = matched_motorcycle['_motion_ratio']
                else:
                    moving, motion_method, observations, displacement = (
                        self._confirm_moving_motorcycle(
                            camera_id, matched_motorcycle['bbox'], frame.shape,
                            track_id=matched_motorcycle.get('_track_id')
                        )
                    )
                match.update({
                    'motion_confirmed': moving,
                    'motion_method': motion_method,
                    'motion_observations': observations,
                    'motion_ratio': displacement,
                })
                if not moving:
                    stats['violations_filtered_out'] += 1
                    logger.info(
                        "Violation held: motorcycle stationary or awaiting motion "
                        "confirmation (%s/%s frames, movement=%.3f, method=%s)",
                        observations,
                        self.config.get('required_consecutive_frames', 3),
                        displacement,
                        motion_method,
                    )
                    continue
                # Confirmed: rider on motorcycle without helmet → real violation
                det['motorcycle_match'] = match
                filtered.append(det)
                stats['violations_on_motorcycle'] += 1
                logger.info(
                    "Violation confirmed on moving motorcycle "
                    "(motorcycle=%.2f, score=%.2f, method=%s)",
                    motorcycle_confidence, match['relationship_score'],
                    match['method'])
            else:
                # A motorcycle elsewhere in the scene is insufficient. The
                # violation box must be spatially associated with that bike.
                stats['violations_filtered_out'] += 1
                logger.info(
                    f"Violation filtered: person not on motorcycle "
                    f"(score={match['relationship_score']:.2f})"
                )
        
        logger.info(
            f"Motorcycle gate: {stats['violations_on_motorcycle']}/{stats['total_helmet_detections']} "
            f"violations confirmed on motorcycles"
        )
        
        return filtered, motorcycles, stats


# ============================================
# Singleton Instance
# ============================================

_motorcycle_detector = None

def get_motorcycle_detector():
    """Get or create motorcycle detector singleton."""
    global _motorcycle_detector
    if _motorcycle_detector is None:
        _motorcycle_detector = MotorcycleDetector()
    return _motorcycle_detector


# ============================================
# Test
# ============================================

if __name__ == '__main__':
    print("Testing Motorcycle Detection Gate...")
    print("=" * 60)
    
    detector = MotorcycleDetector()
    
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Failed to open camera")
    else:
        print("Press 'q' to quit")
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            
            motorcycles = detector.detect_motorcycles(frame)
            
            # Draw motorcycle detections
            for moto in motorcycles:
                x1, y1, x2, y2 = moto['bbox']
                cv2.rectangle(frame, (x1, y1), (x2, y2), (255, 165, 0), 2)
                label = f"Motorcycle {moto['confidence']:.2f}"
                cv2.putText(frame, label, (x1, y1 - 10),
                           cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 165, 0), 2)
            
            status = f"Motorcycles: {len(motorcycles)}"
            cv2.putText(frame, status, (10, 30),
                       cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
            
            cv2.imshow('Motorcycle Detection', frame)
            
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
        
        cap.release()
        cv2.destroyAllWindows()
    
    print("\nTest complete!")
