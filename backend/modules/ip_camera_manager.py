"""Managed RTSP camera workers used by the admin camera dashboard.

Workers own OpenCV handles; Flask requests only read their latest frame.  Passwords
are decrypted only while a worker connects and are never returned or logged.
"""
import ipaddress
import os

# Prefer reliable TCP transport for phone RTSP servers. OpenCV reads this
# before its FFmpeg backend is initialized; deployment overrides are respected.
os.environ.setdefault(
    'OPENCV_FFMPEG_CAPTURE_OPTIONS',
    'rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;0|reorder_queue_size;0')
import threading
import time
from datetime import datetime
from urllib.parse import quote

import cv2
from collections import deque
from cryptography.fernet import Fernet, InvalidToken

from config import MOTORCYCLE_GATE_CONFIG, PERFORMANCE_CONFIG
from modules.db_pool import execute_query
from utils.logger import get_logger

logger = get_logger('ip_camera_manager')


def _fernet():
    key = os.getenv('CAMERA_CREDENTIAL_KEY')
    if not key:
        raise RuntimeError('CAMERA_CREDENTIAL_KEY is not configured')
    return Fernet(key.encode())


def encrypt_password(password):
    return _fernet().encrypt(password.encode()).decode()


def decrypt_password(token):
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError('Stored camera credential cannot be decrypted') from exc


def validate_private_ip(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError('Camera IP address is invalid') from exc
    if not address.is_private:
        raise ValueError('Only private-network camera addresses are allowed')
    return str(address)


class RTSPCameraWorker:
    def __init__(self, camera):
        self.camera = camera
        self.frame = None
        self.frame_lock = threading.Lock()
        self.preview_frame_data = None
        self.preview_frame_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.preview_thread = None
        self.heartbeat_thread = None
        self.online = False
        self.error = None
        self.last_success = None
        self.last_ai_submit = 0.0
        self.last_db_heartbeat = 0.0
        self.frame_sequence = 0
        self.last_ai_sequence = -1
        self.captured_at = 0.0
        self.timestamp = 0.0
        # Store time-spaced samples rather than the last ten raw frames. At a
        # 20 FPS camera, ten raw frames cover only ~0.5 seconds even though the
        # OCR event window asks for eight seconds.
        self.plate_history = deque(maxlen=20)
        self.last_plate_history_sample = 0.0
        self.plate_history_sample_interval = 0.5
        self.last_plate_sample = 0.0

    def _has_dedicated_preview_stream(self):
        """Hikvision channel URLs expose 101/102 as main/sub streams."""
        path = self.camera['rtsp_path'].lstrip('/')
        return 'Streaming/Channels/' in path and path.endswith('1')

    def _url(self):
        return self._build_url(self.camera['rtsp_path'])

    def _build_url(self, path):
        username = self.camera.get('username') or ''
        token = self.camera.get('password_encrypted')
        authority = '{}:{}'.format(self.camera['ip_address'], self.camera['rtsp_port'])
        if username or token:
            password = decrypt_password(token) if token else ''
            authority = '{}:{}@{}'.format(
                quote(username, safe=''), quote(password, safe=''), authority)
        return 'rtsp://{}/{}'.format(authority, path.lstrip('/'))

    def _preview_url(self):
        """Use the Hikvision substream for a responsive dashboard preview."""
        path = self.camera['rtsp_path'].lstrip('/')
        if 'Streaming/Channels/' in path and path.endswith('1'):
            path = path[:-1] + '2'
        return self._build_url(path)

    @staticmethod
    def _open_capture(url):
        """Open RTSP with bounded negotiation/read waits where supported."""
        capture = cv2.VideoCapture()
        if hasattr(cv2, 'CAP_PROP_OPEN_TIMEOUT_MSEC'):
            capture.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000)
        if hasattr(cv2, 'CAP_PROP_READ_TIMEOUT_MSEC'):
            capture.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000)
        capture.open(url, cv2.CAP_FFMPEG)
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return capture

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name='RTSP-{}'.format(self.camera['camera_id']))
        self.thread.start()
        self.heartbeat_thread = threading.Thread(
            target=self._run_heartbeat, daemon=True,
            name='RTSP-Heartbeat-{}'.format(self.camera['camera_id']))
        self.heartbeat_thread.start()
        # Generic phone RTSP servers commonly allow only one reader.  Reuse
        # the main frames for their dashboard preview.  Hikvision cameras have
        # a real low-bandwidth substream, so they retain a separate reader.
        if self._has_dedicated_preview_stream():
            self.preview_thread = threading.Thread(
                target=self._run_preview, daemon=True,
                name='RTSP-Preview-{}'.format(self.camera['camera_id']))
            self.preview_thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        if self.preview_thread:
            self.preview_thread.join(timeout=3)
        if self.heartbeat_thread:
            self.heartbeat_thread.join(timeout=3)

    def get_frame(self, with_sequence=False):
        with self.frame_lock:
            frame = self.frame.copy() if self.frame is not None else None
            return (frame, self.frame_sequence) if with_sequence else frame

    def get_recent_plate_frames(self, max_age=8.0):
        """Return recent plate frames, newest first, without exposing storage."""
        cutoff = time.monotonic() - max_age
        with self.frame_lock:
            return [frame.copy() for captured, frame in reversed(self.plate_history)
                    if captured >= cutoff]

    def get_plate_frames_between(self, started_at, ended_at):
        """Return plate frames captured inside one triggered event window."""
        with self.frame_lock:
            return [frame.copy() for captured, frame in reversed(self.plate_history)
                    if started_at <= captured <= ended_at]

    def get_preview_frame(self):
        with self.preview_frame_lock:
            if self.preview_frame_data is None:
                return None, 0
            frame, sequence = self.preview_frame_data
            return frame.copy(), sequence

    def _run_preview(self):
        """Continuously drain the low-bandwidth substream for the web UI."""
        delay = 1
        sequence = 0
        while not self.stop_event.is_set():
            capture = None
            try:
                capture = self._open_capture(self._preview_url())
                if not capture.isOpened():
                    raise RuntimeError('Unable to open RTSP preview stream')
                delay = 1
                while not self.stop_event.is_set():
                    ok, frame = capture.read()
                    if not ok or frame is None:
                        raise RuntimeError('RTSP preview frame read failed')
                    sequence += 1
                    with self.preview_frame_lock:
                        self.preview_frame_data = (frame, sequence)
            except Exception as exc:
                logger.warning('Camera %s preview unavailable: %s: %s',
                               self.camera['camera_id'], type(exc).__name__, exc)
                self.stop_event.wait(delay)
                delay = min(delay * 2, 30)
            finally:
                if capture is not None:
                    capture.release()

    def _run_heartbeat(self):
        """Persist camera health without ever pausing the frame reader."""
        while not self.stop_event.wait(10):
            last_success = self.last_success
            if last_success is None:
                continue
            try:
                execute_query(
                    'UPDATE cameras SET last_connection_time=:now WHERE camera_id=:id',
                    {'now': last_success, 'id': self.camera['camera_id']},
                    'none')
                self.last_db_heartbeat = time.monotonic()
            except Exception:
                logger.warning('Unable to update heartbeat for camera %s',
                               self.camera['camera_id'])

    def _run(self):
        delay = 1
        cap = None
        while not self.stop_event.is_set():
            try:
                # CAP_FFMPEG ensures RTSP uses FFmpeg when the installed OpenCV supports it.
                cap = self._open_capture(self._url())
                if not cap.isOpened():
                    raise RuntimeError('Unable to open RTSP stream')
                while not self.stop_event.is_set():
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        raise RuntimeError('RTSP frame read failed')
                    # A connected socket is not proof of a live camera. Only
                    # advertise Online after a frame has actually decoded.
                    self.online, self.error, delay = True, None, 1
                    with self.frame_lock:
                        self.frame = frame
                        self.frame_sequence += 1
                        sequence = self.frame_sequence
                        now_mono = time.monotonic()
                        self.captured_at = now_mono
                        self.timestamp = time.time()
                        if (self.camera.get('camera_type') == 'plate' and
                                now_mono - self.last_plate_sample >= 0.75):
                            if (now_mono - self.last_plate_history_sample >=
                                    self.plate_history_sample_interval):
                                self.plate_history.append(
                                    (now_mono, frame.copy()))
                                self.last_plate_history_sample = now_mono
                            self.last_plate_sample = now_mono
                    if not self._has_dedicated_preview_stream():
                        with self.preview_frame_lock:
                            self.preview_frame_data = (frame, sequence)
                    self.last_success = datetime.utcnow()
            except Exception as exc:
                self.online = False
                self.error = 'Stream unavailable'
                logger.warning('Camera %s unavailable: %s: %s',
                               self.camera['camera_id'], type(exc).__name__, exc)
                self.stop_event.wait(delay)
                delay = min(delay * 2, 30)
            finally:
                if cap is not None:
                    cap.release()
                    cap = None
        self.online = False


class IPCameraManager:
    def __init__(self, ai_fps=5):
        self.workers = {}
        self.lock = threading.RLock()
        self.detection_lock = threading.Lock()
        self.latest_detections = {}
        self.ai_interval = 1 / max(1, ai_fps)

    def start_active(self):
        rows = execute_query("SELECT * FROM cameras WHERE active_status=1 AND ip_address IS NOT NULL", fetch_mode='all')
        for camera in rows:
            self.start(camera)

    def start(self, camera, force=False):
        with self.lock:
            old = self.workers.get(camera['camera_id'])
            # A health/test request must not create another capture thread for
            # an unchanged, already-running camera.
            if (not force and old and old.thread and old.thread.is_alive() and
                    old.camera == camera):
                return
            old = self.workers.pop(camera['camera_id'], None)
            if old:
                old.stop()
            worker = RTSPCameraWorker(camera)
            self.workers[camera['camera_id']] = worker
            worker.start()

    def stop(self, camera_id):
        with self.detection_lock:
            self.latest_detections.pop(camera_id, None)
        with self.lock:
            worker = self.workers.pop(camera_id, None)
        if worker:
            worker.stop()

    def stop_all(self):
        for camera_id in list(self.workers):
            self.stop(camera_id)

    def status(self, camera_id):
        with self.lock:
            worker = self.workers.get(camera_id)
        if not worker:
            return {'online': False, 'error': 'Not running'}
        recent_frame = bool(
            worker.last_success and
            (datetime.utcnow() - worker.last_success).total_seconds() <= 5)
        online = bool(worker.online and recent_frame)
        error = worker.error
        if worker.online and not recent_frame:
            error = 'No recent camera frames'
        return {'online': online, 'error': error,
                'last_connection_time': worker.last_success.isoformat() if worker.last_success else None}

    def frame(self, camera_id):
        with self.lock:
            worker = self.workers.get(camera_id)
        return worker.get_frame() if worker else None

    def triggered_plate_frames(self, pair_id, started_at, ended_at):
        """Read only post-trigger frames from the plate camera in ``pair_id``."""
        if not pair_id:
            return []
        with self.lock:
            plate_worker = next((
                worker for worker in self.workers.values()
                if worker.camera.get('camera_type') == 'plate'
                and worker.camera.get('pair_id') == pair_id
            ), None)
        if not plate_worker or not plate_worker.online:
            return []
        return plate_worker.get_plate_frames_between(started_at, ended_at)

    def preview_frame(self, camera_id):
        """Return the latest frame and sequence number for an MJPEG client."""
        with self.lock:
            worker = self.workers.get(camera_id)
        if not worker:
            return None, 0
        frame, sequence = worker.get_preview_frame()
        if frame is None:
            frame, sequence = worker.get_frame(with_sequence=True)
        if (frame is not None and
                worker.camera.get('camera_type') == 'wide_angle' and
                MOTORCYCLE_GATE_CONFIG.get('virtual_line_enabled', False)):
            frame = self._draw_virtual_line(frame)
        if frame is not None and PERFORMANCE_CONFIG.get('show_detection_overlay', True):
            frame = self._draw_detection_overlay(camera_id, frame)
        return frame, sequence

    @staticmethod
    def _draw_virtual_line(frame):
        """Show the configured trigger line on previews, never on evidence."""
        height, width = frame.shape[:2]
        axis = MOTORCYCLE_GATE_CONFIG.get('virtual_line_axis', 'y')
        position = min(1.0, max(
            0.0, MOTORCYCLE_GATE_CONFIG.get('virtual_line_position', 0.62)))
        color = (0, 200, 255)
        if axis == 'x':
            coordinate = round(width * position)
            start, end = (coordinate, 0), (coordinate, height - 1)
            label_position = (max(4, min(width - 190, coordinate + 8)), 24)
        else:
            coordinate = round(height * position)
            start, end = (0, coordinate), (width - 1, coordinate)
            label_position = (8, max(20, coordinate - 8))
        cv2.line(frame, start, end, color, 2, cv2.LINE_AA)
        cv2.putText(frame, 'TRIGGER LINE', label_position,
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)
        return frame

    def inference_status(self):
        with self.detection_lock:
            now = time.monotonic()
            return {camera: {
                'age_seconds': round(now - result['captured_at'], 2),
                'fresh': now - result['captured_at'] < 5,
                'too_slow': result['too_slow'],
                'reason': result['reason'],
                'fps': result['fps'],
            } for camera, result in self.latest_detections.items()}

    def update_detections(self, camera_id, detections, source_shape,
                          captured_at=None, reason=''):

        """Publish AI results for the matching camera's dashboard preview."""
        if not camera_id or not source_shape:
            return
        safe_detections = []
        for detection in detections or []:
            bbox = detection.get('bbox')
            if not bbox or len(bbox) != 4:
                continue
            safe_detections.append({
                'bbox': tuple(int(value) for value in bbox),
                'class_name': str(detection.get('class_name', 'unknown')),
                'confidence': float(detection.get('confidence', 0.0)),
                'is_violation': bool(detection.get('is_violation', False)),
            })
        with self.detection_lock:
            now = time.monotonic()
            previous = self.latest_detections.get(camera_id)
            captured_at = now if captured_at is None else captured_at
            # Measure the actual spacing of analyzed frames from this camera.
            # Worker completion times vary with processing load and can bunch up.
            times = previous['samples'] if previous else ()
            if times and captured_at <= times[-1]:
                times = ()
            times = (*times[-4:], captured_at)
            interval = (times[-1] - times[0]) / max(1, len(times) - 1)
            fps = round(1 / interval, 1) if interval > 0 else 0
            self.latest_detections[camera_id] = {
                'fps': fps, 'reason': reason,
                'samples': times, 'captured_at': captured_at,
                'too_slow': len(times) >= 3 and interval > MOTORCYCLE_GATE_CONFIG['head_window_seconds'],
                'detections': safe_detections,
                'source_shape': tuple(source_shape[:2]),
                'updated_at': now,
            }

    def _draw_detection_overlay(self, camera_id, frame):
        with self.detection_lock:
            result = self.latest_detections.get(camera_id)
        # Avoid drawing a previous rider's box over a later vehicle.
        if not result or time.monotonic() - result['captured_at'] > .75:
            return frame
        source_height, source_width = result['source_shape']
        if not source_width or not source_height:
            return frame
        preview_height, preview_width = frame.shape[:2]
        scale_x = preview_width / source_width
        scale_y = preview_height / source_height
        for detection in result['detections']:
            x1, y1, x2, y2 = detection['bbox']
            x1 = max(0, min(preview_width - 1, round(x1 * scale_x)))
            x2 = max(0, min(preview_width - 1, round(x2 * scale_x)))
            y1 = max(0, min(preview_height - 1, round(y1 * scale_y)))
            y2 = max(0, min(preview_height - 1, round(y2 * scale_y)))
            name = detection['class_name'].lower().replace('_', '-').strip()
            if name in ('no-helmet', 'no helmet'):
                label, color = 'NO HELMET', (0, 0, 255)
            elif name == 'checking':
                label, color = 'CHECKING', (0, 196, 255)
            elif name == 'motorcycle':
                label, color = 'MOTORCYCLE', (255, 180, 50)
            elif name in ('improper-helmet', 'improper helmet'):
                label, color = 'IMPROPER HELMET', (0, 165, 255)
            else:
                label = 'HELMET' if name == 'helmet' else name.upper()
                color = (0, 255, 0) if not detection['is_violation'] else (0, 0, 255)
            label = '{} {:.0f}%'.format(label, detection['confidence'] * 100)
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            (text_width, text_height), _ = cv2.getTextSize(
                label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
            label_top = max(0, y1 - text_height - 8)
            cv2.rectangle(frame, (x1, label_top),
                          (min(preview_width - 1, x1 + text_width + 6), y1), color, -1)
            cv2.putText(frame, label, (x1 + 3, max(text_height, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1,
                        cv2.LINE_AA)
        return frame

    def paired_ai_frames(self):
        """Return main-camera frames with only their configured plate partner."""
        now = time.monotonic()
        result = []
        with self.lock:
            workers = list(self.workers.values())
        plate_workers = {
            worker.camera.get('pair_id'): worker for worker in workers
            if worker.camera.get('camera_type') == 'plate' and worker.camera.get('pair_id')
        }
        for worker in workers:
            # Helmet/rider inference belongs to the main wide-angle camera.
            # Plate cameras remain available for preview and OCR, but must not
            # publish helmet labels on their feed.
            if worker.camera.get('camera_type') != 'wide_angle':
                continue
            if now - worker.last_ai_submit < self.ai_interval:
                continue
            with worker.frame_lock:
                if (not worker.online or worker.frame is None
                        or worker.frame_sequence == worker.last_ai_sequence
                        or now - worker.captured_at > PERFORMANCE_CONFIG['max_frame_age_seconds']):
                    continue
                frame = worker.frame.copy()
                worker.last_ai_sequence = worker.frame_sequence
                captured_at, timestamp = worker.captured_at, worker.timestamp
            if worker.online:
                worker.last_ai_submit = now
                pair_id = worker.camera.get('pair_id')
                plate_worker = plate_workers.get(pair_id)
                # The plate worker buffers its own frames. Copy them only for
                # confirmed records, using the actual upstream capture time.
                plate_camera_id = (plate_worker.camera['camera_id']
                                   if plate_worker and plate_worker.online else None)
                result.append((frame, None, [], {
                    'camera_id': worker.camera['camera_id'],
                    'sequence': worker.last_ai_sequence,
                    'captured_at': captured_at,
                    'timestamp': timestamp,
                    'plate_camera_id': plate_camera_id,
                    'location': worker.camera['location'],
                    'direction': worker.camera.get('direction'),
                    'pair_id': pair_id,
                }, False))
        return result

    def ai_frames(self):
        """Backward-compatible main-frame view for older callers."""
        return [(main, info) for main, _plate, _history, info, _synced in self.paired_ai_frames()]
