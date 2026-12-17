"""Analysis and pending-alert rules shared by the live and uploaded camera sources."""
from config import (MOTORCYCLE_GATE_CONFIG, TEMP_BYPASS_MOTORCYCLE_GATE,
                    TEMP_FORCE_RECORDED_VIOLATION_TYPE)
from modules.violation_logic import Detection


def model_problem(helmet, motorcycle):
    if TEMP_BYPASS_MOTORCYCLE_GATE or not MOTORCYCLE_GATE_CONFIG['enabled']:
        return 'Enable motorcycle verification to process riders'
    if TEMP_FORCE_RECORDED_VIOLATION_TYPE != 'original':
        return 'Disable recording label overrides to process riders'
    if getattr(getattr(helmet, 'local_detector', helmet), 'model', None) is None:
        return 'Helmet model unavailable. Check the weights and class labels.'
    if getattr(motorcycle, 'model', None) is None:
        return 'Motorcycle model unavailable. Check the COCO weights.'
    return None


def _heads(helmet, frame):
    result = helmet.process_frame(frame)
    error = getattr(getattr(helmet, 'local_detector', helmet), 'error', None)
    if error:
        raise RuntimeError(error)
    return result['detections']


def local_photo_verifier(helmet):
    detector = getattr(helmet, 'local_detector', helmet)
    return lambda frame: _heads(detector, frame)


def analyze_frame(pair, helmet, pipeline):
    return pipeline.analyze(pair, lambda frame: _heads(helmet, frame), review_pass=True)


def pending_candidate(manager, pair, head):
    detection = Detection(violation_type=head['class_name'], confidence=head['confidence'],
                          bbox=head['bbox'], timestamp=pair.timestamp, tracking_id=head['tracking_id'])
    result = manager.process_detection(detection, pair.camera_info)
    return (detection, result['violation_code']) if result['should_log'] else (detection, None)
