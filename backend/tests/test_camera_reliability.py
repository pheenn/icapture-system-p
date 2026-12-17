"""Offline tests for the live camera workers. No sockets, models or database."""
from email.message import Message
from io import BytesIO
from threading import Event, Thread
import time
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest
from flask import Flask

from modules import ip_camera_manager as camera
from routes import cameras as routes


def worker(name='main', role='wide_angle', **extra):
    values = dict(camera_id=name, camera_type=role, location='road', direction='eastbound',
                  pair_id='p', ip_address='192.168.1.10', rtsp_path='live', rtsp_port=8554)
    return camera.RTSPCameraWorker({**values, **extra})


def image(value=25, width=64):
    return np.full((32, width, 3), value, np.uint8)


def test_plate_buffer_retains_early_samples_and_returns_independent_hd_frames():
    plate = worker('plate', 'plate')
    for i in range(12*11):
        plate._publish_frame(image(i), media_time=i/12)
    assert [int(frame[0, 0, 0]) for _, frame in plate.plate_history] == list(range(0, 132, 3))
    assert [t for t, _ in plate.get_plate_frames_between(.50, 1.0, with_times=True)] == [.50, .75, 1.]
    full = np.full((720, 1280, 3), 118, np.uint8)
    plate._publish_frame(full, media_time=11)
    assert len(plate.plate_history) == 1  # New resolution retires the old generation.
    assert len(plate.plate_history[0][1]) < full.nbytes
    copy = plate.get_plate_frames_between(0, time.monotonic())[0]
    assert copy.shape == full.shape
    copy[:] = 0
    assert plate.get_recent_plate_frames()[0].mean() > 110


def test_registration_preserves_protocol_and_never_serializes_credentials():
    app = Flask(__name__)
    source = dict(camera_name='Phone', ip_address='192.168.1.10', rtsp_path='video',
                  protocol='http_mjpeg')
    pair = dict(pair_name='South', location='Road', direction='eastbound', main_camera=source)
    with app.test_request_context(json=pair):
        _, _, cameras = routes._pair_payload()
    saved = cameras['wide_angle']
    assert saved['stream_url'] == 'managed_http_mjpeg'
    assert camera.RTSPCameraWorker(saved)._url() == 'http://192.168.1.10:80/video'
    saved.update(username='name', password_encrypted='encrypted')
    public = routes._public(saved)
    assert public['protocol'] == 'http_mjpeg'
    assert not {'username', 'password_encrypted', 'stream_url'} & public.keys()
    del source['protocol']
    with app.test_request_context(json=pair):
        _, _, revised = routes._pair_payload(cameras)
    assert revised['wide_angle']['stream_url'] == saved['stream_url']
    with app.test_request_context(json=dict(**source, pair_id='P', direction='eastbound', location='Road')):
        assert routes._payload()['stream_url'] == 'managed_rtsp'


@pytest.mark.parametrize('invalid', [
    {'protocol': 'file'}, {'ip_address': '8.8.8.8'}, {'ip_address': 'example.org'},
    {'rtsp_path': 'http://example.org/live'}, {'rtsp_path': '../stream'}, {'rtsp_port': 65536},
])
def test_http_source_rejects_invalid_or_external_inputs(invalid):
    item = dict(protocol='http_mjpeg', ip_address='192.168.1.10', rtsp_path='video')
    with pytest.raises(ValueError):
        routes._source({**item, **invalid}, None, 8554)


class _Response(BytesIO):
    def __init__(self, data, status=200):
        super().__init__(data)
        self.headers = Message()
        self.headers['Content-Type'] = 'multipart/x-mixed-replace; boundary="camera"'
        self.status = status

    def read1(self, limit):
        return self.read(min(37, limit))  # split MIME separators across network chunks


def test_http_mjpeg_decodes_fragmented_parts_with_and_without_lengths(monkeypatch):
    header = b'--camera\r\nContent-Type: image/jpeg\r\n'
    jpeg = cv2.imencode('.jpg', image())[1].tobytes()
    stream = (header + b'Content-Length: %d\r\n\r\n' % len(jpeg) + jpeg +
              b'\r\n' + header + b'\r\n' + jpeg + b'\r\n--camera--\r\n')
    connection = Mock()
    connection.getresponse.return_value = _Response(stream)
    monkeypatch.setattr(camera.http.client, 'HTTPConnection', Mock(return_value=connection))
    cap = worker(stream_url='managed_http_mjpeg')._open_capture('http://192.168.1.10:80/video')
    for _ in range(2):
        ok, frame = cap.read()
        assert ok and frame.shape == image().shape
    cap.release()
    connection.close.assert_called_once()
    assert connection.getresponse.return_value.closed


def test_http_rejects_redirects_and_oversized_parts(monkeypatch):
    connection = Mock()
    factory = Mock(return_value=connection)
    monkeypatch.setattr(camera.http.client, 'HTTPConnection', factory)
    connection.getresponse.return_value = _Response(b'', 302)
    with pytest.raises(ValueError, match='MJPEG response'):
        camera._HTTPMJPEG('http://192.168.1.10/video')
    factory.assert_called_once()
    connection.close.assert_called_once()
    connection.getresponse.return_value = _Response(b'--camera\r\nContent-Length: 99999999\r\n\r\n')
    cap = camera._HTTPMJPEG('http://192.168.1.10/video')
    with pytest.raises(ValueError, match='length'):
        cap.read()
    cap.release()


def test_camera_stale_and_new_geometry_invalidate_old_frames(monkeypatch):
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'camera_stale_seconds', 2)
    reader = worker()
    assert reader.status()['state'] == 'connecting'
    with patch.object(time, 'monotonic', return_value=10):
        reader._publish_frame(image())
        first = reader.generation
        assert reader.status()['online']
        assert reader.metrics()['last_decoded_at'].endswith('Z')
    with patch.object(time, 'monotonic', return_value=13):
        assert reader.status()['state'] == 'stale'
        assert reader.get_frame() is None
        reader._publish_frame(image())
        assert reader.generation != first
        second = reader.generation
    with patch.object(time, 'monotonic', return_value=14):
        reader._publish_frame(image(width=128))
        assert reader.generation != second
        assert reader.metrics()['resolution_changes'] == 1
        assert not reader.accepts(dict(generation=second, sequence=1))
    reader.stop()
    assert reader.status()['state'] == 'disconnected'


def test_windows_decode_burst_keeps_generation_and_inflight_analysis():
    manager = camera.IPCameraManager()
    main = manager.workers['main'] = worker()
    with patch.object(time, 'monotonic', return_value=10):
        main._publish_frame(image())
        info = manager.paired_ai_frames()[0][3]
        assert manager.begin_analysis(info)
        assert main.metrics()['ai_state'] == 'analyzing'
        for value in range(40):
            main._publish_frame(image(value))
        assert manager.is_current(info)
        assert len(main.capture_times) == 41
        assert manager.paired_ai_frames() == []
    with patch.object(time, 'monotonic', return_value=10.4):
        delivered = Mock()
        manager.finish_analysis(info, 'No motorcycle', delivered)
        delivered.assert_called_once()
        main._publish_frame(image())
        stats = manager.metrics()['cameras']['main']
        assert stats['decoded_frames'] == 42 and stats['completed_frames'] == 1
        assert stats['ai_state'] == 'running' and stats['generation'] == info['generation']
    with patch.object(time, 'monotonic', return_value=10.2):
        main._publish_frame(image())
        assert not manager.is_current(info)
        assert manager.inference_status() == {}


def test_capture_rate_counts_bursts_and_quiet_intervals():
    rate = camera.RTSPCameraWorker._rate
    assert rate([1, 2, 2, 2, 3, 3, 3], 4) == 2
    assert rate([1, 2, 2, 2, 3, 3, 3], 5) == 1
    assert rate([1, 2, 2, 2, 3, 3, 3], 6) == 0
    assert rate([1, 4], 5) == .3
    assert rate([1, 1.001, 1.002], 1.003) == 2


def test_tied_arrivals_keep_previous_photo_history():
    main = worker()
    for now in (10, 10.1, 10.1):
        with patch.object(time, 'monotonic', return_value=now):
            main._publish_frame(image())
    assert [f.sequence for f in main.photo_buffer.snapshot()] == [1, 3]


def test_rtsp_backlog_drains_late_burst_and_accepts_current_frame(monkeypatch):
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'max_frame_age_seconds', 1)
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'camera_read_timeout_ms', 5000)
    capture = Mock()
    capture.get.side_effect = [0, 33, 66, 1000, 1250, 2000, 4000]
    clock = camera._RTSPBacklog()
    assert clock.check(capture, 10, 5) == 'publish'
    assert clock.check(capture, 10.033, 33) == 'publish'
    assert clock.check(capture, 11.3, 1267) == 'skip'
    assert clock.check(capture, 11.32, 20) == 'skip'
    assert clock.check(capture, 11.34, 20) == 'publish'
    assert clock.check(capture, 12, 660) == 'publish'
    # A real gap in the source timeline isn't a backlog.
    assert clock.check(capture, 14, 2000) == 'publish'


def test_rtsp_timeout_and_persistent_backlog_reconnect(monkeypatch):
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'max_frame_age_seconds', 1)
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'camera_read_timeout_ms', 5000)
    capture = Mock()
    capture.get.side_effect = [100, 133, 166]
    clock = camera._RTSPBacklog()
    assert clock.check(capture, 10, 10) == 'publish'
    assert clock.check(capture, 12, 2000) == 'skip'
    assert clock.check(capture, 12.4, 400) == 'reconnect'
    assert camera._RTSPBacklog().check(capture, 18, 5020) == 'reconnect'


def test_missing_stream_clock_does_not_force_reconnect():
    clock = camera._RTSPBacklog()
    capture = Mock()
    capture.get.side_effect = [None, float('nan'), 0, 0, 0]
    assert all(clock.check(capture, 10 + i, 100) == 'publish' for i in range(5))


def test_successful_but_timed_out_decode_never_reaches_ai_or_preview(monkeypatch):
    reader = worker()
    manager = camera.IPCameraManager()
    manager.workers['main'] = reader
    first, recovered = Mock(), Mock()
    first.get.return_value = recovered.get.return_value = 30
    elapsed = [0.]
    monkeypatch.setattr(camera, 'perf_counter', lambda: elapsed[0])
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'camera_read_timeout_ms', 5000)
    monkeypatch.setattr(reader, '_open_capture', Mock(side_effect=[first, recovered]))
    published = []
    publish = reader._publish_frame

    def record(frame):
        published.append(int(frame[0, 0, 0]))
        publish(frame)

    def delayed():
        elapsed[0] += 5.025
        return True, image(10)

    def finish():
        stats = reader.metrics()
        assert stats['lag_reconnects'] == stats['skipped_backlog_frames'] == 1
        assert stats['decoded_frames'] == 2
        assert manager.paired_ai_frames()[0][0].min() == 20
        reader.request_stop()
        return False, None

    def retry(_delay):
        first.release.assert_called_once()
        assert reader.get_frame() is None
        assert manager.paired_ai_frames() == []
        assert reader.get_preview_frame()[0] is None

    monkeypatch.setattr(reader, '_publish_frame', record)
    first.read.side_effect = delayed
    reads = iter([lambda: (True, image(20)), finish])
    recovered.read.side_effect = lambda: next(reads)()
    monkeypatch.setattr(reader.stop_event, 'wait', retry)
    reader._run()
    assert published == [20]
    recovered.release.assert_called_once()


def test_input_stall_does_not_report_a_new_completion_or_clear_valid_history(monkeypatch):
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'camera_stale_seconds', 10)
    monkeypatch.setitem(camera.PERFORMANCE_CONFIG, 'max_frame_age_seconds', 1)
    manager = camera.IPCameraManager()
    main = manager.workers['main'] = worker()
    with patch.object(time, 'monotonic', return_value=10):
        main._publish_frame(image())
        info = manager.paired_ai_frames()[0][3]
        manager.finish_analysis(info, 'No motorcycle', lambda: None)
    with patch.object(time, 'monotonic', return_value=12):
        stats = manager.metrics()['cameras']['main']
        assert stats['state'] == 'stalled' and stats['ai_state'] == 'input_stalled'
        assert not manager.paired_ai_frames()
        main._publish_frame(image())
        stats = manager.metrics()['cameras']['main']
        assert stats['state'] == 'online' and stats['ai_state'] == 'running'
        assert stats['generation'] == info['generation'] and stats['completed_frames'] == 1


def test_invalid_decode_releases_before_backoff_and_recovers(monkeypatch):
    reader = worker()
    first, second = Mock(), Mock()
    first.read.return_value = (True, np.empty((0, 0, 3), dtype=np.uint8))
    first.get.return_value = second.get.return_value = 25
    observed = []

    def stop_after_valid_frame():
        observed.append(reader.metrics())
        reader.request_stop()
        return False, None

    calls = iter([lambda: (True, image()), stop_after_valid_frame])
    second.read.side_effect = lambda: next(calls)()
    monkeypatch.setattr(reader, '_open_capture', Mock(side_effect=[first, second]))

    def backoff(_delay):
        first.release.assert_called_once()
        observed.append(reader.metrics())

    monkeypatch.setattr(reader.stop_event, 'wait', backoff)
    reader._run()
    failure, success = observed
    assert failure['state'] == 'invalid' and failure['decode_failures'] == 1
    assert not failure['online'] and failure['last_decoded_at'] is None
    assert success['state'] == 'online' and success['reconnect_count'] == 1
    assert success['configured_capture_fps'] == 25
    second.release.assert_called_once()


def test_completion_rate_percentiles_and_failure_have_independent_camera_status():
    manager = camera.IPCameraManager()
    main = worker()
    manager.workers['main'] = main
    for seq, captured, done, latency in [(1, 10, 10.5, 500), (2, 10.25, 11, 750), (3, 10.5, 11.5, 1000)]:
        with patch.object(time, 'monotonic', return_value=captured):
            main._publish_frame(image())
        info = dict(camera_id='main', sequence=seq, generation=main.generation, captured_at=captured)
        with patch.object(time, 'monotonic', return_value=done):
            manager.finish_analysis(info, 'OK', lambda: None, inference_ms=latency, frame_age_ms=10 * seq)
    with patch.object(time, 'monotonic', return_value=11.5):
        feed = manager.inference_status()['main']
        assert feed['completed_fps'] == 2 and feed['source_fps'] == 4
        assert feed['inference_median_ms'] == 750 and feed['inference_p95_ms'] == 1000
        assert feed['frame_age_p95_ms'] == 30
        assert manager.metrics()['cameras']['main']['ai_state'] == 'running'
        manager.analysis_failed(dict(info, sequence=4))
        status = manager.metrics()['cameras']['main']
        assert status['online'] and status['ai_state'] == 'failed'
        assert manager.inference_status() == {}


def test_main_plate_source_only_for_single_camera_or_genuine_outage():
    manager = camera.IPCameraManager()
    main = worker()
    manager.workers['main'] = main

    def capture():
        main.next_ai_submit = 0
        main._publish_frame(image())
        info = manager.paired_ai_frames()[0][3]
        tokens = {k: info[k] for k in ('camera_id', 'generation', 'plate_camera_id', 'plate_generation')}
        return info['main_plate_source'], tokens

    single, source = capture()
    assert single and manager.main_plate_source_is_current('p', **source)
    plate = manager.workers['plate'] = worker('plate', 'plate')
    assert capture()[0]
    plate._publish_frame(image(10))
    fallback, bound = capture()
    assert not fallback and not manager.main_plate_source_is_current('p', **bound)
    plate._disconnect()
    assert manager.main_plate_source_is_current('p', **bound)
    fallback, during = capture()
    assert fallback
    plate._publish_frame(image(20))
    assert manager.main_plate_source_is_current('p', **during)
    assert not manager.main_plate_source_is_current('p', **bound)
    fallback, restored = capture()
    assert not fallback and manager.paired_source_is_current('p', **restored)
    main._disconnect()
    main._publish_frame(image(50))
    assert not manager.main_plate_source_is_current('p', **during)


@pytest.mark.parametrize('change', ['disconnect', 'replacement', 'direction', 'duplicate', 'main'])
def test_delayed_plate_window_is_bound_to_both_generations(change):
    manager = camera.IPCameraManager()
    main, plate = worker(), worker('plate', 'plate')
    manager.workers.update(main=main, plate=plate)
    plate._publish_frame(image(10))
    main._publish_frame(image())
    info = manager.paired_ai_frames()[0][3]
    tokens = {k: info[k] for k in ('camera_id', 'generation', 'plate_camera_id', 'plate_generation')}
    assert manager.paired_source_is_current('p', **tokens)
    snapshots = manager.triggered_plate_frames('p', 0, time.monotonic(), **tokens)
    snapshots[0][:] = 0
    assert plate.plate_history[0][1].min() == 10
    if change == 'disconnect':
        plate._disconnect()
        assert not plate.plate_history
        plate._publish_frame(image(30))
    elif change == 'replacement':
        manager.workers['plate'] = worker('plate', 'plate')
        assert not manager.main_plate_source_is_current('p', **tokens)
        manager.workers['plate']._publish_frame(image(40))
    elif change == 'direction':
        main.camera['direction'] = 'westbound'
    elif change == 'duplicate':
        manager.workers['other'] = worker('other', 'plate')
    else:
        main._disconnect()
        main._publish_frame(image())
    assert not manager.paired_source_is_current('p', **tokens)
    assert not manager.main_plate_source_is_current('p', **tokens)
    assert manager.triggered_plate_frames('p', 0, time.monotonic(), **tokens) == []


def test_encoder_recovers_and_preview_clients_release_without_more_frames(monkeypatch):
    reader = worker()
    encode = cv2.imencode
    calls = []

    def fail_once(*args):
        calls.append(1)
        return (False, None) if len(calls) == 1 else encode(*args)

    monkeypatch.setattr(cv2, 'imencode', fail_once)
    reader._publish_frame(image())
    reader.render_thread = Thread(target=reader._render_previews, daemon=True)
    reader.render_thread.start()
    client = reader.mjpeg_frames()
    try:
        jpg, serial = reader.wait_for_preview(None, 3)
        assert jpg and reader.metrics()['preview_failures'] == 1
        assert reader.metrics()['jpeg_encode_ms'] is not None
        assert reader.metrics()['preview_width'] == 64
        first = next(client)
        assert first.startswith(b'--frame\r\n') and first.endswith(jpg + b'\r\n--frame\r\n')
        assert b'Content-Length: %d\r\n' % len(jpg) in first
        assert reader.metrics()['preview_clients'] == 1
        assert reader.wait_for_preview(serial, .1)[0] is None
        assert len(calls) == 2
        reader._publish_frame(image(30))
        assert reader.wait_for_preview(serial, 3)[0]
        second = next(client)
        assert second.startswith(b'Content-Type: image/jpeg') and second.endswith(b'\r\n--frame\r\n')
        assert (first + second).count(b'--frame\r\n') == 3
        assert reader.metrics()['delivered_fps'] > 0
        reader.stop()
        assert list(client) == []
        assert not reader.render_thread.is_alive()
    finally:
        client.close()
        reader.stop()
    assert reader.metrics()['preview_clients'] == 0


def test_substream_can_arrive_first_without_marking_main_online(monkeypatch):
    reader = worker(role='plate', rtsp_path='Streaming/Channels/101')
    capture = Mock()
    waiting = Event()

    def second_read():
        waiting.set()
        reader.stop_event.wait(3)
        return False, None

    reads = iter([lambda: (True, image(190, 48)), second_read])
    capture.read.side_effect = lambda: next(reads)()
    monkeypatch.setattr(reader, '_open_capture', lambda url: capture)
    reader.preview_thread = Thread(target=reader._run_preview, daemon=True)
    reader.render_thread = Thread(target=reader._render_previews, daemon=True)
    reader.preview_thread.start()
    reader.render_thread.start()
    try:
        assert waiting.wait(2)
        assert not reader.status()['online']
        assert reader.wait_for_preview(None, .1)[0] is None
        reader._publish_frame(image(20, 64))
        assert reader.wait_for_preview(None, 2)[0]
        frame, _ = reader.get_preview_frame()
        np.testing.assert_array_equal(frame, image(190, 48))
    finally:
        reader.stop()
    capture.release.assert_called_once()
