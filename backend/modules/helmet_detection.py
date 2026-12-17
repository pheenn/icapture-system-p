"""
Helmet Detection Module for iCapture System
Supports both Roboflow Cloud API and Local YOLOv5
"""

import cv2
import sys
import torch
from pathlib import Path
from threading import Lock

sys.path.append(str(Path(__file__).parent.parent))

from config import HELMET_DETECTION_CONFIG, PERFORMANCE_CONFIG
from utils import openvino_backend
from utils.inference_runtime import InferenceRuntime
from utils.logger import get_logger

logger = get_logger('helmet_detector')

# ONNX Runtime otherwise starts one worker per physical core. While a model is
# running that competes with FFmpeg decoding, the preview renderer and Flask.
# Ultralytics does not expose session options, so wrap the session factory.
_onnx_thread_limit = None
_onnx_init_lock = Lock()


def limit_onnx_threads(threads):
    """Apply one process-wide ONNX Runtime thread limit before a model loads."""
    global _onnx_thread_limit
    try:
        threads = max(1, int(threads))
        import onnxruntime
    except (ImportError, TypeError, ValueError):
        return
    with _onnx_init_lock:
        _onnx_thread_limit = threads
        if getattr(onnxruntime, '_icapture_limited', False):
            return
        original = onnxruntime.InferenceSession

        def limited(path_or_bytes, sess_options=None, providers=None,
                    provider_options=None, **kwargs):
            options = sess_options or onnxruntime.SessionOptions()
            options.intra_op_num_threads = _onnx_thread_limit
            options.inter_op_num_threads = PERFORMANCE_CONFIG.get('onnx_inter_threads', 1)
            return original(path_or_bytes, options, providers, provider_options,
                            **kwargs)

        onnxruntime.InferenceSession = limited
        onnxruntime._icapture_limited = True
        logger.info('ONNX Runtime limited to %s inference thread(s)', threads)

# Get local YOLOv5 config
YOLO_CONFIG = HELMET_DETECTION_CONFIG.get('local', {})
YOLO_CONFIG.setdefault('model_path', str(Path(__file__).parent.parent / 'models' / 'yolov5' / 'best.pt'))
YOLO_CONFIG.setdefault('confidence_threshold', 0.6)  # Match config.py threshold
YOLO_CONFIG.setdefault('iou_threshold', 0.45)
YOLO_CONFIG.setdefault('img_size', 640)
# Model class mapping. Class 2 is supported when a three-class model is used.
YOLO_CONFIG.setdefault('classes', {
    0: 'with_helmet',
    1: 'no_helmet',
    2: 'improper_helmet'
})
# Violation classes - include numeric '1' since trained model may use that
YOLO_CONFIG.setdefault('violation_classes', [
    'no_helmet', 'no-helmet',
    'improper_helmet', 'improper-helmet',
    'nutshell_helmet', 'nutshell'
])

# Canonical mapping for the three classes embedded in the deployed model.
# Nutshell means an improperly worn/non-standard helmet; helmet is compliant.
MODEL_CLASS_ALIASES = {
    'nutshell': 'improper_helmet',
    'nutshell_helmet': 'improper_helmet',
    'helmet': 'with_helmet',
    'with-helmet': 'with_helmet',
    'no-helmet': 'no_helmet',
    'improper-helmet': 'improper_helmet',
}


def normalize_model_class(class_name, prioritize_nutshell=False):
    normalized = '_'.join(str(class_name or '').lower().split())
    if prioritize_nutshell and normalized == 'helmet':
        return 'improper_helmet'
    return MODEL_CLASS_ALIASES.get(normalized, normalized)


def is_confirmed_violation(class_name, confidence, violation_classes,
                           class_thresholds=None):
    """Apply a separate confidence floor to each canonical violation class."""
    canonical = normalize_model_class(class_name)
    canonical_violations = {
        normalize_model_class(value) for value in violation_classes
    }
    if canonical not in canonical_violations:
        return False
    threshold = (class_thresholds or {}).get(canonical, 0.0)
    return float(confidence) >= float(threshold)

class HelmetDetector(InferenceRuntime):
    """YOLOv5 helmet detection and classification"""
    
    def __init__(self, model_path=None, confidence=None, device='cuda'):
        """
        Initialize helmet detector
        
        Args:
            model_path: Path to YOLOv5 model weights (.pt file)
            confidence: Minimum detection confidence (0-1)
            device: 'cuda' for GPU or 'cpu'
        """
        self.model_path = model_path or YOLO_CONFIG.get('model_path')
        self.confidence_threshold = (
            YOLO_CONFIG.get('confidence_threshold', 0.6)
            if confidence is None else confidence
        )
        self._torch_device = device if torch.cuda.is_available() else 'cpu'
        size = (640 if Path(self.model_path).suffix.lower() == '.onnx'
                else YOLO_CONFIG.get('img_size', 640))
        self._init_runtime('helmet', size)
        self.classes = YOLO_CONFIG.get('classes', {0: 'helmet', 1: 'no-helmet'})
        self.violation_classes = YOLO_CONFIG.get('violation_classes', ['no-helmet', 'no_helmet'])
        self.class_confidence_thresholds = YOLO_CONFIG.get(
            'class_confidence_thresholds', {})
        self.prioritize_nutshell = HELMET_DETECTION_CONFIG.get(
            'prioritize_nutshell_for_recording', False)
        if self.prioritize_nutshell:
            logger.warning(
                'TEMPORARY nutshell-priority mode enabled: model class helmet '
                'will be evaluated as improper_helmet')
        
        self.error = None
        self.load_model()

    def load_model(self):
        self._start_runtime()

    @staticmethod
    def _validate_model(model):
        labels = {normalize_model_class(v) for v in model.names.values()}
        if model.task != 'detect' or not {'with_helmet', 'no_helmet'} <= labels:
            raise ValueError('Expected helmet and no_helmet object detection labels')

    def _load_accelerated(self):
        path = Path(self.model_path)
        if not path.is_file() or path.suffix.lower() != '.onnx':
            return False
        target = openvino_backend.prepare_model(
            path, 'helmet', self.image_size, names=self.classes)
        device = openvino_backend.active_device() if target else None
        if not device:
            return False
        from ultralytics import YOLO
        self._activate(YOLO(str(target), task='detect'),
                       'openvino-' + openvino_backend.model_device_suffix(device),
                       device, accelerated=True, artifact=target,
                       weights_precision=openvino_backend.OPENVINO_CONFIG['precision'])
        return True

    def _load_reference(self):
        from ultralytics import YOLO
        path = Path(self.model_path)
        if not path.is_file():
            raise FileNotFoundError(f'Missing helmet weights at {path}')
        if path.suffix.lower() == '.onnx':
            limit_onnx_threads(PERFORMANCE_CONFIG.get('onnx_threads', 2))
            self._activate(YOLO(str(path), task='detect'), 'onnxruntime-cpu', 'cpu')
        else:
            self._activate(YOLO(str(path), task='detect'),
                           'torch-' + self._torch_device, self._torch_device)
    
    def detect_helmets(self, frame):
        """
        Detect motorcycles and helmet violations in frame
        
        Args:
            frame: numpy array (BGR image)
        
        Returns:
            list: Detection results, each with:
                - bbox: [x1, y1, x2, y2]
                - class_name: 'with_helmet', 'no_helmet', or 'improper_helmet'
                - confidence: float (0-1)
                - is_violation: bool
        """
        if self.model is None:
            logger.error("Model not loaded, cannot detect")
            return []
        
        try:
            # Run inference with ultralytics YOLO
            results = self._predict(frame, iou=YOLO_CONFIG['iou_threshold'],
                                    conf=self.confidence_threshold)
            self.error = None
            
            # Parse results (ultralytics format)
            detections = []
            
            for result in results:
                if result.boxes is None:
                    continue
                    
                for box in result.boxes:
                    # Get box coordinates
                    x1, y1, x2, y2 = box.xyxy[0].cpu().numpy()
                    conf = float(box.conf[0].cpu().numpy())
                    cls = int(box.cls[0].cpu().numpy())
                    
                    class_name = self.model.names.get(cls, 'unknown')
                    
                    raw_class_name = class_name
                    class_name = normalize_model_class(
                        class_name, self.prioritize_nutshell)
                    violation_thresholds = self.class_confidence_thresholds
                    raw_class_key = str(raw_class_name).strip().lower()
                    if raw_class_key in ('nutshell', 'nutshell_helmet'):
                        violation_thresholds = dict(
                            self.class_confidence_thresholds)
                        violation_thresholds['improper_helmet'] = (
                            HELMET_DETECTION_CONFIG.get(
                                'nutshell_confidence_threshold',
                                violation_thresholds.get(
                                    'improper_helmet', 0.70)))
                    elif (self.prioritize_nutshell and
                          raw_class_key == 'helmet'):
                        violation_thresholds = dict(
                            self.class_confidence_thresholds)
                        violation_thresholds['improper_helmet'] = (
                            HELMET_DETECTION_CONFIG.get(
                                'prioritized_helmet_confidence_threshold',
                                violation_thresholds.get(
                                    'improper_helmet', 0.70)))
                    is_violation = is_confirmed_violation(
                        class_name, conf, self.violation_classes,
                        violation_thresholds)
                    
                    detection = {
                        'bbox': [int(x1), int(y1), int(x2), int(y2)],
                        'class_name': class_name,
                        'confidence': conf,
                        'is_violation': is_violation
                    }
                    
                    # Debug logging
                    logger.debug(
                        "DETECTION: %s (model_class=%s, conf=%.2f, violation=%s)",
                        class_name, raw_class_name, conf, is_violation)
                    
                    detections.append(detection)
            
            return detections
        except Exception as e:
            self.error = 'Helmet inference failed'
            logger.error(f"Detection error: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return []
    
    def extract_rider_bbox(self, detections):
        """
        Extract bounding box for rider with violation
        
        Args:
            detections: List of detection dicts
        
        Returns:
            dict: Best violation detection or None
        """
        violations = [d for d in detections if d['is_violation']]
        
        if not violations:
            return None
        
        # Return highest confidence violation
        best_violation = max(violations, key=lambda x: x['confidence'])
        return best_violation
    
    def draw_detections(self, frame, detections):
        """
        Draw bounding boxes and labels on frame
        
        Args:
            frame: numpy array (BGR)
            detections: List of detection dicts
        
        Returns:
            Annotated frame
        """
        annotated = frame.copy()
        
        for det in detections:
            x1, y1, x2, y2 = det['bbox']
            class_name = det['class_name']
            confidence = det['confidence']
            
            # Color coding
            if det['is_violation']:
                color = (0, 0, 255)  # Red for violations
            else:
                color = (0, 255, 0)  # Green for compliant
            
            # Draw box
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
            
            # Draw label
            label = f"{class_name} {confidence:.2f}"
            label_size, _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 2)
            cv2.rectangle(annotated, (x1, y1 - label_size[1] - 10), 
                         (x1 + label_size[0], y1), color, -1)
            cv2.putText(annotated, label, (x1, y1 - 5), 
                       cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2)
        
        return annotated
    
    def process_frame(self, frame, return_annotated=False):
        """
        Complete frame processing: detect and optionally annotate
        
        Args:
            frame: Input frame
            return_annotated: Whether to return annotated frame
        
        Returns:
            dict: {
                'detections': list of detections,
                'has_violation': bool,
                'best_violation': dict or None,
                'annotated_frame': numpy array (if requested)
            }
        """
        logger.debug(f"process_frame called with frame shape: {frame.shape if frame is not None else 'None'}")
        detections = self.detect_helmets(frame)
        logger.debug("process_frame: got %d detections", len(detections))
        best_violation = self.extract_rider_bbox(detections)
        
        result = {
            'detections': detections,
            'has_violation': best_violation is not None,
            'best_violation': best_violation
        }
        
        if return_annotated:
            result['annotated_frame'] = self.draw_detections(frame, detections)
        
        return result

# Singleton instance
_detector = None

def get_detector():
    """Get or create helmet detector singleton"""
    global _detector
    if _detector is None:
        _detector = HelmetDetector()
    return _detector

if __name__ == '__main__':
    # Test helmet detection with webcam
    print("Testing Helmet Detection Module...")
    detector = HelmetDetector()
    
    cap = cv2.VideoCapture(0)
    
    if not cap.isOpened():
        print("Failed to open camera")
    else:
        print("Press 'q' to quit")
        
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            
            # Process frame
            result = detector.process_frame(frame, return_annotated=True)
            
            # Display results
            if 'annotated_frame' in result:
                cv2.putText(result['annotated_frame'], 
                           f"Violations: {len([d for d in result['detections'] if d['is_violation']])}",
                           (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 255), 2)
                cv2.imshow('Helmet Detection', result['annotated_frame'])
            
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break
        
        cap.release()
        cv2.destroyAllWindows()
