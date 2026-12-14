"""
Unified Helmet Detection Module
Automatically uses Roboflow or Local YOLOv5 based on config
"""

import sys
import time
import base64
from pathlib import Path

import cv2
import requests

sys.path.append(str(Path(__file__).parent.parent))

from config import HELMET_DETECTION_CONFIG
from utils.logger import get_logger

logger = get_logger('helmet_detector_unified')

# Global detector instance
_detector = None


class HybridHelmetDetector:
    """Keep local helmet detection and add temporary Cloud nutshell checks."""

    def __init__(self, local_detector, cloud_config):
        self.local_detector = local_detector
        self.config = cloud_config
        self.client = None
        self.api_key = cloud_config.get('api_key', '').strip()
        self.last_cloud_call = 0.0
        self.last_error_log = 0.0
        self.last_success_log = 0.0
        self.cloud_backoff_until = 0.0

        if not self.api_key:
            logger.warning(
                'Roboflow hybrid mode has no ROBOFLOW_API_KEY; using local fallback')
            return

        self.client = requests.Session()
        logger.info(
            'Roboflow nutshell workflow enabled: %s/%s',
            cloud_config.get('workspace_name'),
            cloud_config.get('workflow_id'))

    @staticmethod
    def _prediction_lists(value):
        """Yield prediction lists from nested Workflow response objects."""
        if isinstance(value, dict):
            predictions = value.get('predictions')
            if isinstance(predictions, list):
                yield predictions
            for nested in value.values():
                yield from HybridHelmetDetector._prediction_lists(nested)
        elif isinstance(value, list):
            for nested in value:
                yield from HybridHelmetDetector._prediction_lists(nested)

    def _cloud_detections(self, frame):
        if self.client is None:
            return []

        now = time.monotonic()
        if now < self.cloud_backoff_until:
            return []
        interval = float(self.config.get('minimum_interval_seconds', 0.5))
        if now - self.last_cloud_call < interval:
            return []
        self.last_cloud_call = now

        try:
            upload_frame = frame
            max_dimension = max(
                320, int(self.config.get('upload_max_dimension', 640)))
            frame_height, frame_width = frame.shape[:2]
            largest_dimension = max(frame_height, frame_width)
            if largest_dimension > max_dimension:
                scale = max_dimension / float(largest_dimension)
                upload_frame = cv2.resize(
                    frame,
                    (max(1, int(frame_width * scale)),
                     max(1, int(frame_height * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            jpeg_quality = max(
                40, min(90, int(self.config.get('upload_jpeg_quality', 70))))
            encoded_ok, encoded_frame = cv2.imencode(
                '.jpg', upload_frame,
                [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
            if not encoded_ok:
                raise RuntimeError('could not encode camera frame')
            image_base64 = base64.b64encode(encoded_frame).decode('ascii')
            url = (
                'https://serverless.roboflow.com/'
                f"{self.config['workspace_name']}/workflows/"
                f"{self.config['workflow_id']}")
            http_response = self.client.post(
                url,
                json={
                    'api_key': self.api_key,
                    'use_cache': False,
                    'inputs': {
                        'image': {'type': 'base64', 'value': image_base64},
                    },
                },
                headers={'Authorization': f'Bearer {self.api_key}'},
                timeout=float(
                    self.config.get('request_timeout_seconds', 8.0)),
            )
            http_response.raise_for_status()
            response_data = http_response.json()
            response = response_data.get('outputs', response_data)

            threshold = float(self.config.get('confidence_threshold', 0.5))
            detections = []
            seen = set()
            prediction_count = 0
            for predictions in self._prediction_lists(response):
                prediction_count += len(predictions)
                for pred in predictions:
                    if not isinstance(pred, dict):
                        continue
                    raw_class = str(
                        pred.get('class') or pred.get('class_name') or '').strip()
                    if raw_class.lower() not in (
                            'nutshell', 'nutshell_helmet', 'improper_helmet'):
                        continue
                    confidence = float(pred.get('confidence', 0.0))
                    if confidence < threshold:
                        continue
                    x = float(pred.get('x', 0.0))
                    y = float(pred.get('y', 0.0))
                    width = float(pred.get('width', 0.0))
                    height = float(pred.get('height', 0.0))
                    bbox = [
                        max(0, int(x - width / 2)),
                        max(0, int(y - height / 2)),
                        min(frame.shape[1], int(x + width / 2)),
                        min(frame.shape[0], int(y + height / 2)),
                    ]
                    signature = tuple(bbox) + (round(confidence, 3),)
                    if signature in seen:
                        continue
                    seen.add(signature)
                    detections.append({
                        'bbox': bbox,
                        'class_name': 'improper_helmet',
                        'confidence': confidence,
                        'is_violation': True,
                        'model_class': raw_class,
                        'source': 'roboflow_cloud',
                    })
                    logger.info(
                        'ROBOFLOW DETECTION: improper_helmet '
                        '(model_class=%s, conf=%.2f, violation=True)',
                        raw_class, confidence)
            if now - self.last_success_log >= 30.0:
                logger.info(
                    'Roboflow Cloud healthy: response received '
                    '(%d raw prediction(s), %d accepted nutshell detection(s))',
                    prediction_count, len(detections))
                self.last_success_log = now
            return detections
        except Exception as exc:
            self.cloud_backoff_until = now + float(
                self.config.get('failure_backoff_seconds', 15.0))
            # Avoid flooding logs during an internet outage.
            if now - self.last_error_log >= 10.0:
                logger.error('Roboflow Cloud failed; local fallback active: %s', exc)
                self.last_error_log = now
            return []

    def process_frame(self, frame, return_annotated=False):
        local = self.local_detector.process_frame(frame, return_annotated=False)
        detections = list(local.get('detections', []))
        detections.extend(self._cloud_detections(frame))
        violations = [item for item in detections if item.get('is_violation')]
        best = max(violations, key=lambda item: item['confidence']) if violations else None
        result = {
            'detections': detections,
            'has_violation': best is not None,
            'best_violation': best,
        }
        if return_annotated:
            result['annotated_frame'] = self.local_detector.draw_detections(
                frame, detections)
        return result

    def draw_detections(self, frame, detections):
        return self.local_detector.draw_detections(frame, detections)

def get_detector():
    """
    Get helmet detector based on configuration mode
    Automatically initializes Roboflow or Local YOLOv5
    """
    global _detector
    
    if _detector is not None:
        return _detector
    
    mode = HELMET_DETECTION_CONFIG.get('mode', 'local').lower()
    
    logger.info(f"Initializing helmet detector in '{mode}' mode...")
    
    if mode == 'hybrid':
        from modules.helmet_detection import get_detector as get_local_detector
        _detector = HybridHelmetDetector(
            get_local_detector(), HELMET_DETECTION_CONFIG['roboflow'])
        logger.info('Hybrid helmet mode initialized (local + Roboflow nutshell)')
        return _detector

    if mode == 'roboflow':
        # Use Roboflow cloud API
        try:
            from modules.helmet_detection_roboflow import get_detector as get_roboflow_detector
            
            config = HELMET_DETECTION_CONFIG['roboflow']
            _detector = get_roboflow_detector(
                api_key=config['api_key'],
                project_name=config['project_name'],
                version=config['version']
            )
            _detector.set_confidence(config['confidence_threshold'])
            
            logger.info("✓ Roboflow detector initialized (cloud mode)")
            
        except Exception as e:
            logger.error(f"Failed to initialize Roboflow detector: {e}")
            logger.warning("Falling back to local YOLOv5...")
            mode = 'local'
    
    if mode == 'local':
        # Use local YOLOv5
        try:
            from modules.helmet_detection import get_detector as get_local_detector
            
            _detector = get_local_detector()
            logger.info("✓ Local YOLOv5 detector initialized (offline mode)")
            
        except Exception as e:
            logger.error(f"Failed to initialize local detector: {e}")
            raise RuntimeError("No helmet detection backend available!")
    
    return _detector


def process_frame(frame):
    """
    Process frame using active detector
    
    Args:
        frame: Input image frame
        
    Returns:
        dict: Detection results
    """
    detector = get_detector()
    return detector.process_frame(frame)


def draw_detections(frame, detections):
    """
    Draw detection bounding boxes
    
    Args:
        frame: Input image
        detections: List of detections
        
    Returns:
        Annotated frame
    """
    detector = get_detector()
    return detector.draw_detections(frame, detections)


# Test function
if __name__ == "__main__":
    print("Testing Unified Helmet Detector\n")
    
    detector = get_detector()
    
    mode = HELMET_DETECTION_CONFIG.get('mode', 'local')
    print(f"Active mode: {mode}")
    print(f"Detector type: {type(detector).__name__}")
    
    if hasattr(detector, 'model'):
        print("✓ Detector ready to process frames")
    else:
        print("⚠ Detector initialization incomplete")
