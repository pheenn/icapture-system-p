"""Paced recorded-camera checks through real workers, MJPEG and disposable storage.

Run as a separate process. No camera, production database or production evidence is used.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import psutil

from benchmark import distribution, measure


class ReviewStore:
    """Exercise real commits in isolation. This is not a MySQL latency benchmark."""
    def __init__(self, root):
        self.db = sqlite3.connect(root / 'reviews.db', check_same_thread=False)
        self.db.execute('CREATE TABLE reviews (code TEXT UNIQUE, camera TEXT, image TEXT, size INTEGER)')
        self.root = root

    def save(self, data):
        image = data['rider_image_path'].removeprefix('/api/images/')
        views = data.get('rider_views', ())
        # Only the primary JPEG is on disk. The row size includes secondary views.
        primary = (self.root / image).read_bytes()
        size = len(primary) + sum(len(view.jpeg) for view in views[1:])
        if size != data['evidence_size'] or (views and primary != views[0].jpeg):
            raise ValueError('Unexpected evidence size')
        with self.db:
            return self.db.execute('INSERT INTO reviews VALUES (?,?,?,?)', (
                data['violation_code'], data['camera_id'], image, data['evidence_size'])).lastrowid

    def check_recent_violation(self, *args, **kwargs):
        return False


def recorded_cameras(cameras, ids):
    """Supply the same local registrations to preview and worker reconciliation."""
    rows = [dict(camera_id=key, camera_type='wide_angle', location='benchmark',
                 active_status=1, ip_address='127.0.0.1', rtsp_port=8554, rtsp_path=key)
            for key in ids]
    return patch.object(cameras, 'execute_query', return_value=rows)


class PacedVideo:
    """Decode a CFR file at its own clock. Skip missed ticks instead of catching up."""
    def __init__(self, path, threads, interrupt):
        params = [cv2.CAP_PROP_N_THREADS, threads] if threads and hasattr(cv2, 'CAP_PROP_N_THREADS') else []
        self.cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG, params)
        self.fps = self.cap.get(cv2.CAP_PROP_FPS)
        self.next_frame = time.monotonic()
        self.interrupt = interrupt

    def get(self, key):
        return self.cap.get(key)

    def isOpened(self):
        return self.cap.isOpened() and self.fps > 0

    def read(self):
        if self.interrupt.is_set():
            self.interrupt.clear()
            return False, None
        now = time.monotonic()
        time.sleep(max(0, self.next_frame - now))
        self.next_frame = max(now, self.next_frame) + 1 / self.fps
        ok, frame = self.cap.read()
        if not ok:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            return self.cap.read()
        return ok, frame

    def release(self):
        self.cap.release()


def consume(port, camera, token, stop, counts, key):
    while not stop.is_set():
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
        try:
            conn.request('GET', '/' + camera, headers={'Authorization': token})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError('Local preview was refused')
            buf = b''
            while not stop.is_set():
                chunk = response.read1(65536)
                if not chunk:
                    break
                buf += chunk
                while b'\xff\xd9' in buf:
                    image, buf = buf.split(b'\xff\xd9', 1)
                    if b'\xff\xd8' in image:
                        counts[key] += 1
                if len(buf) > 16 * 1024**2:
                    raise ValueError('Unbounded multipart frame')
        except (OSError, http.client.HTTPException):
            if not stop.is_set():
                counts['transport_errors'] += 1
        finally:
            conn.close()
        stop.wait(.1)


def benchmark(args, root):
    import torch
    import app as system
    from config import PERFORMANCE_CONFIG as cfg
    from flask import Flask, Response, abort, request
    from werkzeug.serving import make_server
    from modules import evidence_manager, ip_camera_manager as cameras
    from modules.face_capture import FaceCapture
    from modules.helmet_detection import HelmetDetector
    from modules.motorcycle_detector import MotorcycleDetector
    from routes import cameras as routes
    from utils import performance

    cv2.setNumThreads(cfg.get('opencv_threads', 1))
    torch.set_num_threads(cfg['cpu_torch_threads'])
    torch.set_num_interop_threads(1)
    os.environ.pop('OPENCV_FFMPEG_CAPTURE_OPTIONS', None)
    repo = ReviewStore(root)
    system.violation_manager = system.get_violation_manager(repository=repo)
    system.face_capture = FaceCapture(str(root / 'fallback'))
    system.video_manager = SimpleNamespace(config={})
    manager = cameras.IPCameraManager(cfg['processing_fps'])
    system.ip_camera_manager = manager
    routes.set_ip_camera_manager(manager)
    settings = ('preview_fps', 'preview_jpeg_quality', 'preview_max_width', 'ai_queue_depth',
                'processing_fps', 'cpu_processing_fps', 'ffmpeg_threads', 'opencv_threads')
    result = dict(test=args.test, seconds_requested=args.seconds, clients=args.clients,
                  cameras=args.cameras, settings={k: cfg.get(k) for k in settings})
    if args.test != 'B':
        helmet = system.helmet_detector = HelmetDetector()
        moto = system.motorcycle_detector = MotorcycleDetector()
        if helmet.error or moto.error:
            raise RuntimeError(helmet.error or moto.error)
        result['models'] = [moto.backend, helmet.backend]
        options = {}
        if hasattr(system, 'local_photo_verifier'):
            options['verify_heads'] = system.local_photo_verifier(helmet)
        system.pipeline = system.RiderPipeline(moto, publish=manager.publish_observations, **options)
        cap = cv2.VideoCapture(str(args.video))
        ok, frame = cap.read()
        cap.release()
        if not ok:
            raise ValueError('Could not read source')
        moto.detect_motorcycles(frame)
        helmet.detect_helmets(frame)
        if helmet.error or moto.error:
            raise RuntimeError(helmet.error or moto.error)
    # This separate Flask app exposes only an authenticated, local preview.
    server_app = Flask('icapture-stream-bench')
    token = secrets.token_urlsafe()
    ids = ['bench-' + str(n) for n in range(args.cameras)]
    interrupts = {key: threading.Event() for key in ids}

    @server_app.get('/<camera>')
    @server_app.get('/api/cameras/<camera>/preview')
    def stream(camera):
        if camera not in ids or not secrets.compare_digest(request.headers.get('Authorization', ''), token):
            abort(403)
        return Response(routes._mjpeg(camera), mimetype='multipart/x-mixed-replace; boundary=frame')

    @server_app.get('/api/health')
    def health():
        if not secrets.compare_digest(request.headers.get('Authorization', ''), token):
            abort(403)
        with system.app.test_request_context('/api/health'):
            system.session['admin_logged_in'] = True
            return system.health_check()

    counts, ages, processing, depths, rss = Counter(), [], [], [], []
    viewers, stop = [], threading.Event()
    def open_local(url):
        key = url.rsplit('/', 1)[-1]
        return PacedVideo(args.video, cfg.get('ffmpeg_threads', 0), interrupts[key])

    finish = manager.finish_analysis
    def record(info, reason, callback, **kwargs):
        def committed():
            counts['ai-' + info['camera_id']] += 1
            ages.append(kwargs['frame_age_ms'])
            processing.append(kwargs['inference_ms'])
            callback()
        return finish(info, reason, committed, **kwargs)

    manager.finish_analysis = record
    with ExitStack() as stack:
        stack.callback(repo.db.close)
        worker = cameras.RTSPCameraWorker
        stack.enter_context(recorded_cameras(cameras, ids))
        stack.enter_context(patch.object(worker, '_open_capture', staticmethod(open_local)))
        stack.enter_context(patch.object(worker, '_run_heartbeat', lambda self: None))
        stack.enter_context(patch.object(system, 'check_database_health', lambda: {'healthy': True}))
        stack.enter_context(patch.object(evidence_manager, 'ACTIVE_ROOT', root / 'evidence'))
        stack.enter_context(patch.object(evidence_manager.storage_settings, 'get_setting', lambda key, default: default))
        for name in ('start_maintenance_worker', 'stop_maintenance_worker'):
            stack.enter_context(patch.object(system, name, lambda: None))
        server = make_server('127.0.0.1', 0, server_app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        stack.callback(manager.stop_all)
        if args.test == 'B':
            manager.start_active()
        else:
            system.start_processing()
            stack.callback(system.stop_processing)
        for key in ids:
            for n in range(args.clients):
                viewer = threading.Thread(target=consume, daemon=True, args=(
                    server.server_port, key, token, stop, counts, key + '-' + str(n)))
                viewer.start()
                viewers.append(viewer)
        stack.callback(stop.set)
        time.sleep(args.warmup)
        if args.browser:
            probe = Path(__file__).parent / 'tests' / 'dashboard_preview.cjs'
            chrome = subprocess.run(['node', str(probe)], text=True, capture_output=True, timeout=65,
                                    input=json.dumps(dict(port=server.server_port, token=token, duration=6)))
            if chrome.returncode:
                raise RuntimeError(chrome.stderr[-1200:])
            result['browser'] = json.loads(chrome.stdout)
        snapshots, gpu_samples = [], []
        performance.system_metrics(force=True)
        with measure(result):
            counts.clear()
            ages.clear()
            processing.clear()
            initial = system.frame_queue.metrics()['dropped']
            started = time.monotonic()
            interrupted = False
            proc = psutil.Process()
            while time.monotonic() - started < args.seconds:
                time.sleep(min(1, max(0, args.seconds - (time.monotonic() - started))))
                if args.disconnect and not interrupted and time.monotonic() - started >= args.seconds / 2:
                    interrupts[ids[0]].set()
                    interrupted = True
                snapshots.append(manager.metrics()['cameras'])
                gpu_samples.append(performance.system_metrics().get('gpu') or {})
                depths.append(system.frame_queue.qsize())
                rss.append(round(proc.memory_info().rss / 2**20, 1))
            finished = counts.copy()
        result.update(delivered_or_completed_fps={
            k: round(v / result['seconds'], 2) for k, v in finished.items() if k != 'transport_errors'},
            transport_errors=finished['transport_errors'], frame_age_ms=distribution(ages),
            processing_ms=distribution(processing), peak_depth=max(depths), rss_samples_mib=rss,
            drops=system.frame_queue.metrics()['dropped'] - initial, feeds={})
        result['gpu'] = {name: distribution([s[name] for s in gpu_samples if s.get(name) is not None])
                         for name in ('utilization_percent', 'process_busiest_engine_percent',
                                      'dedicated_used_mb', 'shared_used_mb')}
        if args.test != 'B':
            result['model_stats'] = [getattr(model, 'runtime_stats', lambda: {})()
                                     for model in (moto, helmet)]
        for key in ids:
            result['feeds'][key] = {
                name: distribution([s[key][name] for s in snapshots if s[key].get(name) is not None])
                for name in ('capture_fps', 'preview_fps', 'preview_source_fps', 'jpeg_encode_ms',
                             'preview_render_ms', 'delivery_write_ms', 'preview_latency_ms')}
            result['feeds'][key]['last'] = snapshots[-1][key]
        stop.set()
        if args.test != 'B':
            system.stop_processing()
        manager.stop_all()
        for viewer in viewers:
            viewer.join(timeout=5)
        result['live_viewers_after_stop'] = sum(t.is_alive() for t in viewers)
        result['saved_reviews'] = repo.db.execute('SELECT COUNT(*) FROM reviews').fetchone()[0]
        if hasattr(performance, 'stage_metrics'):
            result['stages_including_warmup_and_drain'] = performance.stage_metrics()
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--test', choices='BFGH', default='F')
    parser.add_argument('--seconds', type=float, default=20)
    parser.add_argument('--warmup', type=float, default=4)
    parser.add_argument('--clients', type=int, default=1)
    parser.add_argument('--cameras', type=int, default=1)
    parser.add_argument('--disconnect', action='store_true')
    parser.add_argument('--browser', action='store_true', help='Also run the optional headless dashboard probe')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend-dir', type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    if not args.video.is_file() or min(args.seconds, args.warmup, args.clients, args.cameras) <= 0:
        parser.error('Supply a local CFR video and positive trial settings')
    sys.path.insert(0, str(args.backend_dir.resolve()))
    os.environ.update(YOLO_OFFLINE='true', DB_HOST='127.0.0.1', DB_PORT='1',
                      DB_USER='bench', DB_PASSWORD='', DB_NAME='isolated_benchmark')
    with args.output.open('x', encoding='utf-8') as output, tempfile.TemporaryDirectory() as tmp:
        row = benchmark(args, Path(tmp))
        print(json.dumps(row), file=output)
        print(row['test'], row['delivered_or_completed_fps'], row['saved_reviews'], 'temporary reviews')


if __name__ == '__main__':
    main()
