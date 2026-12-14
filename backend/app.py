"""iCapture camera acquisition, rider checks, evidence storage and web dashboard."""

from flask import Flask, send_from_directory, jsonify, redirect, session
from flask_cors import CORS
import threading
import time
import queue
import sys
from pathlib import Path
from datetime import datetime

# Add current directory to path
sys.path.append(str(Path(__file__).parent))

from config import (
    ADMIN_CREDENTIALS, FLASK_CONFIG, CORS_CONFIG, MOTORCYCLE_GATE_CONFIG, PERFORMANCE_CONFIG,
    PLATE_DETECTION_CONFIG,
    TEMP_FORCE_RECORDED_VIOLATION_TYPE, TEMP_BYPASS_MOTORCYCLE_GATE,
)
from utils.logger import get_logger
from modules.database import get_database
from modules.db_pool import dispose_pool, check_database_health
from modules.video_capture import VideoCaptureManager
from modules.frame_sync import get_synchronizer, FramePair, LatestFrames
from modules.helmet_detection_unified import get_detector
from modules.face_capture import get_face_capture
from modules.plate_recognition import get_recognizer
from modules.motorcycle_detector import get_motorcycle_detector
from modules.violation_logic import get_violation_manager, Detection as ViolationDetection

# Import route blueprints
from routes.violations import violations_bp
from routes.dashboard import dashboard_bp
from routes.cameras import cameras_bp, set_video_manager, set_ip_camera_manager
from modules.ip_camera_manager import IPCameraManager
from modules.rider_pipeline import RiderPipeline
from utils.auth import admin_required, csrf_protect
from routes.lto import lto_bp
from routes.admin_auth import admin_auth_bp
from routes.storage import storage_bp
from modules.maintenance import start_maintenance_worker, stop_maintenance_worker

logger = get_logger('app')

# Initialize Flask app
app = Flask(__name__, static_folder='../frontend', static_url_path='')
app.config['SECRET_KEY'] = FLASK_CONFIG['secret_key']

# Configure CORS
CORS(app, resources={
    r"/api/*": {
        "origins": CORS_CONFIG['origins'],
        "methods": CORS_CONFIG['methods'],
        "allow_headers": CORS_CONFIG['allow_headers']
    }
})

# Register blueprints
app.register_blueprint(violations_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(cameras_bp)
app.register_blueprint(lto_bp)
app.register_blueprint(admin_auth_bp)
app.register_blueprint(storage_bp)

pipeline = None
last_save_error = False
plate_queue = queue.Queue(maxsize=32)
plate_thread = None

# ============================================
# Static Image Serving for Violation Evidence (Secured)
# ============================================
from config import DATA_DIR
from flask import abort

ALLOWED_IMAGE_DIRS = {'violations', 'evidence', 'archive'}

@app.route('/api/images/<path:subpath>')
@admin_required
def serve_violation_image(subpath):
    """Serve violation images (faces, plates) with strict Path traversal protection"""
    try:
        data_dir_resolved = Path(DATA_DIR).resolve()
        candidate = (DATA_DIR / subpath).resolve()
        # Enforce path containment using Path.relative_to
        relative = candidate.relative_to(data_dir_resolved)
    except (ValueError, OSError):
        abort(403)

    top_dir = relative.parts[0] if relative.parts else None
    if top_dir not in ALLOWED_IMAGE_DIRS:
        abort(403)

    if not candidate.is_file():
        abort(404)

    return send_from_directory(str(candidate.parent), candidate.name)

#============================================
# Queue-Based Architecture
# ============================================

# Processing queues (decouples capture from AI)
frame_queue = LatestFrames(maxsize=32)  # Bounded to prevent memory overflow
ai_processing_queue = queue.Queue(maxsize=50)  # Increased to prevent queue full errors

# Global instances
video_manager = None
ip_camera_manager = None
frame_synchronizer = None
helmet_detector = None
motorcycle_detector = None
face_capture = None
plate_recognizer = None
violation_manager = None

# Thread control
processing_active = False
capture_thread = None
ai_thread = None
logging_thread = None


def initialize_system():
    """Initialize all system components"""
    global video_manager, ip_camera_manager, frame_synchronizer, helmet_detector, motorcycle_detector, face_capture, plate_recognizer, violation_manager, pipeline
    
    logger.info("Initializing iCapture System with queue-based architecture...")
    
    try:
        # Ultralytics/PyTorch defaults to using most CPU cores.  Reserve CPU
        # capacity for the RTSP/FFmpeg reader threads so live previews continue
        # to drain while inference is running.
        try:
            import torch
            if not torch.cuda.is_available():
                torch_threads = max(
                    1, int(PERFORMANCE_CONFIG.get('cpu_torch_threads', 2)))
                torch.set_num_threads(torch_threads)
                try:
                    torch.set_num_interop_threads(1)
                except RuntimeError:
                    # PyTorch only permits changing this before parallel work
                    # starts. A warm/reloader process may already have done so.
                    pass
                logger.info(
                    f"CPU inference limited to {torch_threads} PyTorch threads")
        except Exception as exc:
            logger.warning(f"Unable to apply CPU inference limits: {exc}")

        # Initialize database with connection pooling
        db = get_database()
        health = check_database_health()
        if health['healthy']:
            logger.info(f"✓ Database connected (pool: {health['pool_size']} connections)")
        else:
            logger.error(f"✗ Database unhealthy: {health['message']}")
            return False
        
        # Initialize frame synchronizer
        frame_synchronizer = get_synchronizer()
        logger.info("✓ Frame synchronizer initialized")
        
        # Initialize video capture
        video_manager = VideoCaptureManager()
        set_video_manager(video_manager)
        ip_camera_manager = IPCameraManager(ai_fps=PERFORMANCE_CONFIG['processing_fps'])
        set_ip_camera_manager(ip_camera_manager)
        try:
            ip_camera_manager.start_active()
        except Exception as exc:
            logger.warning(f"Managed RTSP cameras not started: {type(exc).__name__}")
        if video_manager.config:
            video_manager.start_cameras()

        helmet_detector = get_detector()
        motorcycle_detector = get_motorcycle_detector()
        pipeline = RiderPipeline(motorcycle_detector)
        if detection_error():
            logger.error(detection_error())

        face_capture = get_face_capture()
        logger.info("✓ Face capture initialized")
        
        plate_recognizer = get_recognizer()
        logger.info("✓ Plate recognizer initialized")
        
        # Initialize violation logic
        violation_manager = get_violation_manager(db)
        logger.info("✓ Violation manager initialized")
        
        logger.info("=" * 60)
        logger.info("QUEUE-BASED ARCHITECTURE ACTIVE")
        logger.info("  Frame Capture → Queue → AI Processing → Queue → Logging")
        logger.info("=" * 60)
        
        return True
    except Exception as e:
        logger.error(f"System initialization failed: {e}")
        return False


# ============================================
# Thread 1: Frame Capture (High Priority)
# ============================================

def frame_capture_loop():
    """
    Capture frames and add to synchronizer at max FPS
    
    NON-BLOCKING: No AI inference here, just frame retrieval
    """
    global processing_active
    
    logger.info("Frame capture thread started (HIGH PRIORITY)")
    frame_count = 0
    start_time = time.time()
    capture_interval = 1 / 30
    next_capture_at = time.monotonic()
    
    while processing_active:
        try:
            # Get frames from both cameras (FAST - just memory copy)
            wide_frame, wide_brightness, _ = video_manager.get_frame_with_quality_check('wide_angle')
            plate_frame, plate_brightness, _ = video_manager.get_frame_with_quality_check('plate')
            
            # Add to synchronizer buffers (FAST - just buffer append)
            if wide_frame is not None:
                frame_synchronizer.add_frame(wide_frame, 'wide_angle', wide_brightness)
            
            if plate_frame is not None:
                frame_synchronizer.add_frame(plate_frame, 'plate', plate_brightness)
            
            # Try to get synchronized pair (non-blocking)
            pair = frame_synchronizer.get_synchronized_pair(timeout=0.01)
            
            if pair:
                # Add to processing queue (FAST - just queue put)
                try:
                    frame_queue.put_nowait(pair)
                except queue.Full:
                    # Queue full - drop oldest frame (graceful degradation)
                    try:
                        frame_queue.get_nowait()  # Remove oldest
                        frame_queue.put_nowait(pair)  # Add newest
                    except queue.Empty:
                        pass

            # Managed RTSP workers use the existing bounded Capture -> AI queue.
            if ip_camera_manager:
                for ip_frame, plate_frame, plate_frames, camera_info, synchronized in ip_camera_manager.paired_ai_frames():
                    # Each main feed is paired only with the configured plate
                    # camera for the same road direction.
                    ip_pair = FramePair(wide_frame=ip_frame, plate_frame=plate_frame,
                                        timestamp=camera_info['timestamp'], plate_frames=plate_frames,
                                        camera_info=camera_info,
                                        is_synchronized=synchronized)
                    try:
                        frame_queue.put_nowait(ip_pair)
                    except queue.Full:
                        logger.warning("Camera frame queue full")
            
            frame_count += 1
            
            # Log FPS periodically
            if frame_count % 300 == 0:
                elapsed = time.time() - start_time
                fps = frame_count / elapsed
                logger.info(f"Capture FPS: {fps:.1f} (target: 25-30)")
                frame_count = 0
                start_time = time.time()
            
            # Keep a fixed 30 Hz schedule. A full 33 ms sleep after the work
            # makes processing time accumulate and reports an artificially
            # low 12-22 FPS even when the RTSP readers themselves are healthy.
            next_capture_at += capture_interval
            remaining = next_capture_at - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            else:
                # Do not try to replay missed iterations in a tight loop.
                next_capture_at = time.monotonic()
            
        except Exception as e:
            logger.error(f"Frame capture error: {e}")
            time.sleep(0.1)
    
    logger.info("Frame capture thread stopped")


# ============================================
# Thread 2: AI Processing (CPU Intensive)
# ============================================

def detection_error():
    """A working web server or preview does not imply a working detector."""
    if TEMP_BYPASS_MOTORCYCLE_GATE or not MOTORCYCLE_GATE_CONFIG['enabled']:
        return 'Enable motorcycle verification to process riders'
    if TEMP_FORCE_RECORDED_VIOLATION_TYPE != 'original':
        return 'Disable recording label overrides to process riders'
    local = getattr(helmet_detector, 'local_detector', helmet_detector)
    if getattr(local, 'model', None) is None:
        return 'Helmet model unavailable. Check the weights and class labels.'
    if getattr(motorcycle_detector, 'model', None) is None:
        return 'Motorcycle model unavailable. Check the COCO weights.'
    return None


def analyze_pair(pair):
    info = pair.camera_info
    if not info:
        info.update(camera_id='CAM-WA-001', location='National Road, Odiongan',
                    captured_at=time.monotonic() - pair.age, sequence=pair.timestamp)
    if detection_error() or time.monotonic() - info['captured_at'] > PERFORMANCE_CONFIG['max_frame_age_seconds']:
        return
    result = helmet_detector.process_frame(pair.wide_frame)
    local = getattr(helmet_detector, 'local_detector', helmet_detector)
    if getattr(local, 'error', None):
        return
    decision = pipeline.process(pair, result['detections'])
    if ip_camera_manager:
        ip_camera_manager.update_detections(
            info['camera_id'], decision.overlays, pair.wide_frame.shape[:2],
            captured_at=info['captured_at'], reason=decision.reason)
    for evidence, head in decision.alerts:
        try:
            ai_processing_queue.put_nowait((evidence, head))
        except queue.Full:
            pipeline.retry(head['tracking_id'])
            logger.warning('Review queue full. Dropped alert.')


def ai_processing_loop():
    import torch
    interval = (0 if torch.cuda.is_available() else
                1.0 / PERFORMANCE_CONFIG['cpu_processing_fps'])
    while processing_active:
        try:
            pair = frame_queue.get(timeout=.5)
        except queue.Empty:
            continue
        start = time.monotonic()
        try:
            analyze_pair(pair)
        except Exception:
            logger.exception('Frame analysis failed')
        time.sleep(max(0, interval - (time.monotonic() - start)))


def save_pending(pair, head):
    """Commit a reviewable event before starting optional downstream plate work."""
    global last_save_error
    info = pair.camera_info
    detection = ViolationDetection(
        violation_type=head['class_name'], confidence=head['confidence'],
        bbox=head['bbox'], timestamp=pair.timestamp, tracking_id=head['tracking_id'])
    decision = violation_manager.process_detection(detection, info)
    if not decision['should_log']:
        return
    code = decision['violation_code']
    bike = head['motorcycle_match']['matched_motorcycle']['bbox']
    # Preserve context so a reviewer can check whether this head belongs to this bike.
    a, b, c, d = head['bbox']
    context = (min(a, bike[0]), min(b, bike[1]), max(c, bike[2]), max(d, bike[3]))
    evidence = face_capture.capture_and_save(pair.wide_frame, context, code, enhance=False)
    if not evidence.get('success'):
        raise RuntimeError('Could not save rider evidence')
    row = {
        'violation_code': code, 'violation_type': detection.violation_type,
        'violation_datetime': datetime.fromtimestamp(pair.timestamp),
        'rider_image_path': evidence['filepath'], 'plate_number': None,
        'plate_image_path': None, 'ocr_confidence': 0.0,
        'camera_location': info['location'], 'camera_id': info['camera_id'],
        'detection_confidence': detection.confidence,
        'evidence_size': evidence['file_size'], 'tracking_id': detection.tracking_id,
        'notes': f"Review rider. Head box in source frame ({a}, {b}) to ({c}, {d}).",
    }
    violation_id = violation_manager.log_violation(row)
    last_save_error = not bool(violation_id)
    if not violation_id:
        raise RuntimeError('Could not save pending row. Check the database migrations.')
    if (info.get('pair_id') and info.get('plate_camera_id') and
            (plate_recognizer.plate_model is not None or PLATE_DETECTION_CONFIG['opencv_fallback'])):
        try:
            plate_queue.put_nowait((violation_id, code, info['pair_id'], info['captured_at']))
        except queue.Full:
            logger.warning('Plate queue full. Alert %s is available for manual review.', code)
    return violation_id


def logging_loop():
    global last_save_error
    while processing_active or not ai_processing_queue.empty():
        try:
            pair, head = ai_processing_queue.get(timeout=.5)
        except queue.Empty:
            continue
        try:
            save_pending(pair, head)
        except Exception:
            last_save_error = True
            pipeline.retry(head['tracking_id'])
            logger.exception('Unable to save pending alert')
        finally:
            ai_processing_queue.task_done()


def collect_plate_frames(pair_id, capture_started_at):
    candidates = []
    wait_timeout = max(0.0, float(
        PLATE_DETECTION_CONFIG.get(
            'event_wait_timeout_seconds', 10.0)))
    post_capture = max(0.0, float(
        PLATE_DETECTION_CONFIG.get(
            'post_detection_capture_seconds', 1.5)))
    pre_capture = max(0.0, float(
        PLATE_DETECTION_CONFIG.get(
            'pre_detection_capture_seconds', 1.0)))
    wait_deadline = capture_started_at + wait_timeout
    inspected_count = 0
    plate_detected_at = None

    # The plate RTSP worker continues sampling independently.
    # Poll only new post-violation samples and stop waiting as
    # soon as the trained plate detector sees an arrival.
    while processing_active and time.monotonic() < wait_deadline:
        now_mono = time.monotonic()
        event_frames = ip_camera_manager.triggered_plate_frames(
            pair_id, capture_started_at, now_mono)
        if len(event_frames) > inspected_count:
            new_frames = event_frames[:len(event_frames) - inspected_count]
            inspected_count = len(event_frames)
            if any(plate_recognizer.has_plate_candidate(frame)
                   for frame in new_frames):
                plate_detected_at = now_mono
                break
        time.sleep(0.2)

    if plate_detected_at is not None:
        capture_ended_at = plate_detected_at + post_capture
        while processing_active:
            remaining = capture_ended_at - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.2, remaining))
        capture_window_start = max(
            capture_started_at, plate_detected_at - pre_capture)
        candidates = ip_camera_manager.triggered_plate_frames(
            pair_id, capture_window_start, capture_ended_at)
        logger.info(
            'Plate arrival triggered OCR burst with %d frame(s)',
            len(candidates))
    else:
        # Do not save an arbitrary full plate-camera frame when
        # no plate ever entered the triggered event window.
        logger.warning(
            'No plate arrival detected within %.1fs for pair %s',
            wait_timeout, pair_id)
    return candidates


def plate_loop():
    while processing_active:
        try:
            violation_id, code, pair_id, started = plate_queue.get(timeout=.5)
        except queue.Empty:
            continue
        try:
            frames = collect_plate_frames(pair_id, started)
            if not frames:
                continue
            result = plate_recognizer.recognize_best_frame(
                frames, violation_code=code, save_image_file=False)
            if result.get('regions_found', 0) != 1:
                continue
            crop = result.get('plate_crop')
            if crop is None:
                continue
            path = plate_recognizer.save_plate_image(crop, code)
            if path:
                relative = path.replace(chr(92), '/').removeprefix('/api/images/')
                size = (DATA_DIR / relative).stat().st_size
                number = result.get('plate_number') if result.get('is_valid') else None
                get_database().attach_plate(violation_id, number, result.get('confidence', 0), path, size)
        except Exception:
            logger.exception('Optional plate capture failed for %s', code)
        finally:
            plate_queue.task_done()


# Processing lifecycle
def start_processing():
    """Start all processing threads"""
    global processing_active, capture_thread, ai_thread, logging_thread, plate_thread
    
    if processing_active:
        return False
    
    if ip_camera_manager and not ip_camera_manager.workers:
        ip_camera_manager.start_active()
    processing_active = True
    
    # Start capture thread (highest priority)
    capture_thread = threading.Thread(target=frame_capture_loop, daemon=True, name="FrameCapture")
    capture_thread.start()
    
    # Start AI processing thread
    ai_thread = threading.Thread(target=ai_processing_loop, daemon=True, name="AIProcessing")
    ai_thread.start()
    
    # Start logging thread (lowest priority)
    logging_thread = threading.Thread(target=logging_loop, daemon=True, name="DatabaseLogging")
    logging_thread.start()
    plate_thread = threading.Thread(target=plate_loop, daemon=True, name="PlateCapture")
    plate_thread.start()
    
    # Start background storage maintenance worker
    start_maintenance_worker()
    
    logger.info("All processing threads and maintenance worker started")
    return True


def stop_processing():
    """Stop all processing threads"""
    global processing_active
    
    if not processing_active:
        return False
    
    processing_active = False

    if ip_camera_manager:
        ip_camera_manager.stop_all()
    
    # Stop background storage maintenance worker
    stop_maintenance_worker()
    
    # Wait for threads to finish (with timeout)
    if capture_thread:
        capture_thread.join(timeout=2)
    if ai_thread:
        ai_thread.join(timeout=2)
    if logging_thread:
        logging_thread.join(timeout=2)
    
    if plate_thread:
        plate_thread.join(timeout=2)
    while not plate_queue.empty():
        try:
            plate_queue.get_nowait()
            plate_queue.task_done()
        except queue.Empty:
            break

    # Clear queues
    while not frame_queue.empty():
        try:
            frame_queue.get_nowait()
        except queue.Empty:
            break
    
    while not ai_processing_queue.empty():
        try:
            ai_processing_queue.get_nowait()
        except queue.Empty:
            break
    
    logger.info("All processing threads stopped")
    return True


# ============================================
# Flask Routes
# ============================================

@app.route('/')
def index():
    """Serve main dashboard - requires admin login"""
    if not session.get('admin_logged_in'):
        return redirect('/admin_login.html')
    return send_from_directory(app.static_folder, 'index.html')

@app.route('/<path:path>')
def serve_static(path):
    """Serve static files"""
    return send_from_directory(app.static_folder, path)

@app.route('/api/health', methods=['GET'])
def health_check():
    """System health status"""
    db_health = check_database_health()
    sync_stats = frame_synchronizer.get_stats() if frame_synchronizer else {}
    
    feeds = ip_camera_manager.inference_status() if ip_camera_manager else {}
    local = getattr(helmet_detector, 'local_detector', helmet_detector)
    message = (detection_error() or getattr(local, 'error', None)
               or getattr(motorcycle_detector, 'error', None))
    if not db_health['healthy'] or last_save_error:
        message = 'Storage unavailable. Check database and evidence settings.'
    elif not message and not processing_active:
        message = 'Detection paused'
    elif not message and not any(f['fresh'] for f in feeds.values()):
        message = 'Waiting for fresh frames from a main camera'
    elif not message and any(f['fresh'] and f['too_slow'] for f in feeds.values()):
        message = 'Inference too slow for consistent rider confirmation'
    return jsonify({
        'status': 'degraded' if message else 'ok',
        'detection': {'ready': not message, 'message': message or 'Detection active',
                      'feeds': feeds if session.get('admin_logged_in') else {}},
        'processing_active': processing_active,
        'database': {'healthy': db_health['healthy']},
        'frame_sync': sync_stats,
        'queues': {'frame_queue_size': frame_queue.qsize(),
                   'ai_queue_size': ai_processing_queue.qsize()},
        'violation_stats': violation_manager.get_stats() if violation_manager else {}
    }), 200

@app.route('/api/control/start', methods=['POST'])
@admin_required
@csrf_protect
def api_start_processing():
    """Start violation processing"""
    if start_processing():
        return jsonify({'success': True, 'message': 'Processing started'}), 200
    return jsonify({'success': False, 'message': 'Processing already active'}), 400

@app.route('/api/control/stop', methods=['POST'])
@admin_required
@csrf_protect
def api_stop_processing():
    """Stop violation processing"""
    if stop_processing():
        return jsonify({'success': True, 'message': 'Processing stopped'}), 200
    return jsonify({'success': False, 'message': 'Processing not active'}), 400

def cleanup():
    """Cleanup on shutdown"""
    global processing_active, video_manager
    
    logger.info("Shutting down iCapture System...")
    
    stop_processing()
    
    if video_manager:
        video_manager.stop_all()
    
    # Dispose database connection pool
    dispose_pool()
    
    logger.info("Shutdown complete")

if __name__ == '__main__':
    if not ADMIN_CREDENTIALS['password']:
        sys.exit('Set ADMIN_PASSWORD in the project .env before starting the dashboard.')
    try:
        # Initialize system
        if not initialize_system():
            logger.error("System initialization failed, exiting")
            sys.exit(1)
        
        # Start processing threads
        if not start_processing():
            logger.error("Failed to start processing threads, exiting")
            sys.exit(1)
        
        # Run Flask app
        logger.info(f"Starting Flask server on {FLASK_CONFIG['host']}:{FLASK_CONFIG['port']}")
        app.run(
            host=FLASK_CONFIG['host'],
            port=FLASK_CONFIG['port'],
            debug=False,
            threaded=FLASK_CONFIG['threaded']
        )
    except KeyboardInterrupt:
        logger.info("Received shutdown signal")
    finally:
        cleanup()
