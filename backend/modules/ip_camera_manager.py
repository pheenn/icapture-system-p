"""Managed RTSP and HTTP MJPEG camera workers used by the admin dashboard.

Workers own OpenCV handles; Flask requests only read their latest frame.  Passwords
are decrypted only while a worker connects and are never returned or logged.
"""
import base64
import http.client
import ipaddress
import math
import os
import threading
import time
from time import perf_counter
from collections import deque
from datetime import datetime, timezone
from itertools import count
from statistics import median
from urllib.parse import quote, unquote, urlsplit

import cv2
import numpy as np
from cryptography.fernet import Fernet, InvalidToken

from config import MOTORCYCLE_GATE_CONFIG, PERFORMANCE_CONFIG
from modules.db_pool import execute_query
from modules.frame_sync import PhotoBuffer
from modules.display_tracker import DisplayTimeline, HISTORY_SECONDS
from modules.replay_review import draw_boxes
from utils.logger import get_logger
from utils.performance import observe

logger = get_logger('ip_camera_manager')
_stream_generations = count(1)
PLATE_SAMPLES_PER_SECOND = 4


def _plate_copy(sample):
    """Decode large buffered snapshots only on an actual alert, outside the lock."""
    if isinstance(sample, bytes):
        return cv2.imdecode(np.frombuffer(sample, np.uint8), cv2.IMREAD_COLOR)
    return sample.copy()

# FFmpeg reads this process-wide option at open. Never switch it while other
# threads are connecting, or apply low-delay demux flags to local replay files.
_transport = PERFORMANCE_CONFIG.get('rtsp_transport', 'tcp')
os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS',
                      'rtsp_transport;' + ('udp' if _transport == 'udp' else 'tcp'))


def reserved_replay(camera):
    """The old localhost test publisher can never create live incidents."""
    return (str(camera.get('ip_address', '')).strip().lower() in ('127.0.0.1', '::1', 'localhost')
            and str(camera.get('rtsp_port')) == '8554'
            and (camera.get('rtsp_path') or '').strip('/') == 'test')


def live_eligible(camera):
    return camera.get('active_status', True) in (True, 1, '1') and not reserved_replay(camera)


def camera_protocol(camera):
    """Older records use the managed_rtsp marker or a legacy stream URL."""
    return 'http_mjpeg' if camera.get('stream_url') == 'managed_http_mjpeg' else 'rtsp'


def _valid_frame(frame):
    return (isinstance(frame, np.ndarray) and frame.dtype == np.uint8
            and frame.ndim == 3 and frame.shape[2] == 3 and frame.size > 0)


def _timeout(operation):
    return int(PERFORMANCE_CONFIG.get(f'camera_{operation}_timeout_ms', 5000))


class _RTSPBacklog:
    """Compare progress across a read gap, never phone and PC wall clocks."""

    def __init__(self):
        self.previous = None
        self.started = None
        self.lag = 0.0

    def check(self, capture, received, read_ms):
        # FFmpeg sometimes returns a buffered H.264 frame with success=True
        # after its interrupt timeout. That frame cannot establish liveness.
        if read_ms >= _timeout('read'):
            return 'reconnect'
        pts = capture.get(cv2.CAP_PROP_POS_MSEC) if hasattr(capture, 'get') else None
        if not isinstance(pts, (int, float)) or not math.isfinite(pts) or pts < 0:
            if self.started is not None:
                return 'reconnect'
            self.previous = None
            return 'publish'
        previous, self.previous = self.previous, (received, pts)
        if previous is None or pts <= previous[1]:
            if self.started is not None:
                return 'reconnect'
            return 'publish'
        # Only a discrete stall starts recovery. Many phones advertise a
        # fixed rate while supplying variable-rate video, so never accumulate
        # ordinary clock drift over the lifetime of a stream.
        gap = received - previous[0] - (pts - previous[1]) / 1000
        if self.started is None:
            if gap <= PERFORMANCE_CONFIG['max_frame_age_seconds']:
                return 'publish'
            self.started = received
            self.lag = gap
        else:
            self.lag += gap
        if self.lag <= .15:
            self.started = None
            return 'publish'
        # Drain bursts quickly, then reconnect if the source remains behind.
        return 'reconnect' if received - self.started >= .35 else 'skip'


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
    if not address.is_private or address.is_unspecified or address.is_multicast or '%' in value:
        raise ValueError('Only private-network camera addresses are allowed')
    return str(address)


class _HTTPMJPEG:
    """Read one bounded multipart JPEG at a time, without proxies or redirects."""

    MAX_JPEG = 16 * 1024 ** 2
    MAX_HEADER = 8192

    def __init__(self, url):
        parsed = urlsplit(url)
        host = validate_private_ip(parsed.hostname or '')
        headers = {'Accept': 'multipart/x-mixed-replace', 'Cache-Control': 'no-cache'}
        if parsed.username is not None:
            raw = unquote(parsed.username) + ':' + unquote(parsed.password or '')
            headers['Authorization'] = 'Basic ' + base64.b64encode(raw.encode()).decode('ascii')
        self.connection = http.client.HTTPConnection(host, parsed.port or 80, timeout=_timeout('open') / 1000)
        self.response = None
        self.buffer = bytearray()
        try:
            self.connection.request('GET', parsed.path, headers=headers)
            self.connection.sock.settimeout(_timeout('read') / 1000)
            self.response = self.connection.getresponse()
            mime = self.response.headers
            if self.response.status != 200 or mime.get_content_type() != 'multipart/x-mixed-replace':
                raise ValueError('Expected an HTTP MJPEG response')
            boundary = mime.get_boundary()
            if not boundary or len(boundary) > 200:
                raise ValueError('Invalid MJPEG boundary')
            self.boundary = b'--' + boundary.encode('ascii')
        except Exception:
            self.release()
            raise

    def isOpened(self):
        return self.response is not None and not self.response.closed

    def read(self):
        deadline = time.monotonic() + _timeout('read') / 1000

        def receive():
            if time.monotonic() >= deadline:
                raise TimeoutError('MJPEG frame timeout')
            block = self.response.read1(65536)
            if not block:
                raise EOFError('MJPEG stream ended')
            self.buffer.extend(block)

        # Some phone apps omit per-part Content-Length. Consume to the next
        # MIME boundary in that case instead of guessing from embedded EXIF.
        while True:
            end = self.buffer.find(b'\r\n\r\n')
            if end > self.MAX_HEADER or (end < 0 and len(self.buffer) > self.MAX_HEADER):
                raise ValueError('Oversized MJPEG header')
            if end >= 0:
                break
            receive()
        lines = self.buffer[:end].strip().splitlines()
        del self.buffer[:end + 4]
        if not lines or lines[0] != self.boundary:
            raise ValueError('Invalid MJPEG part')
        length = None
        for line in lines[1:]:
            key, _, value = line.partition(b':')
            if key.lower() == b'content-length':
                length = int(value.strip())
                if not 0 < length <= self.MAX_JPEG:
                    raise ValueError('Invalid JPEG length')
        if length is None:
            marker = b'\r\n' + self.boundary
            start = 0
            while (length := self.buffer.find(marker, start)) < 0:
                if len(self.buffer) > self.MAX_JPEG:
                    raise ValueError('Oversized MJPEG part')
                start = max(0, len(self.buffer) - len(marker))
                receive()
        while len(self.buffer) < length:
            receive()
        if not 0 < length <= self.MAX_JPEG or not self.buffer.startswith(b'\xff\xd8'):
            raise ValueError('Invalid JPEG payload')
        data = np.frombuffer(self.buffer[:length], dtype=np.uint8)
        del self.buffer[:length]
        frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
        return True, frame

    def release(self):
        if self.response is not None:
            self.response.close()
        self.connection.close()


class RTSPCameraWorker:
    def __init__(self, camera):
        self.camera = camera
        self.frame = None
        self.photo_buffer = PhotoBuffer()
        self.frame_lock = threading.Lock()
        self.preview_ready = threading.Condition(self.frame_lock)
        self.preview_frame_data = None
        self.track_preview = (camera.get('camera_type') == 'wide_angle' and
                              PERFORMANCE_CONFIG.get('show_detection_overlay', True))
        self.generation = next(_stream_generations)
        self.initial_generation = self.generation
        self.preview_epoch = 0
        self.pending_stages = deque(maxlen=64)
        self.failed_sequence = -1
        self.cached_preview = None
        self.stop_event = threading.Event()
        self.thread = None
        self.preview_thread = None
        self.render_thread = None
        self.heartbeat_thread = None
        self.online = False
        self.state = 'connecting'
        self.error = None
        self.last_success = None
        self.next_ai_submit = 0.0
        self.last_db_heartbeat = 0.0
        self.frame_sequence = 0
        self.last_ai_sequence = -1
        self.captured_at = 0.0
        self.timestamp = 0.0
        self.media_time = None
        # FFmpeg can drain a burst much faster than the advertised source FPS.
        self.capture_times = deque(maxlen=1024)
        self.preview_times = deque(maxlen=120)
        self.preview_source_times = deque(maxlen=120)
        self.encoded_frames = self.preview_source_frames = self.completed_frames = 0
        self.last_preview_source = None
        self.render_changed = threading.Event()
        self.delivery_times = deque(maxlen=2048)
        self.preview_clients = 0
        self.last_write_ms = None
        self.last_encode_ms = None
        self.last_render_ms = None
        self.preview_captured_at = 0.0
        self.preview_failures = 0
        self.preview_error = None
        self.configured_capture_fps = None
        self.decode_failures = 0
        self.skipped_backlog_frames = self.lag_reconnects = 0
        self.open_failures = 0
        self.reconnect_count = 0
        self.resolution_changes = 0
        self.last_ai_state = 'waiting'
        self.last_preview_latency_ms = None
        self.reconnect_delay = 0.0
        self.last_error_at = None
        # Preserve 15 seconds for alerts finalized after the motorcycle exits.
        self.plate_history = deque(maxlen=15 * PLATE_SAMPLES_PER_SECOND)
        self.next_plate_sample = 0.

    def _has_dedicated_preview_stream(self):
        """Hikvision channel URLs expose 101/102 as main/sub streams."""
        path = self.camera['rtsp_path'].lstrip('/')
        return (camera_protocol(self.camera) == 'rtsp'
                and 'Streaming/Channels/' in path and path.endswith('1'))

    def _url(self):
        return self._build_url(self.camera['rtsp_path'])

    def _build_url(self, path):
        username = self.camera.get('username') or ''
        token = self.camera.get('password_encrypted')
        host = validate_private_ip(self.camera['ip_address'])
        authority = '{}:{}'.format(f'[{host}]' if ':' in host else host, self.camera['rtsp_port'])
        if username or token:
            password = decrypt_password(token) if token else ''
            authority = '{}:{}@{}'.format(
                quote(username, safe=''), quote(password, safe=''), authority)
        scheme = 'http' if camera_protocol(self.camera) == 'http_mjpeg' else 'rtsp'
        return '{}://{}/{}'.format(scheme, authority, path.lstrip('/'))

    def _preview_url(self):
        """Use the Hikvision substream for a responsive dashboard preview."""
        path = self.camera['rtsp_path'].lstrip('/')
        if 'Streaming/Channels/' in path and path.endswith('1'):
            path = path[:-1] + '2'
        return self._build_url(path)

    @staticmethod
    def _open_capture(url):
        """Keep HTTP redirects and RTSP-specific demux options out of MJPEG."""
        if url.startswith('http://'):
            return _HTTPMJPEG(url)
        capture = cv2.VideoCapture()
        # These FFmpeg properties are open-only. Setting them on an unopened
        # handle leaves the default timeout and can stall worker replacement.
        params = []
        for prop, operation in (('CAP_PROP_OPEN_TIMEOUT_MSEC', 'open'),
                                ('CAP_PROP_READ_TIMEOUT_MSEC', 'read')):
            if hasattr(cv2, prop):
                params.extend((getattr(cv2, prop), _timeout(operation)))
        threads = PERFORMANCE_CONFIG.get('ffmpeg_threads', 0)
        if threads and hasattr(cv2, 'CAP_PROP_N_THREADS'):
            params.extend((cv2.CAP_PROP_N_THREADS, int(threads)))
        try:
            capture.open(url, cv2.CAP_FFMPEG, params)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            capture.release()
            raise
        return capture

    def start(self, *, heartbeat=True):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name='RTSP-{}'.format(self.camera['camera_id']))
        self.thread.start()
        if heartbeat:
            self.heartbeat_thread = threading.Thread(
                target=self._run_heartbeat, daemon=True,
                name='RTSP-Heartbeat-{}'.format(self.camera['camera_id']))
            self.heartbeat_thread.start()
        # A separately timed substream is useful for raw previews only.
        if not self.track_preview and self._has_dedicated_preview_stream():
            self.preview_thread = threading.Thread(
                target=self._run_preview, daemon=True,
                name='RTSP-Preview-{}'.format(self.camera['camera_id']))
            self.preview_thread.start()
        self.render_thread = threading.Thread(
            target=self._render_previews, daemon=True,
            name='RTSP-Render-{}'.format(self.camera['camera_id']))
        self.render_thread.start()

    def request_stop(self):
        self.stop_event.set()
        self.render_changed.set()
        self._disconnect()

    def stop(self):
        if not self.stop_event.is_set():
            self.request_stop()
        deadline = time.monotonic() + max(_timeout('open'), _timeout('read')) / 1000 + 1
        for thread in (self.thread, self.preview_thread, self.render_thread, self.heartbeat_thread):
            if thread and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
                if thread.is_alive():
                    logger.warning('Camera worker %s is still stopping', thread.name)

    @staticmethod
    def _rate(times, now, window=3.0):
        """Count events in (now - window, now], including simultaneous decodes."""
        if not times:
            return 0.0
        cutoff = now - window
        if times[0] <= cutoff:
            return round(sum(t > cutoff for t in times) / window, 1)
        # A partial window has one fewer measured intervals than samples.
        # Don't extrapolate a decoder's millisecond startup burst to a second.
        return round((len(times) - 1) / max(1.0, now - times[0]), 1)

    def _fresh(self, now):
        return (self.online and not self.stop_event.is_set() and self.captured_at > 0
                and 0 <= now - self.captured_at <= PERFORMANCE_CONFIG['camera_stale_seconds'])

    def metrics(self):
        """Capture and preview health counted from real frames, never loop runs."""
        with self.frame_lock:
            now = time.monotonic()
            age = now - self.captured_at if self.captured_at else None
            online = self._fresh(now)
            state = 'online' if online else ('stale' if self.online else self.state)
            if online and age > PERFORMANCE_CONFIG['max_frame_age_seconds']:
                state = 'stalled'
            deliveries = [(t, size) for t, size in self.delivery_times if t >= now - 3]
            preview = self.cached_preview[1] if self.cached_preview and online else None
            return {
                'online': online, 'state': state,
                'camera_type': self.camera.get('camera_type'),
                'protocol': camera_protocol(self.camera),
                'ai_state': (self.last_ai_state if online else 'waiting')
                            if self.camera.get('camera_type') == 'wide_angle' else None,
                'configured_capture_fps': self.configured_capture_fps,
                'generation': self.generation,
                'decoded_frames': self.frame_sequence + self.skipped_backlog_frames,
                'skipped_backlog_frames': self.skipped_backlog_frames,
                'lag_reconnects': self.lag_reconnects,
                'encoded_frames': self.encoded_frames,
                'preview_source_frames': self.preview_source_frames,
                'completed_frames': self.completed_frames,
                'capture_fps': self._rate(self.capture_times, now) if online else 0.0,
                'last_decoded_at': self.last_success.isoformat() + 'Z' if self.last_success else None,
                'decode_failures': self.decode_failures, 'open_failures': self.open_failures,
                'reconnect_count': self.reconnect_count, 'resolution_changes': self.resolution_changes,
                'configured_preview_fps': PERFORMANCE_CONFIG['preview_fps'],
                'preview_fps': self._rate(self.preview_times, now) if online else 0.0,
                'preview_source_fps': self._rate(self.preview_source_times, now) if online else 0.0,
                'preview_width': preview.shape[1] if preview is not None else None,
                'preview_height': preview.shape[0] if preview is not None else None,
                'jpeg_quality': PERFORMANCE_CONFIG['preview_jpeg_quality'],
                'jpeg_encode_ms': self.last_encode_ms, 'preview_render_ms': self.last_render_ms,
                'preview_clients': self.preview_clients, 'preview_failures': self.preview_failures,
                'preview_error': self.preview_error,
                # Aggregate across viewers. These count resumed WSGI yields,
                # not browser decodes, single-view FPS or network acknowledgements.
                'delivered_fps': round(len(deliveries) / 3, 1),
                'delivered_bytes_per_second': round(sum(size for _, size in deliveries) / 3),
                'delivery_write_ms': self.last_write_ms,
                'preview_latency_ms': (round(self.last_preview_latency_ms, 1)
                                       if self.last_preview_latency_ms is not None else None),
                'frame_age_seconds': round(age, 2) if age is not None else None,
                'retry_seconds': round(max(0, self.reconnect_delay -
                                            (now - self.last_error_at)), 1)
                                 if self.reconnect_delay and self.last_error_at else 0.0,
            }

    def status(self):
        """Connectivity is based on decoded frames, not on inference speed."""
        result = self.metrics()
        result.update({
            'error': self.error,
            'last_connection_time': (self.last_success.isoformat()
                                     if self.last_success else None),
        })
        if self.online and result['frame_age_seconds'] is not None and not result['online']:
            result['error'] = 'No recent camera frames'
        return result

    def get_frame(self, with_sequence=False):
        with self.frame_lock:
            frame, sequence = (self.frame if self._fresh(time.monotonic()) else None), self.frame_sequence
        frame = frame.copy() if frame is not None else None
        return (frame, sequence) if with_sequence else frame

    @property
    def plate_clock(self):
        """Use aligned media positions in replay and monotonic arrival times on live feeds."""
        return self.captured_at if self.media_time is None else self.media_time

    def get_recent_plate_frames(self, max_age=8.0):
        """Return recent plate frames, newest first, without exposing storage."""
        with self.frame_lock:
            cutoff = (time.monotonic() if self.media_time is None else self.media_time) - max_age
            frames = [frame for captured, frame in reversed(self.plate_history) if captured >= cutoff]
        return [_plate_copy(frame) for frame in frames]

    def get_plate_frames_between(self, started_at, ended_at, *, with_times=False):
        """Return plate frames captured inside one triggered event window."""
        with self.frame_lock:
            samples = [(captured, frame) for captured, frame in self.plate_history
                       if started_at <= captured <= ended_at]
        if with_times:
            return [(captured, _plate_copy(frame)) for captured, frame in samples]
        return [_plate_copy(frame) for _, frame in reversed(samples)]

    def _fresh_preview(self):
        now = time.monotonic()
        return (self.cached_preview and self._fresh(now)
                and now - self.preview_captured_at <= PERFORMANCE_CONFIG['camera_stale_seconds'])

    def get_preview_frame(self):
        with self.frame_lock:
            cached = self.cached_preview if self._fresh_preview() else None
        return (cached[1].copy(), cached[0]) if cached else (None, 0)

    def accepts(self, info):
        """The caller holds frame_lock so the source cannot change under this check."""
        return (self._fresh(time.monotonic()) and self.generation == info.get('generation')
                and info['sequence'] > self.failed_sequence)

    def wait_for_preview(self, previous, timeout):
        with self.preview_ready:
            self.preview_ready.wait_for(lambda: self.stop_event.is_set() or
                                        (self._fresh_preview() and self.cached_preview[0] != previous), timeout)
            cached = self.cached_preview
            if not self._fresh_preview() or cached[0] == previous:
                return None, previous
            return cached[2], cached[0]

    def mjpeg_frames(self):
        """Yield the latest encoded frame once per viewer without an output queue."""
        previous = None
        last_sent = time.monotonic()
        with self.frame_lock:
            self.preview_clients += 1
        try:
            while not self.stop_event.is_set():
                first = previous is None
                jpg, previous = self.wait_for_preview(previous, 1)
                if jpg is None:
                    # WSGI cannot observe a closed browser while no writes occur.
                    if time.monotonic() - last_sent > PERFORMANCE_CONFIG['camera_stale_seconds']:
                        return
                    continue
                # End each image with its boundary now. Browsers which wait for
                # the delimiter can display it even if the next RTSP read stalls.
                chunk = ((b'--frame\r\n' if first else b'') +
                         b'Content-Type: image/jpeg\r\nCache-Control: no-store\r\nContent-Length: ' +
                         str(len(jpg)).encode('ascii') + b'\r\n\r\n' + jpg + b'\r\n--frame\r\n')
                started = perf_counter()
                yield chunk
                last_sent = time.monotonic()
                write_ms = (perf_counter() - started) * 1000
                observe('preview_wsgi_yield', write_ms, self.camera['camera_id'])
                with self.frame_lock:
                    if previous[0] == self.generation and not self.stop_event.is_set():
                        self.delivery_times.append((last_sent, len(chunk)))
                        self.last_write_ms = round(write_ms, 2)
        finally:
            with self.frame_lock:
                self.preview_clients -= 1

    def _reset_preview(self):
        """Invalidate work already rendering as well as buffered model stages. Caller holds frame_lock."""
        self.preview_epoch += 1
        self.pending_stages.clear()
        self.cached_preview = None
        self.render_changed.set()
        self.preview_captured_at = 0.0
        self.last_preview_latency_ms = self.last_encode_ms = self.last_render_ms = None
        self.preview_ready.notify_all()

    def _retire_generation(self):
        """Caller holds frame_lock. No samples or overlays cross this boundary."""
        self.generation = next(_stream_generations)
        self.frame = self.preview_frame_data = None
        self.photo_buffer.clear()
        self.photo_buffer = PhotoBuffer()
        self.failed_sequence = -1
        self.next_ai_submit = 0.0
        self.last_ai_state = 'waiting'
        self.capture_times.clear()
        self.preview_times.clear()
        self.preview_source_times.clear()
        self.last_preview_source = None
        self.delivery_times.clear()
        self.last_write_ms = None
        self.plate_history.clear()
        self.next_plate_sample = 0.
        self._reset_preview()

    def _disconnect(self, state='disconnected'):
        with self.frame_lock:
            self.state = 'disconnected' if self.stop_event.is_set() else state
            self.online = False
            self._retire_generation()

    def _render_previews(self):
        """Only the render thread touches this timeline. It never writes evidence."""
        timeline = DisplayTimeline() if self.track_preview else None
        previous = None
        serial = 0
        interval = 1 / PERFORMANCE_CONFIG['preview_fps']
        next_frame = perf_counter()
        while not self.stop_event.is_set():
            # Sleep until a frame/overlay changes. Under load skip intermediate
            # arrivals, taking the latest snapshot only after the rate limit.
            self.render_changed.wait(.25)
            if self.stop_event.wait(max(0, next_frame - perf_counter())):
                return
            self.render_changed.clear()
            started = time.monotonic()
            with self.frame_lock:
                if not self._fresh(time.monotonic()):
                    continue
                sub = self.preview_frame_data
                if (not self.track_preview and sub is not None and
                        started - sub[2] <= PERFORMANCE_CONFIG['camera_stale_seconds']):
                    frame, sequence, captured_at = sub
                    source = 'sub'
                else:
                    frame, sequence, captured_at = self.frame, self.frame_sequence, self.captured_at
                    source = 'main'
                epoch, generation = self.preview_epoch, self.generation
                key = (epoch, source, sequence)
                if frame is None or (key == previous and not self.pending_stages):
                    continue
                stages = list(self.pending_stages)
                self.pending_stages.clear()
            next_frame = perf_counter() + interval
            try:
                if timeline and (previous is None or previous[0] != epoch):
                    timeline.clear()
                render_start = perf_counter()
                frame = self._render_frame(frame, sequence, captured_at, stages, timeline)
                encode_start = perf_counter()
                ok, jpeg = cv2.imencode('.jpg', frame, [
                    cv2.IMWRITE_JPEG_QUALITY, PERFORMANCE_CONFIG['preview_jpeg_quality']])
                if not ok:
                    raise RuntimeError('JPEG encoding failed')
                encoded = jpeg.tobytes()
                encode_ms = (perf_counter() - encode_start) * 1000
                encoded_at = time.monotonic()
            except Exception as exc:
                # A malformed observation or a transient encoder failure must
                # never kill the renderer or leave the last annotated frame live.
                with self.frame_lock:
                    if epoch != self.preview_epoch:
                        continue
                    self.preview_failures += 1
                    self.preview_error = 'Preview rendering failed'
                    self._reset_preview()
                if self.preview_failures == 1 or self.preview_failures % 30 == 0:
                    logger.warning('Camera %s preview rendering failed (%s, %s)',
                                   self.camera['camera_id'], type(exc).__name__,
                                   getattr(exc, 'func', 'renderer'))
                self.stop_event.wait(.1)
                continue
            with self.preview_ready:
                if (epoch != self.preview_epoch or not self._fresh(time.monotonic())
                        or encoded_at - captured_at > PERFORMANCE_CONFIG['camera_stale_seconds']):
                    continue
                serial += 1
                self.cached_preview = ((generation, serial), frame, encoded)
                self.preview_error = None
                self.preview_captured_at = captured_at
                self.encoded_frames += 1
                self.preview_times.append(encoded_at)
                if self.last_preview_source != (generation, source, sequence):
                    self.last_preview_source = (generation, source, sequence)
                    self.preview_source_frames += 1
                    self.preview_source_times.append(encoded_at)
                self.last_preview_latency_ms = (encoded_at - captured_at) * 1000
                self.last_render_ms = round((encode_start - render_start) * 1000, 2)
                self.last_encode_ms = round(encode_ms, 2)
                previous = key
                self.preview_ready.notify_all()
            observe('preview_jpeg_encode', encode_ms, self.camera['camera_id'])
            observe('preview_arrival_to_encode', (encoded_at - captured_at) * 1000, self.camera['camera_id'])

    def _render_frame(self, frame, sequence, captured_at, stages, timeline):
        # Capture replaces frames. Drawing always uses a private copy.
        h, w = frame.shape[:2]
        limit = PERFORMANCE_CONFIG['preview_max_width']
        if w > limit:
            started = perf_counter()
            frame = cv2.resize(frame, (limit, max(1, round(h * limit / w))),
                               interpolation=cv2.INTER_LINEAR if w < 2 * limit else cv2.INTER_AREA)
            observe('preview_resize', (perf_counter() - started) * 1000, self.camera['camera_id'])
        started = perf_counter()
        if timeline:
            for pair, stage, observations in stages:
                info = pair.camera_info
                timeline.observe(pair.wide_frame, info['sequence'], info['captured_at'], stage, observations)
            boxes = timeline.advance(frame, sequence, captured_at)
            if boxes:
                frame = draw_boxes(frame, boxes)
        virtual_line = (self.camera.get('camera_type') == 'wide_angle'
                        and MOTORCYCLE_GATE_CONFIG['virtual_line_enabled'])
        if virtual_line:
            frame = IPCameraManager._draw_virtual_line(frame.copy())
        if timeline or virtual_line:
            observe('preview_track_and_draw', (perf_counter() - started) * 1000, self.camera['camera_id'])
        return frame

    @staticmethod
    def _release(capture):
        if capture is not None:
            try:
                capture.release()
            except Exception as exc:
                logger.warning('Camera handle release failed (%s)', type(exc).__name__)

    def _run_preview(self):
        """Use the main source while a dedicated substream is unavailable."""
        delay, sequence = 1, 0
        while not self.stop_event.is_set():
            capture = None
            try:
                capture = self._open_capture(self._preview_url())
                if not capture.isOpened():
                    raise RuntimeError('Unable to open RTSP preview stream')
                backlog = _RTSPBacklog()
                while not self.stop_event.is_set():
                    started = perf_counter()
                    ok, frame = capture.read()
                    received = perf_counter()
                    if not ok or not _valid_frame(frame):
                        raise RuntimeError('RTSP preview frame read failed')
                    action = backlog.check(capture, received, (received - started) * 1000)
                    if action == 'reconnect':
                        raise TimeoutError('RTSP preview stalled')
                    if action == 'skip':
                        continue
                    sequence += 1
                    delay = 1
                    with self.frame_lock:
                        if self.stop_event.is_set():
                            break
                        # The first substream read may win the startup race.
                        # Rendering still requires a fresh main decode.
                        if self.online or self.state == 'connecting':
                            self.preview_frame_data = (frame, sequence, time.monotonic())
                            self.render_changed.set()
            except Exception as exc:
                if not self.stop_event.is_set():
                    with self.frame_lock:
                        if self.preview_frame_data is not None:
                            self.preview_frame_data = None
                            self._reset_preview()
                    logger.warning('Camera %s substream unavailable (%s), using main feed',
                                   self.camera['camera_id'], type(exc).__name__)
            finally:
                self._release(capture)
            self.stop_event.wait(delay)
            delay = min(delay * 2, 5)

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

    def _publish_frame(self, frame, *, media_time=None):
        """Publish a newly decoded source frame. Callers transfer ownership."""
        now = time.monotonic()
        timestamp = time.time() if media_time is None else media_time
        # Keep the cadence steady across jitter, with exact media ticks for
        # replay. Encode HD history before taking the preview/analysis lock.
        clock = now if media_time is None else media_time
        plate = None
        if self.camera.get('camera_type') == 'plate' and clock >= self.next_plate_sample:
            plate = frame
            if frame.nbytes > 1024 * 1024:
                ok, encoded = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 97])
                if ok:
                    plate = encoded.tobytes()
        with self.frame_lock:
            if self.stop_event.is_set():
                return
            # Windows Python 3.11 monotonic() can tick only every 15.6 ms.
            # Multiple valid reads in one tick have different sequence numbers.
            # Retiring on equality discards in-flight AI and all FPS history.
            if self.frame is not None and (
                    frame.shape != self.frame.shape or now < self.captured_at
                    or now - self.captured_at > PERFORMANCE_CONFIG['camera_stale_seconds']):
                self.resolution_changes += int(frame.shape != self.frame.shape)
                self._retire_generation()
            self.online, self.state, self.error = True, 'online', None
            self.frame = frame
            self.frame_sequence += 1
            self.captured_at = now
            self.timestamp = timestamp
            self.media_time = media_time
            self.last_success = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
            self.capture_times.append(now)
            if self.camera.get('camera_type') == 'wide_angle':
                self.photo_buffer.add(frame, timestamp, now, self.frame_sequence)
            self.render_changed.set()
            self.reconnect_delay = 0.0
            if plate is not None:
                self.plate_history.append((clock, plate))
                interval = 1 / PLATE_SAMPLES_PER_SECOND
                target = self.next_plate_sample + interval
                self.next_plate_sample = target if target > clock else clock + interval

    def _run(self):
        delay = 1
        initial = True
        while not self.stop_event.is_set():
            cap = None
            opened = False
            invalid = False
            try:
                with self.frame_lock:
                    if not initial:
                        self.reconnect_count += 1
                        self.state = 'reconnecting'
                    initial = False
                    self.reconnect_delay = 0.0
                open_started = perf_counter()
                cap = self._open_capture(self._url())
                if not cap.isOpened():
                    raise RuntimeError('Unable to open camera stream')
                opened = True
                observe('camera_open', (perf_counter() - open_started) * 1000, self.camera['camera_id'])
                fps = cap.get(cv2.CAP_PROP_FPS) if hasattr(cap, 'get') else None
                self.configured_capture_fps = (round(fps, 2) if isinstance(fps, (int, float))
                                               and 0 < fps <= 1000 else None)
                backlog = _RTSPBacklog() if camera_protocol(self.camera) == 'rtsp' else None
                while not self.stop_event.is_set():
                    read_started = perf_counter()
                    ok, frame = cap.read()
                    received = perf_counter()
                    read_ms = (received - read_started) * 1000
                    if not ok:
                        raise RuntimeError('Frame read failed')
                    if not _valid_frame(frame):
                        invalid = True
                        raise ValueError('Invalid decoded frame')
                    # VideoCapture.read combines acquisition, wait and decoding.
                    observe('camera_read_including_wait', read_ms, self.camera['camera_id'])
                    action = backlog.check(cap, received, read_ms) if backlog else 'publish'
                    if action != 'publish':
                        with self.frame_lock:
                            self.capture_times.append(time.monotonic())
                            self.skipped_backlog_frames += 1
                            self.lag_reconnects += int(action == 'reconnect')
                        if action == 'reconnect':
                            raise TimeoutError('Camera stopped delivering current frames')
                        continue
                    self._publish_frame(frame)
                    delay = 1
            except Exception as exc:
                if self.stop_event.is_set():
                    break
                invalid = invalid or (opened and isinstance(exc, (ValueError, cv2.error)))
                with self.frame_lock:
                    self.decode_failures += int(opened)
                    self.open_failures += int(not opened)
                    self.error = 'Invalid camera frame' if invalid else 'Stream unavailable'
                    self.last_error_at = time.monotonic()
                    self.reconnect_delay = float(delay)
                self._disconnect('invalid' if invalid else 'disconnected')
                # Third-party exceptions can echo an authenticated source URL.
                logger.warning('Camera %s %s (%s), retrying in %ss', self.camera['camera_id'],
                               self.error, type(exc).__name__, delay)
            finally:
                self._release(cap)
            self.stop_event.wait(delay)
            # A phone can return a moment after an outage. Keep retries bounded
            # even after a long disconnect instead of adding half a minute.
            delay = min(delay * 2, 5)


class IPCameraManager:
    def __init__(self, ai_fps=5):
        self.workers = {}
        self.lock = threading.RLock()
        self.lifecycle_lock = threading.RLock()
        self.paused = False
        self.latest_detections = {}
        self.ai_interval = 1 / max(1, ai_fps)

    def start_active(self):
        with self.lifecycle_lock:
            rows = execute_query("SELECT * FROM cameras WHERE active_status=1 AND ip_address IS NOT NULL",
                                 fetch_mode='all')
            desired = {row['camera_id']: row for row in rows if live_eligible(row)}
            for key in set(self.workers) - desired.keys():
                self.stop(key)
            self.paused = False
            for row in desired.values():
                self.start(row)

    def start(self, camera, force=False):
        camera_id = camera['camera_id']
        # Joins must not hold the registry lock needed by every other feed.
        with self.lifecycle_lock:
            if self.paused or not live_eligible(camera):
                if camera_id in self.workers:
                    self.stop(camera_id)
                return False
            with self.lock:
                old = self.workers.get(camera_id)
                if (not force and old and old.thread and old.thread.is_alive()
                        and old.camera == camera):
                    return
                self.workers.pop(camera_id, None)
                self.latest_detections.pop(camera_id, None)
            if old:
                old.stop()
            worker = RTSPCameraWorker(camera)
            with self.lock:
                self.workers[camera_id] = worker
            worker.start()

    def stop(self, camera_id):
        with self.lifecycle_lock:
            with self.lock:
                self.latest_detections.pop(camera_id, None)
                worker = self.workers.pop(camera_id, None)
            if worker:
                worker.stop()

    def stop_all(self):
        with self.lifecycle_lock:
            self.paused = True
            with self.lock:
                workers = list(self.workers.values())
                self.workers.clear()
                self.latest_detections.clear()
            for worker in workers:
                worker.request_stop()
            for worker in workers:
                worker.stop()

    def status(self, camera_id):
        with self.lock:
            worker = self.workers.get(camera_id)
        if not worker:
            return {'online': False, 'state': 'disconnected', 'error': 'Not running'}
        return worker.status()

    def metrics(self, feeds=None):
        """Aggregate real capture/preview rates for independent health signals."""
        with self.lock:
            workers = list(self.workers.values())
        cameras = {worker.camera['camera_id']: worker.metrics() for worker in workers}
        if feeds is None:
            feeds = self.inference_status()
        for camera_id, feed in feeds.items():
            camera = cameras.get(camera_id)
            if (camera and camera['online'] and camera['camera_type'] == 'wide_angle'
                    and camera['generation'] == feed.get('generation')):
                camera['ai_state'] = feed['state']
        for camera in cameras.values():
            if camera['state'] == 'stalled' and camera['ai_state'] not in (None, 'failed'):
                camera['ai_state'] = 'input_stalled'
        return {
            'cameras': cameras,
            'online': sum(1 for item in cameras.values() if item['online']),
            'capture_fps': round(sum(item['capture_fps'] for item in cameras.values()), 1),
            'preview_fps': round(sum(item['preview_fps'] for item in cameras.values()), 1),
            'preview_latency_ms': max(
                (item['preview_latency_ms'] for item in cameras.values()
                 if item['preview_latency_ms'] is not None), default=None),
        }

    def frame(self, camera_id):
        with self.lock:
            worker = self.workers.get(camera_id)
        return worker.get_frame() if worker else None

    def paired_source_is_current(self, pair_id, *, plate_camera_id, plate_generation,
                                 camera_id, generation):
        """A delayed OCR result belongs only to the exact original pair."""
        if not pair_id or not camera_id or not plate_camera_id or None in (generation, plate_generation):
            return False
        with self.lock:
            main = self.workers.get(camera_id)
            plate = self.workers.get(plate_camera_id)
            if (not main or not plate or main.camera.get('camera_type') != 'wide_angle'
                    or plate.camera.get('camera_type') != 'plate'
                    or main.camera.get('pair_id') != pair_id or plate.camera.get('pair_id') != pair_id
                    or main.camera.get('direction') != plate.camera.get('direction')
                    or sum(w.camera.get('pair_id') == pair_id for w in self.workers.values()) != 2):
                return False
            with main.frame_lock, plate.frame_lock:
                now = time.monotonic()
                return (main.generation == generation and plate.generation == plate_generation
                        and main._fresh(now) and plate._fresh(now))

    def main_plate_source_is_current(self, pair_id, *, camera_id, generation,
                                     plate_camera_id, plate_generation):
        """Only reuse the original bike crop, never frames from a replacement feed."""
        with self.lock:
            main = self.workers.get(camera_id)
            if (not main or not pair_id or main.camera.get('pair_id') != pair_id
                    or main.camera.get('camera_type') != 'wide_angle'):
                return False
            others = [w for w in self.workers.values()
                      if w is not main and w.camera.get('pair_id') == pair_id]
            with main.frame_lock:
                if main.generation != generation or not main._fresh(time.monotonic()):
                    return False
            if not others:
                return plate_camera_id is None
            plate = others[0]
            if (len(others) != 1 or plate.camera.get('camera_type') != 'plate'
                    or plate.camera.get('direction') != main.camera.get('direction')):
                return False
            if plate_camera_id is None:
                # A single-camera capture stays bound to the main even if its partner returns.
                return True
            with plate.frame_lock:
                return (plate.camera['camera_id'] == plate_camera_id
                        and plate_generation is not None and plate.initial_generation <= plate_generation
                        and not plate._fresh(time.monotonic()))

    def triggered_plate_frames(self, pair_id, started_at, ended_at, *, with_times=False,
                               plate_camera_id=None, plate_generation=None, camera_id=None,
                               generation=None):
        """Snapshot only this event window. Reject remapped or reconnected sources."""
        if not pair_id or started_at > ended_at:
            return []
        tokens = dict(plate_camera_id=plate_camera_id, plate_generation=plate_generation,
                      camera_id=camera_id, generation=generation)
        bound = any(value is not None for value in tokens.values())
        with self.lock:
            if bound:
                if not self.paired_source_is_current(pair_id, **tokens):
                    return []
                worker = self.workers[plate_camera_id]
            else:
                # Callers without an event identity retain read-only access to
                # the latest unique plate source, never to an ambiguous pair.
                candidates = [w for w in self.workers.values()
                              if w.camera.get('camera_type') == 'plate' and w.camera.get('pair_id') == pair_id]
                if len(candidates) != 1 or not candidates[0].online:
                    return []
                worker = candidates[0]
        frames = worker.get_plate_frames_between(started_at, ended_at, with_times=with_times)
        if bound and not self.paired_source_is_current(pair_id, **tokens):
            return []
        return frames

    def mjpeg_frames(self, camera_id):
        with self.lock:
            worker = self.workers.get(camera_id)
        if worker:
            yield from worker.mjpeg_frames()

    def preview_frame(self, camera_id):
        """Return a private copy of the latest shared dashboard frame."""
        with self.lock:
            worker = self.workers.get(camera_id)
        return worker.get_preview_frame() if worker else (None, 0)

    def preview_jpeg(self, camera_id, previous, timeout=1):
        with self.lock:
            worker = self.workers.get(camera_id)
        return worker.wait_for_preview(previous, timeout) if worker else (None, previous)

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

    def is_current(self, info):
        if info.get('generation') is None:  # Legacy local-camera frames have no RTSP worker.
            return True
        with self.lock:
            worker = self.workers.get(info['camera_id'])
            if not worker:
                return False
            with worker.frame_lock:
                return worker.accepts(info)

    def begin_analysis(self, info):
        """Reserve only a current sample. A submitted job is not a completion."""
        if info.get('generation') is None:
            return True
        with self.lock:
            worker = self.workers.get(info['camera_id'])
            if not worker:
                return False
            with worker.frame_lock:
                if not worker.accepts(info):
                    return False
                if worker.last_ai_state == 'waiting':
                    worker.last_ai_state = 'analyzing'
                return True

    def publish_observations(self, pair, stage, observations):
        """Queue the measurements; the AI thread can proceed straight to its next stage."""
        info = pair.camera_info
        with self.lock:
            worker = self.workers.get(info['camera_id'])
        if not worker or not worker.track_preview:
            return
        oldest = time.monotonic() - HISTORY_SECONDS
        with worker.frame_lock:
            if worker.accepts(info) and info['captured_at'] >= oldest:
                while worker.pending_stages and worker.pending_stages[0][0].camera_info['captured_at'] < oldest:
                    worker.pending_stages.popleft()
                worker.pending_stages.append((pair, stage, observations))
                worker.render_changed.set()

    def analysis_failed(self, info):
        camera = info['camera_id']
        with self.lock:
            worker = self.workers.get(camera)
            if info.get('generation') is not None:
                if not worker:
                    return
                with worker.frame_lock:
                    if not worker.accepts(info):
                        return
                    worker.failed_sequence = info['sequence']
                    worker.last_ai_state = 'failed'
                    worker._reset_preview()
            self.latest_detections.pop(camera, None)

    def inference_status(self):
        """Report observed source cadence separately from completed model work."""
        with self.lock:
            now = time.monotonic()
            feeds = {}
            for camera, result in self.latest_detections.items():
                if not self.is_current(result):
                    continue
                age = now - result['captured_at']
                fresh = 0 <= age < 5
                row = {
                    'generation': result['generation'],
                    'age_seconds': round(age, 2), 'fresh': fresh,
                    'state': 'running' if fresh and not result['too_slow'] else 'degraded',
                    'too_slow': result['too_slow'], 'reason': result['reason'],
                    'fps': result['fps'], 'source_fps': result['fps'],
                    'completed_fps': RTSPCameraWorker._rate(result['completions'], now),
                    'inference_ms': result['inference_ms'], 'frame_age_ms': result['frame_age_ms'],
                    'last_processed_at': result['last_processed_at'],
                    'last_processed_frame_timestamp': result['timestamp'],
                }
                for name in ('inference', 'frame_age'):
                    samples = sorted(result[name + '_history'])
                    row[name + '_median_ms'] = round(median(samples), 1) if samples else None
                    row[name + '_p95_ms'] = (round(samples[math.ceil(.95 * len(samples)) - 1], 1)
                                             if samples else None)
                feeds[camera] = row
            return feeds

    def finish_analysis(self, info, reason, deliver_alerts, inference_ms=None,
                        frame_age_ms=None):
        """Commit health and queue measured alerts before a disconnect can retire this sample."""
        with self.lock:
            if info.get('generation') is None:
                if not self._record_completion(info, reason, inference_ms, frame_age_ms):
                    return
                deliver_alerts()
                return
            worker = self.workers.get(info['camera_id'])
            if worker:
                with worker.frame_lock:
                    if worker.accepts(info) and self._record_completion(
                            info, reason, inference_ms, frame_age_ms):
                        worker.last_ai_state = 'running'
                        worker.completed_frames += 1
                        # Caller collects accepted alerts in memory. No I/O here.
                        deliver_alerts()

    def _record_completion(self, info, reason, inference_ms=None, frame_age_ms=None):
        camera_id, sequence = info['camera_id'], info.get('sequence')
        previous = self.latest_detections.get(camera_id)
        if previous and previous['generation'] != info.get('generation'):
            previous = None
        if (previous and sequence is not None and previous['sequence'] is not None
                and sequence <= previous['sequence']):
            return False
        # Measure actual spacing of analyzed source frames, including dropped samples.
        captured_at = info['captured_at']
        times = previous['samples'] if previous else ()
        if times and captured_at <= times[-1]:
            times = ()
        times = (*times[-4:], captured_at)
        interval = (times[-1] - times[0]) / max(1, len(times) - 1)
        history = {name: previous[name] if previous else deque(maxlen=120)
                   for name in ('completions', 'inference_history', 'frame_age_history')}
        history['completions'].append(time.monotonic())
        if inference_ms is not None:
            history['inference_history'].append(inference_ms)
        if frame_age_ms is not None:
            history['frame_age_history'].append(frame_age_ms)
        self.latest_detections[camera_id] = {
            **history, 'last_processed_at': datetime.now(timezone.utc).isoformat(),
            'timestamp': info.get('timestamp'),
            'camera_id': camera_id, 'generation': info.get('generation'), 'sequence': sequence,
            'fps': round(1 / interval, 1) if interval > 0 else 0, 'reason': reason,
            'samples': times, 'captured_at': captured_at,
            'too_slow': len(times) >= 3 and interval > MOTORCYCLE_GATE_CONFIG['head_window_seconds'],
            'inference_ms': round(inference_ms, 1) if inference_ms is not None else None,
            'frame_age_ms': round(frame_age_ms, 1) if frame_age_ms is not None else None,
        }
        return True

    def update_detections(self, camera_id, detections, source_shape, captured_at=None, reason='',
                          generation=None, sequence=None):
        """Compatibility entry point for callers reporting a completed sample."""
        if not camera_id or not source_shape:
            return False
        info = dict(camera_id=camera_id, generation=generation, sequence=sequence,
                    captured_at=time.monotonic() if captured_at is None else captured_at)
        with self.lock:
            return self.is_current(info) and self._record_completion(info, reason)

    def photo_buffer_for(self, info):
        with self.lock:
            worker = self.workers.get(info['camera_id'])
            if worker:
                with worker.frame_lock:
                    if worker.generation == info['generation']:
                        return worker.photo_buffer
        return None

    def paired_ai_frames(self):
        """Return main-camera frames with only their configured plate partner."""
        result = []
        with self.lock:
            workers = list(self.workers.values())
        partners = {}
        workers = [w for w in workers if live_eligible(w.camera)]
        for candidate in workers:
            key = (candidate.camera.get('pair_id'), candidate.camera.get('camera_type'))
            # Duplicate roles make the pair ambiguous, even if one is offline.
            partners[key] = candidate if key not in partners else None
        for worker in workers:
            # Helmet/rider inference belongs to the main wide-angle camera.
            # Plate cameras remain available for preview and OCR, but must not
            # publish helmet labels on their feed.
            if worker.camera.get('camera_type') != 'wide_angle':
                continue
            with worker.frame_lock:
                now = time.monotonic()
                if (not worker._fresh(now) or worker.frame is None
                        or now < worker.next_ai_submit
                        or worker.frame_sequence == worker.last_ai_sequence
                        or now - worker.captured_at > PERFORMANCE_CONFIG['max_frame_age_seconds']):
                    continue
                frame, sequence, generation = worker.frame, worker.frame_sequence, worker.generation
                worker.last_ai_sequence = sequence
                next_submit = worker.next_ai_submit + self.ai_interval
                worker.next_ai_submit = next_submit if next_submit > now else now + self.ai_interval
                captured_at, timestamp = worker.captured_at, worker.timestamp
                plate_clock = worker.plate_clock
            pair_id = worker.camera.get('pair_id')
            plate_worker = partners.get((pair_id, 'plate'))
            plate_camera_id = plate_generation = None
            unique_main = bool(pair_id and partners.get((pair_id, 'wide_angle')) is worker)
            main_plate_source = unique_main and (pair_id, 'plate') not in partners
            if (unique_main and plate_worker
                    and worker.camera.get('direction') == plate_worker.camera.get('direction')):
                with plate_worker.frame_lock:
                    main_plate_source = not plate_worker._fresh(time.monotonic())
                    if (not main_plate_source and plate_worker.plate_history
                            and plate_worker.plate_history[0][0] <= plate_clock):
                        plate_camera_id = plate_worker.camera['camera_id']
                        plate_generation = plate_worker.generation
            result.append((frame.copy(), None, [], {
                'camera_id': worker.camera['camera_id'],
                'generation': generation,
                'sequence': sequence,
                'captured_at': captured_at,
                'timestamp': timestamp,
                'plate_clock': plate_clock,
                'plate_camera_id': plate_camera_id,
                'plate_generation': plate_generation,
                'main_plate_source': main_plate_source,
                'location': worker.camera['location'],
                'direction': worker.camera.get('direction'),
                'pair_id': pair_id,
            }, False))
        return result

    def ai_frames(self):
        """Backward-compatible main-frame view for older callers."""
        return [(main, info) for main, _plate, _history, info, _synced in self.paired_ai_frames()]
