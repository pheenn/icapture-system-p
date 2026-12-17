"""iCapture camera acquisition, rider checks, evidence storage and web dashboard."""

from flask import Flask, send_from_directory, jsonify, redirect, session
from flask_cors import CORS
import cv2
import json
import math
import os
import threading
import time
from time import perf_counter
import queue
import sys
from pathlib import Path
from datetime import datetime

# Add current directory to path
sys.path.append(str(Path(__file__).parent))

from config import (
    ADMIN_CREDENTIALS, FLASK_CONFIG, CORS_CONFIG, PERFORMANCE_CONFIG, PLATE_DETECTION_CONFIG,
)
from utils.logger import get_logger
from modules.database import get_database
from modules.db_pool import dispose_pool, check_database_health
from modules.video_capture import VideoCaptureManager
from modules.frame_sync import get_synchronizer, FramePair, LatestFrames
from modules.helmet_detection_unified import get_detector
from modules.review_journal import ReviewJournal
from modules.evidence_manager import save_evidence_image
from modules.rider_photos import encoded_views
from modules.plate_recognition import get_recognizer, motorcycle_views
from modules.motorcycle_detector import get_motorcycle_detector
from modules.violation_logic import get_violation_manager
from modules.frame_analysis import analyze_frame, local_photo_verifier, model_problem, pending_candidate

# Import route blueprints
from routes.violations import violations_bp
from routes.dashboard import dashboard_bp
from routes.cameras import cameras_bp, set_video_manager, set_ip_camera_manager
from modules.ip_camera_manager import IPCameraManager
from modules.rider_pipeline import RiderPipeline
from utils.auth import admin_required, csrf_protect
from utils.run_metadata import RunMetadata
from utils.performance import increment, observe, stage_metrics, system_metrics
from routes.lto import lto_bp
from routes.admin_auth import admin_auth_bp
from routes.storage import storage_bp
from routes.footage_tests import footage_bp
from modules.footage import FootageService
from modules.db_pool import engine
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
app.register_blueprint(footage_bp)
app.config['FOOTAGE_MAX_BYTES'] = max(1, int(os.getenv('FOOTAGE_MAX_MIB', '500'))) * 1024 ** 2

pipeline = None
review_journal = None
live_run = None
last_save_error = False
plate_queue = queue.Queue(maxsize=32)
plate_thread = None

# ============================================
# Static Image Serving for Violation Evidence (Secured)
# ============================================
from config import DATA_DIR
from flask import abort

app.extensions['footage_tests'] = FootageService(engine, DATA_DIR / 'footage-tests')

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
    if top_dir not in ALLOWED_IMAGE_DIRS or candidate.suffix.lower() not in {'.jpg', '.jpeg', '.png', '.webp'}:
        abort(403)

    if not candidate.is_file():
        abort(404)

    return send_from_directory(str(candidate.parent), candidate.name)

#============================================
# Queue-Based Architecture
# ============================================

# Processing queues (decouples capture from AI). Keep only the newest sample
# per camera so inference cannot fall seconds behind the live preview.
frame_queue = LatestFrames(maxsize=32,
                           history_size=PERFORMANCE_CONFIG['ai_queue_depth'])
ai_processing_queue = queue.Queue(maxsize=50)  # Increased to prevent queue full errors

# Global instances
video_manager = None
ip_camera_manager = None
frame_synchronizer = None
helmet_detector = None
motorcycle_detector = None
plate_recognizer = None
violation_manager = None

# Thread control
processing_active = False
capture_thread = None
ai_thread = None
ai_stop_event = threading.Event()
ai_worker_lock = threading.Lock()
logging_thread = None
models_warming_up = False


def initialize_system():
    """Initialize all system components"""
    global video_manager, ip_camera_manager, frame_synchronizer, helmet_detector, motorcycle_detector, plate_recognizer, violation_manager, pipeline
    
    global models_warming_up
    logger.info("Initializing iCapture System with queue-based architecture...")
    
    try:
        cv2.setNumThreads(PERFORMANCE_CONFIG['opencv_threads'])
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
        ip_camera_manager.paused = True
        if video_manager.config:
            video_manager.start_cameras()

        models_warming_up = True
        try:
            helmet_detector = get_detector()
            motorcycle_detector = get_motorcycle_detector()
        finally:
            models_warming_up = False
        pipeline = RiderPipeline(motorcycle_detector, publish=ip_camera_manager.publish_observations,
                                 verify_heads=local_photo_verifier(helmet_detector))
        if detection_error():
            logger.error(detection_error())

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
    logged_at = time.monotonic()
    capture_interval = 1 / 30
    next_capture_at = time.monotonic()
    legacy_sequences = {}
    
    while processing_active:
        try:
            # Legacy USB/video capture is disabled unless CAMERA_CONFIG has
            # entries. Avoid spending the loop on empty buffers when the
            # managed RTSP workers already own the live feeds.
            if video_manager.config:
                for role in ('wide_angle', 'plate'):
                    sample = video_manager.next_sample(role, legacy_sequences.get(role))
                    if sample is not None:
                        frame, brightness, metadata = sample
                        legacy_sequences[role] = metadata['sequence']
                        frame_synchronizer.add_frame(frame, role, brightness, **metadata)
                pair = frame_synchronizer.get_synchronized_pair(timeout=0.01)
                if pair:
                    pair.camera_info.update(camera_id='CAM-WA-001', location='National Road, Odiongan')
                    # Add to processing queue (FAST - just queue put)
                    try:
                        frame_queue.put_nowait(pair)
                    except queue.Full:
                        logger.warning("No queue slot for local camera")

            # Managed RTSP workers use the existing bounded Capture -> AI queue.
            if ip_camera_manager:
                for ip_frame, plate_frame, plate_frames, camera_info, synchronized in ip_camera_manager.paired_ai_frames():
                    # Each main feed is paired only with the configured plate
                    # camera for the same road direction.
                    ip_pair = FramePair(wide_frame=ip_frame, plate_frame=plate_frame,
                                        timestamp=camera_info['timestamp'], plate_frames=plate_frames,
                                        camera_info=camera_info,
                                        photo_buffer=ip_camera_manager.photo_buffer_for(camera_info),
                                        is_synchronized=synchronized)
                    try:
                        frame_queue.put_nowait(ip_pair)
                    except queue.Full:
                        logger.warning("Camera frame queue full")
            
            # Report measured camera and preview rates, not how often this
            # scheduling loop woke up with no frame.
            now = time.monotonic()
            if ip_camera_manager and now - logged_at >= 30:
                metrics = ip_camera_manager.metrics()
                queue_metrics = frame_queue.metrics()
                logger.info(
                    "Cameras: %s online | capture %.1f FPS | preview %.1f FPS | "
                    "AI queue %s (%s dropped)",
                    metrics['online'], metrics['capture_fps'],
                    metrics['preview_fps'], queue_metrics['queued'], queue_metrics['dropped'])
                logged_at = now
            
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
    return model_problem(helmet_detector, motorcycle_detector)


def analyze_pair(pair, stopped=None, *, buffered=False):
    info = pair.camera_info
    if not info:
        info.update(camera_id='CAM-WA-001', location='National Road, Odiongan',
                    captured_at=time.monotonic() - pair.age, sequence=pair.timestamp)
    if stopped is not None and stopped.is_set():
        return False
    camera = info.get('camera_id', 'legacy')
    started = time.monotonic()
    captured = info.get('captured_at')
    if not isinstance(captured, (int, float)) or not math.isfinite(captured) or captured > started:
        frame_queue.discard(pair, 'invalid_timestamp')
        return False
    # Admission and dequeue are separate. A queued frame can become stale while
    # another camera is being analyzed. Never time out an already valid result.
    frame_age_ms = (started - captured) * 1000
    if frame_age_ms > PERFORMANCE_CONFIG['max_frame_age_seconds'] * 1000:
        frame_queue.discard(pair, 'stale')
        return False
    if ip_camera_manager and not ip_camera_manager.begin_analysis(info):
        frame_queue.discard(pair, 'generation')
        return False
    if detection_error():
        if ip_camera_manager:
            ip_camera_manager.analysis_failed(info)
        return
    observe('frame_age', frame_age_ms, camera)
    if 'queued_at' in info:
        observe('queue_wait', (started - info['queued_at']) * 1000, camera)
    started = perf_counter()
    try:
        decision = analyze_frame(pair, helmet_detector, pipeline)
    except Exception as error:
        if ip_camera_manager and not (stopped is not None and stopped.is_set()):
            ip_camera_manager.analysis_failed(info)
        increment('analysis_failures', camera)
        logger.warning("Frame analysis failed: %s", type(error).__name__)
        return
    inference_ms = (perf_counter() - started) * 1000
    if decision.reason == 'Duplicate frame' or (stopped is not None and stopped.is_set()):
        return
    if live_run is not None:
        live_run.sample(pair.timestamp)
    observe('processing', inference_ms, camera)

    accepted = []
    if ip_camera_manager:
        ip_camera_manager.finish_analysis(
            info, decision.reason, lambda: accepted.extend(decision.alerts),
            inference_ms=inference_ms, frame_age_ms=frame_age_ms)
    else:
        accepted = decision.alerts
    deliver_reviews(accepted, stopped)
    return True


def deliver_reviews(alerts, stopped):
    """Drain already accepted work even if capture stops during a full queue."""
    global last_save_error
    prepared = [(pair, _with_plate_window(pair, head)) for pair, head in alerts]
    for pair, head in prepared:
        if review_journal is not None:
            pending = {}
            while True:
                try:
                    row = prepare_review(pair, head, pending)
                    if row is not None:
                        review_journal.submit(row)
                    break
                except Exception:
                    last_save_error = True
                    increment('journal_failures', pair.camera_info.get('camera_id'))
                    logger.exception('Cannot persist review. Retaining it and pausing admission.')
                    if stopped is not None and stopped.wait(1):
                        raise
                    if stopped is None:
                        raise
            if row is None:
                continue
            head = dict(head, _pending=pending)
        while True:
            try:
                ai_processing_queue.put((pair, head), timeout=.2)
                info = pair.camera_info
                if 'captured_at' in info:
                    observe('evidence_age_at_enqueue', (time.monotonic() - info['captured_at']) * 1000,
                            info.get('camera_id'))
                break
            except queue.Full:
                # A dead logger cannot drain a full queue. Surface the failure
                # instead of hanging the AI worker or claiming a clean shutdown.
                if not logging_thread or not logging_thread.is_alive():
                    if review_journal is not None:
                        review_journal.defer(row['violation_code'])
                    last_save_error = True
                    increment('save_failures', pair.camera_info.get('camera_id'))
                    logger.error('Pending review could not be queued: logging worker unavailable')
                    break


def finish_idle_reviews(stopped):
    if pipeline is None or (stopped is not None and stopped.is_set()):
        return
    for camera in pipeline.passes.keys() - frame_queue.pending_cameras():
        alerts = pipeline.finish_reviews(camera, time.monotonic())
        deliver_reviews([a for a in alerts if not ip_camera_manager or
                         ip_camera_manager.is_current(a[0].camera_info)], stopped)


def flush_current_reviews(stopped, interrupted=None):
    """Only the retiring AI worker can safely inspect its remaining rider passes."""
    if not isinstance(getattr(pipeline, 'passes', None), dict):
        return
    for camera in list(pipeline.passes):
        alerts = pipeline.finish_reviews(camera)
        accepted = []
        for evidence, head in alerts:
            if (stopped is not ai_stop_event or evidence is interrupted
                    or (ip_camera_manager and not ip_camera_manager.is_current(evidence.camera_info))):
                increment('retired_reviews', camera)
                continue
            accepted.append((evidence, head))
        deliver_reviews(accepted, stopped)
    if isinstance(pipeline, RiderPipeline):
        pipeline.reset_run()


def ai_processing_loop(stopped=None):
    import torch
    stopped = ai_stop_event if stopped is None else stopped
    interval = (0 if torch.cuda.is_available() else
                1.0 / PERFORMANCE_CONFIG['cpu_processing_fps'])
    # Shutdown has a bounded join. A restarted worker waits here for the old
    # model call to finish; capture continues replacing queued frames meanwhile.
    with ai_worker_lock:
        interrupted = None
        while processing_active and not stopped.is_set():
            try:
                pair = frame_queue.get(timeout=.5)
            except queue.Empty:
                finish_idle_reviews(stopped)
                continue
            start = time.monotonic()
            try:
                attempted = analyze_pair(pair, stopped, buffered=True)
                if stopped.is_set() and attempted is not True:
                    interrupted = pair
                finish_idle_reviews(stopped)
            except Exception:
                logger.exception('Frame analysis failed')
                attempted = None
            if attempted is not False:
                stopped.wait(max(0, interval - (time.monotonic() - start)))
        if stopped.is_set():
            flush_current_reviews(stopped, interrupted)


_lifecycle_lock = threading.Lock()
_plate_window_lock = threading.Lock()
_plate_windows = []


def _with_plate_window(pair, head):
    """Reserve downstream capture time before any review in this batch reaches OCR."""
    info = pair.camera_info
    source = {key: info.get(key) for key in (
        'camera_id', 'generation', 'plate_camera_id', 'plate_generation')}
    use_main = bool(info.get('main_plate_source'))
    if (not info.get('pair_id') or '_plate_window' in head or source['generation'] is None
            or not source['camera_id'] or (not use_main and None in source.values())):
        return head
    started = head.get('_plate_started_at', info['captured_at'])
    duration = (max(0, PLATE_DETECTION_CONFIG['event_wait_timeout_seconds']) +
                max(0, PLATE_DETECTION_CONFIG['post_detection_capture_seconds']))
    bike = head['motorcycle_match']['matched_motorcycle'].get('_track_id')
    window = dict(pair_id=info['pair_id'], source=source, bike=bike,
                  started=started, end=started + duration, use_main=use_main,
                  ambiguous=head.get('plate_ambiguous', False) or bike is None)
    if use_main:
        return dict(head, _plate_window=window)
    with _plate_window_lock:
        now = time.monotonic()
        _plate_windows[:] = [old for old in _plate_windows if old['expires'] >= now]
        # Retain only metadata, including for reviews that arrived late. A
        # driver and passenger on the same bike may legitimately share a plate.
        window['expires'] = now + duration
        for old in _plate_windows:
            if (old['pair_id'] == window['pair_id'] and old['source'] == source
                    and old['bike'] != bike and old['started'] <= window['end']
                    and window['started'] <= old['end']):
                old['ambiguous'] = window['ambiguous'] = True
        _plate_windows.append(window)
    return dict(head, _plate_window=window)


def _plate_source_valid(window, *, use_main=None):
    with _plate_window_lock:
        if window.get('reservation', window)['ambiguous']:
            return False
    if not processing_active or ip_camera_manager is None:
        return False
    if use_main is None:
        use_main = window['use_main']
    check = (ip_camera_manager.main_plate_source_is_current if use_main else
             ip_camera_manager.paired_source_is_current)
    return check(window['pair_id'], **window['source']) is True


def _select_main_view(job):
    """Once an outage is verified, a reconnect cannot replace this event's crop."""
    if not _plate_source_valid(job, use_main=True):
        return False
    job['use_main'] = True
    # Keep the shared reservation and original main generation unchanged.
    job['source'] = dict(job['source'], plate_camera_id=None, plate_generation=None)
    return True


def prepare_review(pair, head, pending):
    if 'row' in pending:
        return pending['row']
    info = pair.camera_info
    if 'candidate' not in pending:
        pending['candidate'] = pending_candidate(violation_manager, pair, head)
    detection, code = pending['candidate']
    if not code:
        return
    a, b, c, d = head['bbox']
    views = list(encoded_views(pair, head))
    pending['row'] = row = {
        'violation_code': code, 'violation_type': detection.violation_type,
        'violation_datetime': datetime.fromtimestamp(pair.timestamp),
        'plate_number': None,
        'plate_image_path': None, 'ocr_confidence': 0.0,
        'camera_location': info['location'], 'camera_id': info['camera_id'],
        'detection_confidence': float(detection.confidence),
        'evidence_size': sum(len(view.jpeg) for view in views),
        'rider_views': views, 'tracking_id': detection.tracking_id,
        'notes': f"{head.get('review_reason', 'Repeated detections')} for review. "
                 f"Head box in source frame ({a}, {b}) to ({c}, {d}).",
        'review_reason': head.get('review_reason', 'Repeated detections'),
        'head_blur_warning': views[0].blur_warning,
    }
    return row


def commit_review(row, *, recovering=False):
    global last_save_error
    if review_journal is not None:
        review_journal.check_storage()
    if 'rider_image_path' not in row:
        started = perf_counter()
        photo = row['rider_views'][0]
        evidence = save_evidence_image(photo.jpeg, row['violation_code'],
                                       timestamp=datetime.fromtimestamp(photo.timestamp))
        row['rider_image_path'] = evidence['relative_path']
        observe('evidence', (perf_counter() - started) * 1000, row['camera_id'])
    started = perf_counter()
    # Old track IDs can be reused after restart. Keep them out of the new deduplication window.
    violation_id = (get_database().insert_violation(row) if recovering
                    else violation_manager.log_violation(row))
    observe('database', (perf_counter() - started) * 1000, row['camera_id'])
    last_save_error = not bool(violation_id)
    if not violation_id:
        raise RuntimeError('Could not save pending row. Check the database migrations.')
    if review_journal is not None:
        review_journal.complete(row['violation_code'])
    increment('pending_saved', row['camera_id'])
    return violation_id


def recover_reviews():
    """Recover before capture and periodically after failed commits. Old OCR windows stay retired."""
    global last_save_error
    if review_journal is None:
        return
    for code in review_journal.waiting():
        try:
            row = review_journal.read(code)
            if get_database().review_committed(row):
                review_journal.complete(code)
            else:
                commit_review(row, recovering=True)
            increment('reviews_recovered')
        except Exception:
            last_save_error = True
            logger.exception('Pending review remains on disk for recovery')
    last_save_error = bool(review_journal.waiting())


def save_pending(pair, head, pending=None):
    """Commit a reviewable event before starting optional downstream plate work."""
    info = pair.camera_info
    if pending is None:
        pending = {}
    if 'saved_id' in pending:
        return pending['saved_id']
    row = prepare_review(pair, head, pending)
    if row is None:
        return
    code = row['violation_code']
    violation_id = commit_review(row)
    pending['saved_id'] = violation_id
    if 'captured_at' in info:
        observe('evidence_age_at_commit', (time.monotonic() - info['captured_at']) * 1000,
                info['camera_id'])
    if info.get('pair_id') and (info.get('plate_camera_id') or info.get('main_plate_source')) and plate_recognizer:
        try:
            window = _with_plate_window(pair, head).get('_plate_window')
            job = dict(window, reservation=window) if window else None
            if not job or not (_plate_source_valid(job) or _select_main_view(job)):
                increment('plate_skipped', info['camera_id'])
            elif plate_recognizer.plate_model is not None:
                job['main_views'] = motorcycle_views(pair, head)
                plate_queue.put_nowait((violation_id, code, job))
        except queue.Full:
            increment('plate_queue_full', info['camera_id'])
            logger.warning('Plate queue full. Alert %s is available for manual review.', code)
        except Exception:
            # Optional enrichment must never retry an already committed alert.
            increment('plate_failures', info['camera_id'])
            logger.exception('Could not schedule optional plate capture for %s', code)
    return violation_id


def logging_loop():
    global last_save_error
    next_retry = time.monotonic() + 30
    # The AI worker can still be draining accepted reviews after capture stops.
    while processing_active or (ai_thread and ai_thread.is_alive()) or not ai_processing_queue.empty():
        if processing_active and time.monotonic() >= next_retry:
            recover_reviews()
            next_retry = time.monotonic() + 30
        try:
            pair, head = ai_processing_queue.get(timeout=.2)
        except queue.Empty:
            continue
        try:
            pending = head.get('_pending', {})
            for attempt in range(3):
                try:
                    save_pending(pair, head, pending)
                    break
                except Exception:
                    last_save_error = True
                    logger.exception('Unable to save pending alert (attempt %d of 3)', attempt + 1)
                    if attempt < 2:
                        increment('save_retries', pair.camera_info['camera_id'])
                        time.sleep(.5 * (attempt + 1))
                    else:
                        if review_journal is not None and 'row' in pending:
                            review_journal.defer(pending['row']['violation_code'])
                        increment('save_failures', pair.camera_info['camera_id'])
                        logger.error('Review was not committed after three attempts for camera %s, sequence %s',
                                     pair.camera_info['camera_id'], pair.camera_info.get('sequence'))
        finally:
            ai_processing_queue.task_done()


def collect_plate_frames(pair_id, capture_started_at, *, window=None):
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
    last_inspected = None
    plate_detected_at = None
    source = window['source'] if window else {}

    # The plate RTSP worker continues sampling independently.
    # Poll only new post-violation samples and stop waiting as
    # soon as the trained plate detector sees an arrival.
    while processing_active:
        if window and not _plate_source_valid(window):
            return []
        now_mono = time.monotonic()
        samples = ip_camera_manager.triggered_plate_frames(
            pair_id, capture_started_at if last_inspected is None else last_inspected,
            min(now_mono, wait_deadline), with_times=True, **source)
        for captured, frame in samples:
            if captured == last_inspected:
                continue
            last_inspected = captured
            if plate_recognizer.has_plate_candidate(frame):
                plate_detected_at = captured
                break
        if plate_detected_at is not None or now_mono >= wait_deadline:
            break
        time.sleep(0.2)

    if plate_detected_at is not None:
        capture_ended_at = plate_detected_at + post_capture
        while processing_active:
            if window and not _plate_source_valid(window):
                return []
            remaining = capture_ended_at - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.2, remaining))
        capture_window_start = max(
            capture_started_at, plate_detected_at - pre_capture)
        if window and not _plate_source_valid(window):
            return []
        candidates = ip_camera_manager.triggered_plate_frames(
            pair_id, capture_window_start, capture_ended_at, **source)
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


def _read_event_plate(window, code):
    """Fall back only for an outage, never for an ambiguous or empty paired view."""
    if not window['use_main']:
        frames = collect_plate_frames(window['pair_id'], window['started'], window=window)
        if _plate_source_valid(window):
            if not frames:
                return None
            result = plate_recognizer.recognize_best_frame(
                frames, violation_code=code, save_image_file=False)
            if _plate_source_valid(window):
                return result
    if window['main_views'] and _select_main_view(window):
        return plate_recognizer.recognize_best_frame(
            window['main_views'], violation_code=code, save_image_file=False)
    return None


def _discard_new_plate(path, code):
    """Only called on a definitive rejection. An ambiguous SQL failure keeps the file for inspection."""
    import re
    candidate = (DATA_DIR / path.replace(chr(92), '/').removeprefix('/api/images/')).resolve()
    if (re.fullmatch(re.escape(code) + r'_[a-f0-9]{32}_plate\.jpg', candidate.name)
            and any(candidate.is_relative_to((DATA_DIR / root).resolve())
                    for root in ('evidence', 'violations/plates'))
            and not get_database().references_plate(path)):
        candidate.unlink(missing_ok=True)


def plate_loop():
    while processing_active:
        try:
            violation_id, code, window = plate_queue.get(timeout=.2)
        except queue.Empty:
            continue
        camera_id = window['source']['camera_id']
        try:
            started = perf_counter()
            result = _read_event_plate(window, code)
            if not result:
                increment('plate_skipped', camera_id)
                continue
            observe('plate_ocr', (perf_counter() - started) * 1000, camera_id)
            crop = result.get('plate_crop')
            if result.get('regions_found', 0) != 1 or crop is None or not _plate_source_valid(window):
                increment('plate_skipped', camera_id)
                continue
            if review_journal is not None:
                review_journal.check_storage()
            path = plate_recognizer.save_plate_image(crop, code)
            if path and _plate_source_valid(window):
                relative = path.replace(chr(92), '/').removeprefix('/api/images/')
                size = (DATA_DIR / relative).stat().st_size
                number = result.get('plate_number') if result.get('is_valid') else None
                started = perf_counter()
                attached = get_database().attach_plate(
                    violation_id, number, result.get('confidence', 0), path, size)
                observe('plate_database', (perf_counter() - started) * 1000, camera_id)
                if not attached:
                    _discard_new_plate(path, code)
                increment('plate_attached' if attached else 'plate_skipped', camera_id)
            else:
                if path:
                    _discard_new_plate(path, code)
                increment('plate_skipped' if path else 'plate_failures', camera_id)
        except Exception:
            increment('plate_failures', camera_id)
            logger.exception('Optional plate capture failed for %s', code)
        finally:
            # Do not retain the last motorcycle image while the queue is idle.
            window.pop('main_views', None)
            result = crop = None
            plate_queue.task_done()


# Processing lifecycle
def start_processing():
    """Serialize control requests and never overlap capture, logging or OCR."""
    with _lifecycle_lock:
        if processing_active:
            return False
        if any(worker and worker.is_alive() for worker in (capture_thread, logging_thread, plate_thread)):
            logger.warning('Previous workers are still draining. Processing has not restarted.')
            return False
        # A retired inference call can only finish under ai_worker_lock. Its
        # stop token rejects late output even after the next run has started.
        _discard_retired_work()
        return _start_workers()


def _start_workers():
    global processing_active, capture_thread, ai_thread, ai_stop_event, logging_thread, plate_thread, live_run
    live_run = RunMetadata(helmet_detector, motorcycle_detector, drops=frame_queue.metrics()['drop_reasons'])
    logger.info('Starting inference run %s', json.dumps(live_run.report()))
    
    if ip_camera_manager:
        ip_camera_manager.start_active()
    processing_active = True
    
    ai_stop_event = threading.Event()
    capture_thread = threading.Thread(target=frame_capture_loop, daemon=True, name="FrameCapture")
    ai_thread = threading.Thread(target=ai_processing_loop, args=(ai_stop_event,), daemon=True, name="AIProcessing")
    logging_thread = threading.Thread(target=logging_loop, daemon=True, name="DatabaseLogging")
    plate_thread = threading.Thread(target=plate_loop, daemon=True, name="PlateCapture")
    try:
        logging_thread.start()
        plate_thread.start()
        capture_thread.start()
        ai_thread.start()
        start_maintenance_worker()
    except Exception:
        _stop_workers()
        raise
    
    logger.info("All processing threads and maintenance worker started")
    return True


def stop_processing():
    """Stop producers first. Retain all accepted reviews until the logger finishes."""
    with _lifecycle_lock:
        if not processing_active:
            return False
        _stop_workers()
        return True


def _discard_retired_work():
    """Raw frames and optional OCR become invalid when their source retires."""
    while True:
        try:
            frame_queue.get_nowait()
        except queue.Empty:
            break
    while True:
        try:
            plate_queue.get_nowait()
        except queue.Empty:
            break
        plate_queue.task_done()
        increment('plate_skipped')
    with _plate_window_lock:
        _plate_windows.clear()


def _stop_workers():
    global processing_active
    ai_stop_event.set()
    processing_active = False
    # Keep the camera generations available while the owner closes eligible
    # reviews. A blocked model cannot hold the camera open indefinitely.
    if ai_thread and ai_thread.is_alive():
        ai_thread.join(timeout=2)
    if ip_camera_manager:
        ip_camera_manager.stop_all()
    stop_maintenance_worker()
    for worker in (capture_thread, plate_thread, logging_thread):
        if worker and worker.is_alive():
            worker.join(timeout=2)
    _discard_retired_work()
    if live_run is not None:
        logger.info('Finished inference run %s', json.dumps(live_run.report(frame_queue.metrics()['drop_reasons'])))
    outstanding = [worker.name for worker in (capture_thread, ai_thread, plate_thread, logging_thread)
                   if worker and worker.is_alive()]
    if outstanding or ai_processing_queue.unfinished_tasks:
        logger.warning('Workers still draining: %s. Pending review work: %d',
                       outstanding, ai_processing_queue.unfinished_tasks)
    else:
        logger.info("All processing threads stopped")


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
    """System health status with camera, inference and resource signals split."""
    db_health = check_database_health()
    sync_stats = frame_synchronizer.get_stats() if frame_synchronizer else {}
    
    feeds = ip_camera_manager.inference_status() if ip_camera_manager else {}
    camera_metrics = ip_camera_manager.metrics(feeds) if ip_camera_manager else {
        'cameras': {}, 'online': 0, 'capture_fps': 0.0, 'preview_fps': 0.0,
        'preview_latency_ms': None}
    local = getattr(helmet_detector, 'local_detector', helmet_detector)
    model_error = (detection_error() or getattr(local, 'error', None)
                   or getattr(motorcycle_detector, 'error', None))
    message = model_error
    cameras = camera_metrics['cameras']
    # Reject a result retired between the two snapshots. Local USB results
    # have no managed generation and remain independent.
    feeds = {key: feed for key, feed in feeds.items()
             if feed.get('generation') is None or (
                 cameras.get(key, {}).get('online') and
                 cameras[key]['generation'] == feed['generation'])}
    mains = {key: row for key, row in cameras.items() if row.get('camera_type') == 'wide_angle'}
    queue_metrics = frame_queue.metrics()
    admin = session.get('admin_logged_in')
    for key, row in mains.items():
        if models_warming_up:
            row['ai_state'] = 'warming_up'
        elif model_error:
            row['ai_state'] = 'failed'
        elif not processing_active:
            row['ai_state'] = 'paused'
        if admin:
            row['processing'] = stage_metrics(key)
            row['queue'] = queue_metrics['by_camera'].get(key, {'queued': 0, 'drop_reasons': {}})
    fresh_feeds = [feed for feed in feeds.values() if feed['fresh']]
    if not db_health['healthy'] or last_save_error:
        message = 'Storage unavailable. Check database and evidence settings.'
    elif models_warming_up:
        message = 'AI models warming up'
    elif not model_error and not processing_active:
        message = 'Detection paused'
    elif not model_error and camera_metrics['cameras'] and not camera_metrics['online']:
        # Camera connectivity is measured from delivered frames and stays
        # independent from how fast inference happens to be running.
        message = 'Camera offline'
    elif not model_error and any(not row['online'] for row in mains.values()):
        message = 'One or more main cameras are offline'
    elif not model_error and any(row['ai_state'] == 'failed' for row in mains.values()):
        message = 'Frame analysis failed on a main camera'
    elif not model_error and any(row['ai_state'] == 'input_stalled' for row in mains.values()):
        message = 'Camera input stalled. Analysis resumes when fresh frames arrive.'
    elif not model_error and any(row['ai_state'] == 'analyzing' for row in mains.values()):
        message = 'Analyzing the first camera frame'
    elif not model_error and any(row['ai_state'] == 'degraded' and
                                 not feeds.get(key, {}).get('fresh') for key, row in mains.items()):
        message = 'No recent analysis result. Check inference speed.'
    elif not model_error and (not fresh_feeds or any(
            not feeds.get(key, {}).get('fresh') for key in mains)):
        message = ('Camera online; waiting for an inference sample'
                   if camera_metrics['online'] else
                   'Waiting for fresh frames from a main camera')
    elif not model_error and any(feed['fresh'] and feed['too_slow'] for feed in feeds.values()):
        message = 'Inference too slow for consistent rider confirmation'
    warnings = []
    if review_journal is not None and review_journal.waiting():
        warnings.append('Some pending reviews are on disk awaiting database recovery.')
    if any(row.get('camera_type') == 'plate' and not row['online'] for row in cameras.values()):
        warnings.append('Plate camera offline. Check the main camera evidence.')
    if any(row.get('preview_error') for row in cameras.values()):
        warnings.append('Preview encoding interrupted')
    ai_state = ('warming_up' if models_warming_up else 'failed' if model_error else
                'paused' if not processing_active else 'failed' if any(
                    row['ai_state'] == 'failed' for row in mains.values()) else
                'degraded' if any(row['ai_state'] in ('degraded', 'input_stalled') for row in mains.values()) else
                'analyzing' if not fresh_feeds and any(row['ai_state'] == 'analyzing' for row in mains.values()) else
                'waiting' if not fresh_feeds else 'degraded' if message else 'running')
    return jsonify({
        'status': 'degraded' if message or warnings else 'ok',
        'warnings': warnings,
        'detection': {'ready': not message,
                      'state': ai_state, 'models_ready': not (models_warming_up or bool(model_error)),
                      'configured_camera_fps': PERFORMANCE_CONFIG['processing_fps'],
                      'configured_worker_fps': PERFORMANCE_CONFIG['cpu_processing_fps'],
                      'completed_fps': round(sum(f.get('completed_fps', 0) for f in feeds.values()), 2),
                      'message': message or 'Detection active',
                      'feeds': feeds if admin else {}},
        'processing_active': processing_active,
        'database': {'healthy': db_health['healthy']},
        'frame_sync': sync_stats,
        'camera': camera_metrics,
        'models': {
            **({'run': live_run.report(queue_metrics['drop_reasons'])} if live_run and admin else {}),
            **({'plate': ('disabled' if not PLATE_DETECTION_CONFIG['enabled'] else
                          'ready' if getattr(plate_recognizer, 'plate_model', None) is not None
                          else 'unavailable'),
                'tesseract': 'ready' if getattr(plate_recognizer, 'ocr_ready', False)
                else 'unavailable'} if admin else {}),
            'helmet': getattr(local, 'backend', 'unavailable'),
            'motorcycle': getattr(motorcycle_detector, 'backend', 'unavailable'),
            'runtime': {name: detector.runtime_stats()
                        for name, detector in (('helmet', local), ('motorcycle', motorcycle_detector))
                        if callable(getattr(type(detector), 'runtime_stats', None))},
            'onnx_threads': PERFORMANCE_CONFIG.get('onnx_threads'),
            'onnx_inter_threads': PERFORMANCE_CONFIG['onnx_inter_threads'],
            'opencv_threads': cv2.getNumThreads(),
            'ffmpeg_threads': PERFORMANCE_CONFIG['ffmpeg_threads'],
            'torch_threads': PERFORMANCE_CONFIG.get('cpu_torch_threads'),
        },
        'system': system_metrics(),
        'processing': stage_metrics() if admin else {},
        'queues': {'frame_queue_size': queue_metrics['queued'],
                   'ai_queue_size': ai_processing_queue.qsize(),
                   'frames_received': queue_metrics['received'],
                   'frames_dropped': queue_metrics['dropped'],
                   'drop_reasons': queue_metrics['drop_reasons'],
                   'stale_drops': queue_metrics['drop_reasons'].get('stale', 0),
                   'peak_depth': queue_metrics['peak'],
                   'capacity': queue_metrics['capacity'],
                   'history_depth': queue_metrics['depth']},
        'violation_stats': violation_manager.get_stats() if violation_manager else {}
    }), 200

@app.route('/api/control/start', methods=['POST'])
@admin_required
@csrf_protect
def api_start_processing():
    """Start violation processing"""
    if start_processing():
        return jsonify({'success': True, 'message': 'Processing started'}), 200
    if not processing_active:
        return jsonify({'success': False, 'message': 'Previous workers are still draining'}), 409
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
    if logging_thread and logging_thread.is_alive():
        logging_thread.join(timeout=10)
        if logging_thread.is_alive() or ai_processing_queue.unfinished_tasks:
            logger.error('Shutdown with %d pending review jobs', ai_processing_queue.unfinished_tasks)
    if ip_camera_manager:
        ip_camera_manager.stop_all()
    
    if video_manager:
        video_manager.stop_all()
    
    app.extensions['footage_tests'].shutdown()

    # Dispose database connection pool
    dispose_pool()
    
    logger.info("Shutdown complete")

def serve(open_browser=False):
    """Use the same ownership, recovery and shutdown path for both launchers."""
    global review_journal
    from werkzeug.serving import make_server
    from modules.installation import acquire
    from modules.admin_account import configure_accounts

    if not ADMIN_CREDENTIALS['password']:
        sys.exit('Set ADMIN_PASSWORD in the project .env before starting the dashboard.')
    # Reserve the port before adopting storage or starting any background work.
    with make_server(FLASK_CONFIG['host'], FLASK_CONFIG['port'], app, threaded=True) as server, acquire() as owner:
        configure_accounts(app, owner)
        app.extensions['footage_tests'].check_storage = owner.verify
        server.timeout = .5
        try:
            review_journal = ReviewJournal(owner.roots['pending'], owner.verify)
            if not initialize_system():
                sys.exit('System initialization failed.')
            owner.verify()
            recover_reviews()
            if not start_processing():
                sys.exit('System initialization failed.')
            app.extensions['footage_tests'].start()
            logger.info("Dashboard ready on port %d", FLASK_CONFIG['port'])
            if open_browser:
                import webbrowser
                webbrowser.open(f"http://127.0.0.1:{FLASK_CONFIG['port']}/")
            while not owner.lost.is_set():
                server.handle_request()
            sys.exit('Database ownership or storage lost. Stopping processing.')
        except KeyboardInterrupt:
            logger.info("Received shutdown signal")
        finally:
            cleanup()


if __name__ == '__main__':
    serve()
