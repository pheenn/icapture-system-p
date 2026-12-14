"""
Configuration Management for iCapture System
Centralizes all system settings and environment variables

DEFENSE READY: All paths use dynamic resolution for cross-platform compatibility
"""

import os
import platform
import secrets
import shutil
from pathlib import Path
from dotenv import load_dotenv

# Local secrets belong in the ignored project-root .env file. Deployment
# environment variables override it, keeping camera credentials out of code.
load_dotenv(Path(__file__).resolve().parent.parent / '.env')

# ============================================
# Base Directories
# Defense Safe: Uses __file__ for dynamic path resolution
# ============================================
BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / 'backend'
DATA_DIR = BASE_DIR / 'data'
FRONTEND_DIR = BASE_DIR / 'frontend'

# Create data directories if they don't exist
(DATA_DIR / 'violations' / 'faces').mkdir(parents=True, exist_ok=True)
(DATA_DIR / 'violations' / 'plates').mkdir(parents=True, exist_ok=True)
(DATA_DIR / 'evidence').mkdir(parents=True, exist_ok=True)
(DATA_DIR / 'archive').mkdir(parents=True, exist_ok=True)
(DATA_DIR / 'archive' / '.quarantine').mkdir(parents=True, exist_ok=True)
(DATA_DIR / 'logs').mkdir(parents=True, exist_ok=True)

# ============================================
# Database Configuration
# ============================================
DATABASE_CONFIG = {
    'host': os.getenv('DB_HOST', 'localhost'),
    'port': int(os.getenv('DB_PORT', 3306)),
    'user': os.getenv('DB_USER', 'root'),
    'password': os.getenv('DB_PASSWORD', ''),  # Set your MySQL password
    'database': os.getenv('DB_NAME', 'icapture_db'),
    'charset': 'utf8mb4',
    'autocommit': False,
    'pool_size': 10,  # Connection pool size
    'max_overflow': 20
}

# ============================================
# Camera Configuration
# ============================================
# Legacy USB capture is disabled. Managed RTSP cameras are loaded from the
# cameras table by IPCameraManager at application startup.
CAMERA_CONFIG = {}

# Camera reconnection settings
CAMERA_RETRY_ATTEMPTS = 5
CAMERA_RETRY_DELAY = 2  # seconds

# ============================================
# Motorcycle Detection Gate Configuration
# Ensures violations are only captured when rider is ON a motorcycle
# ============================================
MOTORCYCLE_GATE_CONFIG = {
    'enabled': True,  # Set to False to disable motorcycle verification
    'confidence_threshold': 0.15,  # Retain small motorcycles in the road capture zone
    # Low-confidence boxes may be observed for tracking, but cannot authorize
    # a violation record. This prevents background objects from being treated
    # as the rider's motorcycle.
    'confirmation_confidence_threshold': 0.30,
    # A small/blurred moving motorcycle may score below 0.30. Permit it only
    # when geometry is stronger than the known pedestrian false positive.
    'low_confidence_min_relationship': 0.27,
    'overlap_threshold': 0.10,  # Minimum head-to-motorcycle relationship score
    # Safety-first: a helmet classification alone must never create a
    # violation. A detected, spatially-associated, moving motorcycle is
    # mandatory even when the helmet confidence is high.
    'allow_helmet_only_fallback': False,
    # Confirm a rider/motorcycle relationship over time and require the
    # motorcycle itself to move before an incident is stored.
    # Tune with measured camera timestamps and held-out rider passes.
    'required_consecutive_frames': 3,
    'minimum_observation_seconds': float(os.getenv('MOTORCYCLE_MOTION_SECONDS', '0.75')),
    'head_window_seconds': 1.5,
    'head_dropout_seconds': 0.5,
    # Require travel relative to the detected motorcycle size. This is more
    # stable across near/far vehicles than a percentage of the whole frame.
    'minimum_motion_box_ratio': 0.60,
    'minimum_direction_consistency': 0.80,
    # Reject a single detector-box jump: real travel must make forward
    # progress over several samples and still be moving on the latest sample.
    'minimum_meaningful_motion_steps': 2,
    'minimum_latest_step_box_ratio': 0.08,
    # Retained as a secondary diagnostic and legacy-test threshold.
    'minimum_motion_ratio': 0.010,
    'track_match_ratio': 0.25,
    'track_timeout_seconds': 4.0,
    'track_assignment_max_distance_ratio': 0.25,
    # A motorcycle approaching a roadside camera can grow several-fold
    # between one-second CPU inference samples without becoming a new track.
    'track_assignment_max_scale_ratio': 4.0,
    # A fixed roadside camera can require an actual road-line crossing. The
    # normalized Y coordinate is measured from the top of the image. Tune this
    # value for the installed camera after viewing its road framing.
    'virtual_line_enabled': os.getenv(
        'MOTORCYCLE_VIRTUAL_LINE_ENABLED', 'false').lower() == 'true',
    'virtual_line_axis': os.getenv('MOTORCYCLE_VIRTUAL_LINE_AXIS', 'y').lower(),
    'virtual_line_position': float(os.getenv(
        'MOTORCYCLE_VIRTUAL_LINE_POSITION', '0.62')),
    'virtual_line_hysteresis': float(os.getenv(
        'MOTORCYCLE_VIRTUAL_LINE_HYSTERESIS', '0.015')),
    # positive = left-to-right for X or top-to-bottom for Y; negative is the
    # reverse. "either" supports a two-way road.
    'virtual_line_direction': os.getenv(
        'MOTORCYCLE_VIRTUAL_LINE_DIRECTION', 'either').lower(),
    # Helmet and motorcycle detections can flicker on alternating frames.
    # Reuse only a very recent real motorcycle detection; spatial matching and
    # motion confirmation are still mandatory before saving a violation.
    'recent_detection_max_age_seconds': 0.35,
    # A helmet/head can sit well above the motorcycle detector's box because
    # the COCO box often covers only the wheels and body, not the rider.
    'maximum_head_to_motorcycle_gap_ratio': 1.50,
    'head_horizontal_margin_ratio': 0.25,
    # Reject tiny false detections that cannot provide defensible evidence.
    # The violation model returns a head/helmet box, not a full-rider box.
    # These limits therefore validate head evidence and must not require a
    # rider-sized 48x48 region.
    'minimum_rider_width': 20,
    'minimum_rider_height': 20,
    'minimum_rider_area_ratio': 0.0002,
    # Absolute local path prevents startup from silently attempting a network
    # download when app.py is launched from the project root.
    'model': str(BACKEND_DIR / 'yolov5su.pt'),
    # Small motorcycles were missed in the main camera until they were already
    # leaving the scene. 640 retains enough road detail to build motion history.
    'image_size': int(os.getenv('MOTORCYCLE_DETECTION_IMAGE_SIZE', '640')),
}

# ============================================
# Helmet Detection Configuration
# DEFENSE READY: Default mode set to 'local' for offline operation
# ============================================
CUSTOM_HELMET_MODEL = BACKEND_DIR / 'models' / 'yolov5' / 'best.pt'
PUBLIC_HELMET_MODEL = BACKEND_DIR / 'models' / 'helmet' / 'helmet.onnx'
DEFAULT_HELMET_MODEL = (CUSTOM_HELMET_MODEL if CUSTOM_HELMET_MODEL.is_file()
                        or not PUBLIC_HELMET_MODEL.is_file() else PUBLIC_HELMET_MODEL)
HELMET_DETECTION_CONFIG = {
    # Detection mode: 'local' (OFFLINE - Defense Default) or 'roboflow' (ONLINE - Backup)
    # Defense Safe: 'local' mode prevents internet lag during demo
    # Normal production mode: use the local two-class helmet model only.
    'mode': os.getenv('HELMET_DETECTION_MODE', 'local'),
    
    # Roboflow Cloud API Settings (Backup mode - requires internet)
    'roboflow': {
        # Never keep a private key in source control.
        'api_key': os.getenv('ROBOFLOW_API_KEY', ''),
        'workspace_name': os.getenv('ROBOFLOW_WORKSPACE', 'chitboy23'),
        'workflow_id': os.getenv('ROBOFLOW_WORKFLOW_ID', 'nutshell-hktl1'),
        'confidence_threshold': float(
            os.getenv('ROBOFLOW_NUTSHELL_CONFIDENCE', '0.50')),
        # Bound Cloud API usage and avoid sending every camera frame.
        'minimum_interval_seconds': float(
            os.getenv('ROBOFLOW_MIN_INTERVAL_SECONDS', '0.50')),
        # These only affect the copy uploaded for Cloud inference. Evidence and
        # dashboard frames retain their original resolution and quality.
        'upload_max_dimension': int(
            os.getenv('ROBOFLOW_UPLOAD_MAX_DIMENSION', '640')),
        'upload_jpeg_quality': int(
            os.getenv('ROBOFLOW_UPLOAD_JPEG_QUALITY', '70')),
        'request_timeout_seconds': float(
            os.getenv('ROBOFLOW_REQUEST_TIMEOUT_SECONDS', '8')),
        'failure_backoff_seconds': float(
            os.getenv('ROBOFLOW_FAILURE_BACKOFF_SECONDS', '15')),
    },
    
    # Local YOLOv5 Settings (PRIMARY MODE - No internet required)
    # Defense Safe: Runs completely offline using local model weights
    'local': {
        'model_path': os.getenv('HELMET_MODEL_PATH') or str(DEFAULT_HELMET_MODEL),
        'device': 'cpu',  # Will auto-detect GPU in detector module
        'img_size': int(os.getenv('HELMET_DETECTION_IMAGE_SIZE', '640')),
        'confidence_threshold': 0.5,
        'iou_threshold': 0.45,
        'classes': {
            0: 'with_helmet',
            1: 'no_helmet',
        },
        'violation_classes': ['no_helmet', 'no-helmet'],
        'class_confidence_thresholds': {
            'no_helmet': 0.50,
        },
    },
    
    # Common settings
    # Keep disabled outside a controlled recording session. When enabled, the
    # ambiguous model output "helmet" is treated as improper_helmet.
    'prioritize_nutshell_for_recording': False,
    # Normal two-class classification: compliant helmet or no helmet.
    'classes': ['helmet', 'no_helmet']
}

# Backward compatibility for modules still expecting YOLO_CONFIG
# This reconstructs the original YOLO_CONFIG structure from the new HELMET_DETECTION_CONFIG
YOLO_CONFIG = {
    # Only no-helmet detections are violations in normal operation.
    'violation_classes': ['no_helmet', 'no-helmet'],
    # Defense Safe: Model path now uses relative paths from HELMET_DETECTION_CONFIG
    'model_path': HELMET_DETECTION_CONFIG['local']['model_path'],
    'confidence_threshold': HELMET_DETECTION_CONFIG['local']['confidence_threshold'],
    'iou_threshold': HELMET_DETECTION_CONFIG['local']['iou_threshold'],
    'img_size': HELMET_DETECTION_CONFIG['local']['img_size'],
    'class_confidence_thresholds': HELMET_DETECTION_CONFIG['local'][
        'class_confidence_thresholds'],
}

# Temporary controlled-recording override. Only future confirmed violations
# are relabeled; existing database records are never modified. Set this to
# "original" through the environment to restore normal class-specific labels.
TEMP_FORCE_RECORDED_VIOLATION_TYPE = os.getenv(
    'TEMP_FORCE_RECORDED_VIOLATION_TYPE', 'original'
).strip().lower()

# Temporary controlled-recording bypass. This intentionally allows confirmed
# helmet violations to proceed without motorcycle association. Set to false
# immediately after the recording session.
TEMP_BYPASS_MOTORCYCLE_GATE = os.getenv(
    'TEMP_BYPASS_MOTORCYCLE_GATE', 'false'
).strip().lower() in ('true', '1', 'yes', 'on')

# ============================================
# OCR Configuration (Tesseract)
# DEFENSE READY: Auto-detects Tesseract installation across platforms
# ============================================

def _find_tesseract_path():
    """
    Auto-detect Tesseract OCR installation path across different platforms
    Defense Safe: No hardcoded paths - works on any computer
    
    Returns:
        str: Path to tesseract executable or 'tesseract' for system PATH
    """
    # First, check if tesseract is in system PATH
    tesseract_cmd = shutil.which('tesseract')
    if tesseract_cmd:
        return tesseract_cmd
    
    # Platform-specific search paths
    if platform.system() == 'Windows':
        # Common Windows installation paths
        possible_paths = [
            r'C:\Program Files\Tesseract-OCR\tesseract.exe',
            r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
            os.path.expanduser(r'~\AppData\Local\Programs\Tesseract-OCR\tesseract.exe'),
        ]
        for path in possible_paths:
            if os.path.exists(path):
                return path
    
    elif platform.system() == 'Linux':
        # Common Linux paths
        possible_paths = ['/usr/bin/tesseract', '/usr/local/bin/tesseract']
        for path in possible_paths:
            if os.path.exists(path):
                return path
    
    elif platform.system() == 'Darwin':  # macOS
        # Common macOS paths (Homebrew)
        possible_paths = [
            '/usr/local/bin/tesseract',
            '/opt/homebrew/bin/tesseract',
            '/usr/bin/tesseract'
        ]
        for path in possible_paths:
            if os.path.exists(path):
                return path
    
    # Fallback: assume it's in PATH
    return 'tesseract'

OCR_CONFIG = {
    # Defense Safe: Auto-detected path works on Windows/Linux/Mac
    'tesseract_cmd': _find_tesseract_path(),
    'config': '--psm 7 --oem 3 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-',
    'min_confidence': 0.5,  # Minimum OCR confidence
    # Target motorcycle format: exactly three digits followed by three
    # letters. Separators are removed before validation (529-VXI -> 529VXI).
    'philippine_plate_pattern': r'^\d{3}[A-Z]{3}$'
}

# ============================================
# License Plate Detection Configuration (YOLO11)
# ============================================
PLATE_MODEL = BACKEND_DIR / 'models' / 'plate' / 'best.pt'
PLATE_DETECTION_CONFIG = {
    'enabled': os.getenv('PLATE_DETECTION_ENABLED', str(PLATE_MODEL.is_file())).lower() == 'true',
    'model_path': str(PLATE_MODEL),
    'confidence_threshold': float(os.getenv('PLATE_DETECTION_CONFIDENCE', '0.50')),
    'image_size': int(os.getenv('PLATE_DETECTION_IMAGE_SIZE', '640')),
    # Extra pixels around the YOLO box prevent edge characters being clipped.
    'crop_padding_ratio': float(os.getenv('PLATE_CROP_PADDING_RATIO', '0.05')),
    # Keep the contour detector available if the model cannot load or finds no plate.
    # Contour fallback mistook grass/road texture for a plate. In production,
    # only the trained plate model may create plate evidence.
    'opencv_fallback': os.getenv('PLATE_OPENCV_FALLBACK', 'false').lower() == 'true',
    # If the plate box is missed, preserve the most active full frame from the
    # paired plate camera so the motorcycle and a human-visible plate can still
    # be reviewed as evidence.
    'save_full_frame_fallback': os.getenv(
        'PLATE_SAVE_FULL_FRAME_FALLBACK', 'true').lower() == 'true',
    # The road layout places the main/helmet camera before the plate camera.
    # After a violation, monitor only future frames until a plate actually
    # enters the paired camera. The timeout prevents a missing rider/plate from
    # blocking the logging worker indefinitely.
    'event_wait_timeout_seconds': float(os.getenv(
        'PLATE_EVENT_WAIT_TIMEOUT_SECONDS', '10.0')),
    # Keep a short burst after the first plate detection so OCR can select a
    # sharper view than the entry frame.
    'post_detection_capture_seconds': float(os.getenv(
        'PLATE_POST_DETECTION_CAPTURE_SECONDS', '1.5')),
    'pre_detection_capture_seconds': float(os.getenv(
        'PLATE_PRE_DETECTION_CAPTURE_SECONDS', '1.0')),
}

# ============================================
# Violation Logic Configuration
# ============================================
VIOLATION_CONFIG = {
    'duplicate_window': 30,  # 30 seconds - ONE violation per person
    'consecutive_frames': 1,  # Record the first confirmed moving-vehicle detection
    'helmet_confidence_threshold': 0.5,
    'max_violations_per_minute': 10,  # System overload protection
    'face_quality_threshold': 0.5,  # Minimum face image quality
    'plate_quality_threshold': 0.4  # Minimum plate image quality
}

# ============================================
# Image Storage Configuration
# Defense Safe: All paths use dynamic DATA_DIR
# ============================================
STORAGE_CONFIG = {
    'face_dir': str(DATA_DIR / 'violations' / 'faces'),
    'plate_dir': str(DATA_DIR / 'violations' / 'plates'),
    'image_format': 'jpg',
    'jpeg_quality': 85,  # JPEG compression quality (0-100)
    'max_image_size': (800, 600),  # Max dimensions for stored images
}

# ============================================
# Evidence Storage Management Configuration
# ============================================
EVIDENCE_STORAGE_CONFIG = {
    'active_dir': str(DATA_DIR / 'evidence'),
    'archive_dir': str(DATA_DIR / 'archive'),
    'quarantine_dir': str(DATA_DIR / 'archive' / '.quarantine'),
    'legacy_dir': str(DATA_DIR / 'violations'),
    'default_retention_days': 90,
    'default_archive_retention_days': 365,
    'default_cooldown_seconds': 30,
    'default_warning_threshold': 80,
    'default_critical_threshold': 90,
    'default_emergency_threshold': 95,
    'default_jpeg_quality': 85,
    'default_max_width': 1280,
    'default_max_height': 720,
    'maintenance_interval_seconds': 3600,
    # Preserve every new violation unless explicitly disabled by the operator.
    'preserve_all_evidence': os.getenv(
        'PRESERVE_ALL_EVIDENCE', 'true').lower() == 'true',
}

# ============================================
# Flask API Configuration
# ============================================
FLASK_CONFIG = {
    'host': os.getenv('FLASK_HOST', '127.0.0.1'),
    'port': 5000,
    'debug': False,
    'threaded': True,
    'secret_key': os.getenv('SECRET_KEY') or secrets.token_hex(32)
}

# CORS settings
CORS_CONFIG = {
    'origins': ['http://localhost:5000', 'http://127.0.0.1:5000'],
    'methods': ['GET', 'POST', 'PUT', 'DELETE'],
    'allow_headers': ['Content-Type', 'Authorization']
}

# ============================================
# Logging Configuration
# Defense Safe: Uses dynamic DATA_DIR for logs
# ============================================
LOGGING_CONFIG = {
    'log_dir': str(DATA_DIR / 'logs'),
    'log_file': 'icapture.log',
    'level': 'INFO',  # DEBUG, INFO, WARNING, ERROR, CRITICAL
    'format': '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    'max_bytes': 10 * 1024 * 1024,  # 10MB per log file
    'backup_count': 5  # Keep 5 backup log files
}

# ============================================
# Performance Configuration
# ============================================
PERFORMANCE_CONFIG = {
    'processing_fps': max(1, min(15, float(os.getenv('CAMERA_AI_FPS', '4')))),
    'preview_fps': 12,  # Smooth preview without wasting CPU on duplicate encodes
    'show_detection_overlay': os.getenv('DETECTION_OVERLAY', 'true').lower() == 'true',
    'max_frame_age_seconds': 1.0,
    # CPU inference must leave time for OpenCV/FFmpeg to drain RTSP streams.
    # A violation runs both the helmet and motorcycle models, so continuously
    # consuming the AI queue can otherwise make an otherwise healthy preview
    # appear frozen. This does not limit camera capture or dashboard FPS.
    'cpu_processing_fps': max(1, float(os.getenv('CPU_AI_FPS', '4'))),
    # Two inference threads materially reduce occasional multi-second CPU
    # latency while leaving capacity on a multi-core host for RTSP decoding
    # and MJPEG responses.
    'cpu_torch_threads': 2,
    'frame_skip': 2,  # Process every Nth frame when under load
    'gpu_batch_size': 4,  # Batch size for GPU processing
    'enable_gpu': True,  # Use GPU acceleration if available
    'max_cpu_percent': 80,  # Reduce processing if CPU exceeds this
    'max_memory_percent': 80  # Reduce processing if memory exceeds this
}

# ============================================
# Dashboard Configuration
# ============================================
DASHBOARD_CONFIG = {
    'refresh_interval': 5,  # seconds - auto-refresh interval
    'violations_per_page': 20,  # Pagination
    'max_live_violations': 100,  # Maximum violations shown in live table
    'session_timeout': 3600,  # 1 hour in seconds
}

# ============================================
# Admin Credentials
# ============================================
ADMIN_CREDENTIALS = {
    'username': os.getenv('ADMIN_USERNAME', 'admin'),
    'password': os.getenv('ADMIN_PASSWORD', '')
}

# ============================================
# Violation Code Generation
# ============================================
def generate_violation_code():
    """Use the full 20-character column to reduce evidence name collisions."""
    from datetime import datetime
    date_str = datetime.now().strftime('%Y%m%d')
    return f"VL-{date_str}-{secrets.token_hex(4).upper()}"

# ============================================
# Environment Check
# Defense Safe: Validates all dynamic paths
# ============================================
def check_environment():
    """
    Verify required directories and settings
    Defense Ready: All checks use dynamic paths
    """
    issues = []
    
    # Check directories
    required_dirs = [
        DATA_DIR / 'violations' / 'faces',
        DATA_DIR / 'violations' / 'plates',
        DATA_DIR / 'logs',
    ]
    
    for dir_path in required_dirs:
        if not dir_path.exists():
            issues.append(f"Missing directory: {dir_path}")
    
    # Check YOLOv5 model (only for local mode)
    if HELMET_DETECTION_CONFIG['mode'] == 'local':
        model_path = Path(HELMET_DETECTION_CONFIG['local']['model_path'])
        if not model_path.exists():
            issues.append(f"YOLOv5 model not found: {model_path}")

    if not Path(MOTORCYCLE_GATE_CONFIG['model']).is_file():
        issues.append('Missing motorcycle weights. Run python setup_models.py')
    if PLATE_DETECTION_CONFIG['enabled']:
        plate_model_path = Path(PLATE_DETECTION_CONFIG['model_path'])
        if not plate_model_path.exists():
            issues.append(f"Plate YOLO model not found: {plate_model_path}")
    
    # Check Tesseract
    tesseract_path = OCR_CONFIG['tesseract_cmd']
    if tesseract_path != 'tesseract':  # If not relying on PATH
        if not os.path.exists(tesseract_path):
            issues.append(f"Tesseract not found: {tesseract_path}")
    else:
        # Verify tesseract is in PATH
        if not shutil.which('tesseract'):
            issues.append("Tesseract not found in system PATH")
    
    return issues

if __name__ == '__main__':
    print("iCapture System Configuration")
    print("=" * 50)
    print(f"Platform: {platform.system()} {platform.release()}")
    print(f"Base Directory: {BASE_DIR}")
    print(f"Data Directory: {DATA_DIR}")
    print(f"Database: {DATABASE_CONFIG['database']} @ {DATABASE_CONFIG['host']}")
    print(f"\nAI Detection Mode: {HELMET_DETECTION_CONFIG['mode'].upper()} (Defense Safe: Offline First)")
    print(f"YOLOv5 Model: {HELMET_DETECTION_CONFIG['local']['model_path']}")
    gate_status = "ENABLED" if MOTORCYCLE_GATE_CONFIG.get('enabled', True) else "DISABLED"
    print(f"Motorcycle Gate: {gate_status} (confidence: {MOTORCYCLE_GATE_CONFIG['confidence_threshold']})")
    print(f"Tesseract Path: {OCR_CONFIG['tesseract_cmd']}")
    print(f"Processing FPS: {PERFORMANCE_CONFIG['processing_fps']}")
    print(f"\nEnvironment Check:")
    issues = check_environment()
    if issues:
        print("⚠ Issues found:")
        for issue in issues:
            print(f"  - {issue}")
    else:
        print("✓ All checks passed! System is DEFENSE READY")
