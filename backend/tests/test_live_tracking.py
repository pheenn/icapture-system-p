"""The real RTSP worker, preview route and analysis loop with in-memory camera feeds."""
from queue import Queue
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
import pytest

import app as system
from modules import ip_camera_manager as cameras
from modules.frame_sync import FramePair, LatestFrames
from modules.motorcycle_detector import MotorcycleDetector
from modules.rider_pipeline import RiderPipeline
from routes import cameras as routes


CAMERA = dict(camera_id='main', camera_type='wide_angle', location='road', ip_address='127.0.0.1',
              rtsp_port=554, rtsp_path='Streaming/Channels/101')
BIKE = dict(bbox=[200, 240, 440, 480], class_name='motorcycle', confidence=.95)
TEXTURE = np.random.default_rng(78).integers(0, 256, (240, 240, 1), dtype=np.uint8)


def image(offset=0):
    frame = np.full((720, 1280, 3), 40, dtype=np.uint8)
    frame[240:480, 200 + offset:440 + offset] = TEXTURE
    return frame


def until(get, timeout=4):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = get()
        if value is not None:
            return value
        time.sleep(.005)
    pytest.fail('Timed out waiting for a camera frame or model stage')


class Feed:
    def __init__(self):
        self.frames = Queue()

    def isOpened(self):
        return True

    def read(self):
        frame = self.frames.get(timeout=8)
        return frame is not None, frame

    def release(self):
        pass


@pytest.fixture
def rig(monkeypatch):
    connections = Queue()
    opened = []

    def connect(url):
        feed = Feed()
        opened.append(feed)
        connections.put((url.rsplit('/', 1)[-1], feed))
        return feed

    monkeypatch.setattr(cameras.RTSPCameraWorker, '_open_capture', staticmethod(connect))
    monkeypatch.setitem(cameras.PERFORMANCE_CONFIG, 'show_detection_overlay', True)
    monkeypatch.setitem(cameras.MOTORCYCLE_GATE_CONFIG, 'virtual_line_enabled', False)
    manager = cameras.IPCameraManager(ai_fps=4)
    monkeypatch.setattr(routes, 'ip_camera_manager', manager)
    monkeypatch.setattr(routes, '_camera', lambda camera_id: CAMERA)
    monkeypatch.setattr(system, 'ip_camera_manager', manager)
    yield manager, connections
    for feed in opened:
        feed.frames.put(None)
    manager.stop_all()


def sample(manager):
    frames = manager.paired_ai_frames()
    if frames:
        main, plate, history, info, synced = frames[0]
        return FramePair(main, plate, info['timestamp'], camera_info=info,
                         plate_frames=history, is_synchronized=synced)


def bike_in_preview(manager, x):
    frame, _ = manager.preview_frame('main')
    if frame is None:
        return None
    # All source pixels are gray. Only the blue side of the motorcycle box
    # can satisfy this check at its expected (half-resolution) position.
    pixels = frame[150:210, x - 3:x + 4].astype(int)
    if pixels.size and np.any(pixels[:, :, 0] - pixels[:, :, 2] > 100):
        return frame


def test_early_bike_tracks_the_main_stream_and_two_viewers_share_the_jpeg(rig, monkeypatch):
    manager, connections = rig
    manager.start(CAMERA)
    channel, main = connections.get(timeout=2)
    assert channel == '101'
    main.frames.put(image())
    pair = until(lambda: sample(manager))
    assert pair.camera_info['generation'] > 0
    assert 0 <= time.monotonic() - pair.camera_info['captured_at'] < 1
    with patch.object(MotorcycleDetector, '_load_model'):
        gate = MotorcycleDetector()
    bike_started, allow_bike = Event(), Event()
    helmet_started, allow_helmet = Event(), Event()

    def bikes(frame):
        np.testing.assert_array_equal(frame, pair.wide_frame)
        bike_started.set()
        assert allow_bike.wait(5)
        return [dict(BIKE)]

    def heads(frame):
        np.testing.assert_array_equal(frame, pair.wide_frame)
        helmet_started.set()
        assert allow_helmet.wait(5)
        return {'detections': []}

    gate.model, gate.error, gate.detect_motorcycles = True, None, bikes
    monkeypatch.setattr(system, 'motorcycle_detector', gate)
    monkeypatch.setattr(system, 'helmet_detector', SimpleNamespace(model=True, error=None, process_frame=heads))
    monkeypatch.setattr(system, 'pipeline', RiderPipeline(gate, publish=manager.publish_observations))
    analysis = Thread(target=system.analyze_pair, args=(pair,))
    analysis.start()
    try:
        assert bike_started.wait(2)
        # Move the same texture while the detector is still working on frame 1.
        for offset in (12, 24):
            main.frames.put(image(offset))
            time.sleep(.12)
        allow_bike.set()
        assert helmet_started.wait(2)
        frame = until(lambda: bike_in_preview(manager, 112))
        assert frame.shape == (360, 640, 3)
        assert bike_in_preview(manager, 100) is None
        assert manager.inference_status() == {}
        assert connections.empty()
        np.testing.assert_array_equal(manager.frame('main'), image(24))

        url = '/api/cameras/main/preview'
        assert system.app.test_client().get(url).status_code == 401
        chunks = []
        with patch.object(cv2, 'imencode', wraps=cv2.imencode) as encode:
            for _ in range(2):
                client = system.app.test_client()
                with client.session_transaction() as session:
                    session['admin_logged_in'] = True
                with client.get(url, buffered=False) as response:
                    assert response.status_code == 200
                    chunks.append(next(response.response))
            encode.assert_not_called()
        assert chunks[0] == chunks[1]
        data = chunks[0].split(b'\r\n\r\n', 1)[1]
        assert cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).shape == frame.shape
    finally:
        allow_bike.set()
        allow_helmet.set()
        analysis.join(5)
    assert not analysis.is_alive()
    assert manager.inference_status()['main']['fresh']


def test_disconnect_reconnect_and_replacement_reject_late_stages_health_and_alerts(rig, monkeypatch):
    manager, connections = rig
    manager.start(CAMERA)
    _, first_feed = connections.get(timeout=2)
    first_feed.frames.put(image())
    old = until(lambda: sample(manager))
    started, release = Event(), Event()

    def slow_analysis(*args):
        started.set()
        assert release.wait(5)
        return SimpleNamespace(reason='Rider flagged for review', overlays=[BIKE], alerts=[(old, {})])

    monkeypatch.setattr(system, 'detection_error', lambda: None)
    monkeypatch.setattr(system, 'analyze_frame', slow_analysis)
    pending = Queue()
    monkeypatch.setattr(system, 'ai_processing_queue', pending)
    task = Thread(target=system.analyze_pair, args=(old,))
    task.start()
    try:
        assert started.wait(2)
        first_feed.frames.put(None)
        until(lambda: True if not manager.workers['main'].online else None)
        assert manager.preview_frame('main')[0] is None
        _, second_feed = connections.get(timeout=3)
        second_feed.frames.put(image())
        second = until(lambda: sample(manager))
        assert second.camera_info['generation'] > old.camera_info['generation']
        manager.publish_observations(old, 'motorcycles', [dict(BIKE, track_id='1', parent_id=None)])
        release.set()
        task.join(3)
        assert pending.empty() and manager.inference_status() == {}
        assert bike_in_preview(manager, 100) is None

        second_feed.frames.put(None)
        manager.start(CAMERA, force=True)
        _, third_feed = connections.get(timeout=3)
        third_feed.frames.put(image(12))
        third = until(lambda: sample(manager))
        assert third.camera_info['generation'] > second.camera_info['generation']
        assert not manager.is_current(second.camera_info)
    finally:
        release.set()
        task.join(5)


def test_model_failure_clears_an_early_observation_and_the_next_sample_can_recover(rig, monkeypatch):
    manager, connections = rig
    manager.start(CAMERA)
    _, feed = connections.get(timeout=2)
    feed.frames.put(image())
    pair = until(lambda: sample(manager))
    bike = dict(BIKE, track_id='1', parent_id=None)
    manager.publish_observations(pair, 'motorcycles', [bike])
    until(lambda: bike_in_preview(manager, 100))

    def failed(*args):
        raise RuntimeError('Helmet inference failed')

    monkeypatch.setattr(system, 'analyze_frame', failed)
    monkeypatch.setattr(system, 'detection_error', lambda: None)
    system.analyze_pair(pair)
    manager.publish_observations(pair, 'motorcycles', [bike])
    def clean():
        frame, _ = manager.preview_frame('main')
        if frame is not None and np.all(frame[:, :, 0] == frame[:, :, 2]):
            return frame
    until(clean)
    assert manager.inference_status() == {}
    feed.frames.put(image())
    next_pair = until(lambda: sample(manager))
    manager.publish_observations(next_pair, 'motorcycles', [bike])
    until(lambda: bike_in_preview(manager, 100))


def test_blocked_tracker_cannot_block_capture_or_restore_a_failed_box(rig, monkeypatch):
    manager, connections = rig
    in_tracker, release = Event(), Event()
    advance = cameras.DisplayTimeline.advance

    def slow_tracker(timeline, *args):
        boxes = advance(timeline, *args)
        if boxes and not in_tracker.is_set():
            in_tracker.set()
            assert release.wait(4)
        return boxes

    monkeypatch.setattr(cameras.DisplayTimeline, 'advance', slow_tracker)
    manager.start(CAMERA)
    _, feed = connections.get(timeout=2)
    feed.frames.put(image())
    pair = until(lambda: sample(manager))
    manager.publish_observations(pair, 'motorcycles', [dict(BIKE, track_id='1', parent_id=None)])
    try:
        assert in_tracker.wait(2)
        feed.frames.put(image(12))
        feed.frames.put(image(24))
        until(lambda: True if manager.workers['main'].frame_sequence == 3 else None)
        manager.analysis_failed(pair.camera_info)
        assert manager.preview_frame('main')[0] is None
    finally:
        release.set()
    frame = until(lambda: manager.preview_frame('main')[0])
    np.testing.assert_array_equal(frame, cv2.resize(image(24), (640, 360), interpolation=cv2.INTER_AREA))


def test_restart_during_slow_inference_runs_one_detector_and_discards_retired_decision(monkeypatch):
    started, second_started, release = Event(), Event(), Event()
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True)))
    for name in ('frame_capture_loop', 'logging_loop', 'plate_loop', 'start_maintenance_worker', 'stop_maintenance_worker'):
        monkeypatch.setattr(system, name, lambda: None)
    for name, value in dict(ip_camera_manager=None, processing_active=False, frame_queue=LatestFrames(),
                            ai_processing_queue=Queue(), detection_error=lambda: None).items():
        monkeypatch.setattr(system, name, value)

    def analyze(pair, *args):
        if pair.camera_info['sequence'] == 1:
            started.set()
            assert release.wait(8)
        else:
            second_started.set()
        return SimpleNamespace(reason='Rider flagged for review', alerts=[(pair, {})])

    def enqueue(sequence):
        info = dict(camera_id='legacy', sequence=sequence, captured_at=time.monotonic())
        system.frame_queue.put_nowait(FramePair(image(), None, time.time(), camera_info=info))

    monkeypatch.setattr(system, 'analyze_frame', analyze)
    system.start_processing()
    try:
        enqueue(1)
        assert started.wait(2)
        system.stop_processing()
        system.start_processing()
        enqueue(2)
        assert not second_started.wait(.1)
        release.set()
        assert second_started.wait(2)
        evidence, _ = system.ai_processing_queue.get(timeout=2)
        assert evidence.camera_info['sequence'] == 2
        assert system.ai_processing_queue.empty()
    finally:
        release.set()
        system.stop_processing()


def test_worker_finishes_an_admitted_frame_after_the_live_freshness_window(monkeypatch):
    stop = Event()
    queued = LatestFrames(history_size=2)
    older = FramePair(image(), None, time.time() - 12, camera_info={
        'camera_id': 'road', 'sequence': 7, 'captured_at': time.monotonic() - 12})
    queued.put_nowait(older)
    fresh = FramePair(image(), None, time.time(), camera_info={
        'camera_id': 'road', 'sequence': 8, 'captured_at': time.monotonic()})
    queued.put_nowait(fresh)
    analyzed = []
    delivered = []
    clock = [time.monotonic()]
    monkeypatch.setattr(system, 'time', SimpleNamespace(monotonic=lambda: clock[0]))

    def analyze(pair, *_):
        analyzed.append(pair)
        clock[0] += 12  # Inference started fresh but finished after the age limit.
        return SimpleNamespace(reason='Selecting rider photo', alerts=[(pair, {})])

    def deliver(alerts, _):
        delivered.extend(alerts)
        stop.set()
    monkeypatch.setattr(system, 'deliver_reviews', deliver)
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True)))
    for name, value in dict(processing_active=True, frame_queue=queued, ip_camera_manager=None,
                            pipeline=None, detection_error=lambda: None, analyze_frame=analyze).items():
        monkeypatch.setattr(system, name, value)
    watchdog = Thread(target=lambda: stop.wait(2) or stop.set())
    watchdog.start()
    try:
        system.ai_processing_loop(stop)
    finally:
        stop.set()
        watchdog.join()
    assert queued.metrics()['drop_reasons'] == {'stale': 1}
    assert analyzed == [fresh]
    assert delivered == [(fresh, {})]


@pytest.mark.parametrize('role, overlay', [('plate', True), ('wide_angle', False)])
def test_raw_preview_uses_the_dedicated_substream(rig, monkeypatch, role, overlay):
    manager, connections = rig
    monkeypatch.setitem(cameras.PERFORMANCE_CONFIG, 'show_detection_overlay', overlay)
    camera = dict(CAMERA, camera_type=role)
    manager.start(camera)
    feeds = dict(connections.get(timeout=2) for _ in range(2))
    assert set(feeds) == {'101', '102'}
    feeds['101'].frames.put(image())
    feeds['102'].frames.put(np.full((120, 160, 3), 203, np.uint8))
    def raw():
        frame, _ = manager.preview_frame('main')
        if frame is not None and np.all(frame == 203):
            return frame
    assert until(raw).shape == (120, 160, 3)
    if role == 'plate':
        assert manager.paired_ai_frames() == []
        assert manager.workers['main'].get_recent_plate_frames()
