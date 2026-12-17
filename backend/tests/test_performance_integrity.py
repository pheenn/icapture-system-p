"""Clock, capacity and monitoring regressions using only in-memory feeds."""
from concurrent.futures import ThreadPoolExecutor
import queue
import time
from types import SimpleNamespace

import numpy as np
import pytest

import app
import config
from modules.frame_sync import FramePair, FrameSynchronizer, LatestFrames
from modules.ip_camera_manager import IPCameraManager, RTSPCameraWorker
from utils import performance


def test_stream_benchmark_uses_recordings_on_every_registry_refresh(monkeypatch):
    from benchmark_stream import recorded_cameras
    from modules import ip_camera_manager as cameras

    monkeypatch.setattr(cameras, 'execute_query', lambda *a, **kw: pytest.fail('Live registry lookup'))
    manager = IPCameraManager()
    started = []
    monkeypatch.setattr(manager, 'start', started.append)
    with recorded_cameras(cameras, ['bench-0', 'bench-1']):
        manager.start_active()
        manager.start_active()
    assert [row['rtsp_path'] for row in started] == ['bench-0', 'bench-1'] * 2
    assert all(row['ip_address'] == '127.0.0.1' for row in started)


def test_stream_benchmark_validates_complete_review_size(tmp_path):
    from benchmark_stream import ReviewStore

    store = ReviewStore(tmp_path)
    try:
        (tmp_path / 'primary.jpg').write_bytes(b'first')
        event = dict(rider_image_path='primary.jpg', violation_code='test', camera_id='bench-0',
                     evidence_size=11, rider_views=[SimpleNamespace(jpeg=b'first'), SimpleNamespace(jpeg=b'second')])
        assert store.save(event) == 1
        with pytest.raises(ValueError):
            store.save(dict(event, evidence_size=5))
        (tmp_path / 'primary.jpg').write_bytes(b'wrong')
        with pytest.raises(ValueError):
            store.save(event)
    finally:
        store.db.close()


def sample(camera, seq, generation=1, captured=None):
    return FramePair(np.zeros((2, 2, 3), np.uint8), None, time.time(), camera_info={
        'camera_id': camera, 'sequence': seq, 'generation': generation,
        'captured_at': time.monotonic() if captured is None else captured})


@pytest.mark.parametrize('stamp,reason', [
    (float('nan'), 'invalid_timestamp'), (float('inf'), 'invalid_timestamp'),
    (1e18, 'invalid_timestamp'), (0, 'stale')])
def test_live_clock_invalid_or_stale_never_enters_tracking(monkeypatch, stamp, reason):
    q = LatestFrames()
    pair = sample('road', 7, captured=stamp)
    q.put_nowait(pair)
    monkeypatch.setattr(app, 'frame_queue', q)
    monkeypatch.setattr(app, 'detection_error', lambda: None)
    monkeypatch.setattr(app, 'analyze_frame', lambda *_: pytest.fail('Attempted inference'))
    assert app.analyze_pair(q.get_nowait(), buffered=True) is False
    assert q.metrics()['drop_reasons'] == {reason: 1}


def test_bounded_concurrent_history_and_round_robin():
    q = LatestFrames(maxsize=4, history_size=2)
    def write(camera):
        for i in range(100):
            q.put_nowait(sample(camera, i))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, 'ABCD'))
    with pytest.raises(queue.Full):
        q.put_nowait(sample('E', 1))
    stats = q.metrics()
    assert stats['queued'] == stats['peak'] == stats['capacity'] == 8
    assert stats['drop_reasons'] == {'overflow': 392, 'capacity': 1}
    assert stats['received'] == 400
    for sequence in (98, 99):
        rows = [q.get_nowait().camera_info for _ in range(4)]
        assert {r['camera_id'] for r in rows} == set('ABCD')
        assert {r['sequence'] for r in rows} == {sequence}


def test_old_generation_cannot_evict_new_capture():
    q = LatestFrames()
    q.put_nowait(sample('a', 1, generation=4))
    q.put_nowait(sample('a', 100, generation=3))
    assert q.get_nowait().camera_info['generation'] == 4
    assert q.metrics()['drop_reasons'] == {'generation': 1}


def test_legacy_pairing_uses_nearest_monotonic_time_and_original_image():
    sync = FrameSynchronizer()
    t = time.monotonic() - .1
    for i, dt in enumerate((-.05, -.01, .04)):
        sync.add_frame(np.full((3, 3), i), 'plate', timestamp=1e6 + i, captured_at=t + dt)
    sync.add_frame(np.ones((3, 3)), 'wide_angle', timestamp=1234, captured_at=t, sequence=9)
    pair = sync.get_synchronized_pair()
    assert pair.is_synchronized and np.all(pair.plate_frame == 1)
    assert pair.timestamp == 1234 and pair.camera_info == {'sequence': 9, 'captured_at': t}
    assert sync.get_synchronized_pair() is None


def test_percentiles_are_bounded_and_isolated(monkeypatch):
    from collections import OrderedDict
    monkeypatch.setattr(performance, '_samples', OrderedDict())
    monkeypatch.setattr(performance, '_counts', OrderedDict())
    for i in range(300):
        performance.observe('wait', i, 'a')
    performance.observe('wait', float('nan'), 'a')
    performance.increment('stale', 'b')
    assert performance.stage_metrics('a')['timings_ms']['wait'] == {
        'last': 299, 'median': 171.5, 'p95': 287, 'n': 256}
    assert performance.stage_metrics('b')['timings_ms'] == {}
    assert performance.stage_metrics()['counters'] == {'stale': 1}


@pytest.mark.parametrize('value', ['NaN', '-inf', '', 'bad'])
def test_bad_config_returns_default(monkeypatch, value):
    monkeypatch.setenv('BENCH_TEMP', value)
    assert config._bounded_env_number('BENCH_TEMP', 4, 1, 15) == 4
    assert config._image_size('BENCH_TEMP') == 640


def test_one_fresh_main_does_not_hide_second_camera_outage(monkeypatch):
    manager = IPCameraManager()
    for key in ('a', 'b'):
        worker = RTSPCameraWorker(dict(camera_id=key, camera_type='wide_angle', rtsp_path='live'))
        manager.workers[key] = worker
    manager.workers['a']._publish_frame(np.zeros((20, 20, 3), np.uint8))
    manager.update_detections('a', [], (20, 20), generation=manager.workers['a'].generation, sequence=1)
    detector = SimpleNamespace(model=True, error=None)
    for key, value in dict(ip_camera_manager=manager, processing_active=True,
                           helmet_detector=detector, motorcycle_detector=detector,
                           check_database_health=lambda: {'healthy': True}, last_save_error=False).items():
        monkeypatch.setattr(app, key, value)
    client = app.app.test_client()
    health = client.get('/api/health').get_json()
    assert health['status'] == 'degraded'
    assert 'offline' in health['detection']['message']
    assert health['camera']['cameras']['a']['online']
    assert not health['detection']['feeds']
    with client.session_transaction() as session:
        session['admin_logged_in'] = True
    health = client.get('/api/health').get_json()
    assert health['detection']['feeds']['a']['completed_fps'] == 0
    assert 'queue' in health['camera']['cameras']['a']


def test_experimental_crop_bounds_and_source_coordinates():
    from benchmark_experiments import crop_heads, head_region
    frame = np.zeros((200, 300, 3), np.uint8)
    bikes = [{'bbox': [90, 110, 150, 150]}]
    assert head_region(frame.shape, bikes) == (60, 30, 180, 158)
    assert head_region(frame.shape, bikes + [{'bbox': [245, 50, 300, 195]}]) == (60, 0, 300, 200)
    assert not crop_heads(frame, [], lambda _: pytest.fail('Empty crop reached the detector'))
    def heads(crop):
        assert crop.shape == (128, 120, 3)
        return [{'bbox': [1, 2, 12, 18]}, {'bbox': [80, 2, 100, 20]}]
    assert [h['bbox'] for h in crop_heads(frame, bikes, heads)] == [
        [61, 32, 72, 48], [140, 32, 160, 50]]


def test_agreement_requires_one_to_one_matching_and_aligned_samples():
    from benchmark_parity import agreement
    box = ['motorcycle', .9, [0, 0, 20, 20]]
    result = agreement([(1, [box, box])], [(1, [box])])
    assert result['matched'] == result['missing'] == 1
    assert result['frames_agreeing'] == 0
    with pytest.raises(ValueError):
        agreement([(1, [box])], [(2, [box])])
