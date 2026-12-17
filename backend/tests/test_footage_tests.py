"""Exercise admin uploads with real video, private storage and an isolated SQL database."""
import io
import subprocess
from fractions import Fraction
from pathlib import Path
from queue import Queue
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import av
import cv2
import imageio_ffmpeg
import numpy as np
import pytest
from sqlalchemy import create_engine, text

import app as system
from modules.motorcycle_detector import MotorcycleDetector
from modules.frame_analysis import analyze_frame
from modules.rider_pipeline import RiderPipeline


ROOT = Path(__file__).resolve().parents[2]
API = '/api/footage-tests'
TOKEN = {'X-CSRF-Token': 'test-token'}


def test_footage_resources_require_an_admin_session():
    client = system.app.test_client()
    for url in (API, API + '/replay', API + '/' + 'a' * 32 + '/stream',
                API + '/' + 'a' * 32, API + '/' + 'a' * 32 + '/media/preview.jpg'):
        assert client.get(url).status_code == 401
    for url in ('/replay/start', '/replay/video', '/replay/sync'):
        assert client.post(API + url).status_code == 401
    with client.session_transaction() as session:
        session.update(admin_logged_in=True, admin_role='viewer')
    assert client.get(API).status_code == 403


class TestHelmet:
    __test__ = False
    model = True
    error = None

    def process_frame(self, frame):
        x = int(frame[0, 0, 0])
        return {'detections': [{'bbox': [140+x, 165, 175+x, 200], 'confidence': .92,
                               'class_name': 'no_helmet', 'is_violation': True}]}


def detectors():
    with patch.object(MotorcycleDetector, '_load_model'):
        gate = MotorcycleDetector()
    gate.model, gate.error = True, None
    gate.config = dict(gate.config, virtual_line_enabled=False)
    def bikes(frame):
        x = int(frame[0, 0, 0])
        return [{'bbox': [100+x, 250, 210+x, 380], 'class_name': 'motorcycle', 'confidence': .95}]
    gate.detect_motorcycles = bikes
    return TestHelmet(), gate


@pytest.fixture
def rig(tmp_path, monkeypatch):
    from modules.footage import FootageService
    engine = create_engine('sqlite:///' + (tmp_path / 'tests.db').as_posix())
    schema = (ROOT / 'database/schema.sql').read_text().split('-- Footage tests\n')[-1]
    with engine.begin() as conn:
        for statement in schema.split(';'):
            if statement.strip():
                conn.execute(text(statement))
    service = FootageService(engine, tmp_path / 'runs', detector_factory=detectors)
    monkeypatch.setitem(system.PLATE_DETECTION_CONFIG, 'enabled', True)
    service.test_reader = Mock()
    service.test_reader.recognize_best_frame.return_value = dict(
        regions_found=1, plate_crop=np.full((35, 90, 3), 180, np.uint8),
        is_valid=True, plate_number='529VXI', confidence=.8)
    monkeypatch.setattr('modules.footage_player.get_recognizer', lambda: service.test_reader)
    monkeypatch.setitem(system.app.extensions, 'footage_tests', service)
    monkeypatch.setattr('modules.storage_settings.get_setting', lambda key, default: default)
    client = system.app.test_client()
    with client.session_transaction() as session:
        session.update(admin_logged_in=True, admin_role='admin', csrf_token='test-token')
    yield client, service
    service.shutdown()
    engine.dispose()


def recording(path, moving=True):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 12, (640, 480))
    texture = np.random.default_rng(8).integers(0, 256, (130, 110, 1), dtype=np.uint8)
    for i in range(30):
        x = i * 7 if moving else 0
        frame = np.full((480, 640, 3), x, np.uint8)
        frame[250:380, 100+x:210+x] = texture
        frame[165:200, 140+x:175+x] = texture[:35, :35]
        writer.write(frame)
    writer.release()
    return path.read_bytes()


def upload(client, content, name='road.avi'):
    return client.post(API, headers=TOKEN, data={'video': (io.BytesIO(content), name)})


def finished(client, key):
    end = time.monotonic() + 45
    while time.monotonic() < end:
        run = client.get(f'{API}/{key}').get_json()['data']
        if run['status'] in ('completed', 'failed', 'cancelled', 'interrupted'):
            return run
        time.sleep(.06)
    pytest.fail(f'Footage worker timed out in {run["status"]}: {run["message"]}')


def test_upload_selects_a_sharper_frame_after_last_sample_without_an_extra_alert(rig, tmp_path, monkeypatch):
    from modules.footage_player import PERFORMANCE_CONFIG
    monkeypatch.setitem(PERFORMANCE_CONFIG, 'processing_fps', 4)
    client, service = rig
    path = tmp_path / 'short.avi'
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 25, (640, 480))
    texture = np.random.default_rng(8).integers(0, 256, (130, 110, 1), dtype=np.uint8)
    for i in range(6):
        x = i * 4
        frame = np.full((480, 640, 3), x, np.uint8)
        frame[250:380, 100+x:210+x] = texture
        frame[160:240, 125+x:190+x] = texture[:80, :65]
        if i != 3:
            crop = frame[165:200, 140+x:175+x]
            crop[:] = cv2.GaussianBlur(crop, (11, 11), 3)
        writer.write(frame)
    writer.release()
    key = upload(client, path.read_bytes(), path.name).get_json()['data']['id']
    run = finished(client, key)
    assert run['status'] == 'completed'
    assert run['progress']['analyzed'] == 1
    [alert] = run['alerts']
    assert alert['review_reason'] == 'Single photo'
    assert alert['evidence_seconds'] == pytest.approx(.12)
    best, original = alert['photos']
    assert best['image'] == alert['image'] and best['evidence_seconds'] == pytest.approx(.12)
    assert best['selected_for_clarity'] and original['original_detection']
    assert original['evidence_seconds'] == 0
    assert not best['context_only'] and not original['context_only']
    photos = [cv2.imread(str(service.folder(key) / p['image']), 0) for p in (best, original)]
    assert all(img is not None for img in photos)
    detail = [cv2.Laplacian(img[:, -100:], cv2.CV_64F).var() for img in photos]
    assert detail[0] > detail[1]


def test_upload_rejects_invalid_input_without_occupying_slot(rig, monkeypatch):
    client, service = rig
    assert client.post(API).status_code == 403
    assert upload(client, b'not a video').status_code == 422
    monkeypatch.setitem(system.app.config, 'FOOTAGE_MAX_BYTES', 100)
    assert upload(client, b'x' * 101).status_code == 413
    assert client.get(API).get_json()['data'] == []


def test_replay_preference_survives_restart_and_failed_replacement(rig, tmp_path, monkeypatch):
    from modules.footage import FootageService
    client, service = rig
    service.replay_default = tmp_path / 'road.mp4'
    url = API + '/replay'
    selection = lambda: client.get(url).get_json()['selection']
    assert not selection()['available']
    assert client.post(url + '/start', headers=TOKEN, json={'version':'default'}).status_code == 422
    original = recording(service.replay_default.with_suffix('.avi'))
    service.replay_default.write_bytes(original)
    assert selection()['name'] == 'road.mp4'
    for action in ('/video', '/start'):
        assert client.post(url + action).status_code == 403
    def choose(data, filename):
        return client.post(url + '/video', headers=TOKEN, data={'video': (io.BytesIO(data), filename)})
    assert choose(original, '../../my ride.avi').status_code == 200
    first = selection()
    assert first['name'] == 'my ride.avi' and first['version'] != 'default'
    restarted = FootageService(service.store.engine, service.root)
    assert restarted.replay_selection()['version'] == first['version']
    assert choose(b'broken', 'other.mp4').status_code == 422
    assert choose(b'bad', 'wrong.exe').status_code == 422
    assert client.post(url + '/start', headers=TOKEN, json={'version':'default'}).status_code == 409
    monkeypatch.setitem(system.app.config, 'FOOTAGE_MAX_BYTES', 30)
    assert choose(original, 'oversize.mp4').status_code == 413
    assert selection() == first and service.replay_default.read_bytes() == original
    assert client.post(url + '/video', headers=TOKEN, data={'default':'1'}).status_code == 200
    assert selection()['version'] == 'default'
    assert not list(service.root.glob('selection-*'))
    assert not service.store.read()


def test_replay_cancel_excludes_concurrent_changes_and_releases_slot(rig, tmp_path, monkeypatch):
    client, service = rig
    service.replay_default = tmp_path / 'source.avi'
    clip = recording(service.replay_default)
    def wait_for_stop(key, folder, stop, *args):
        from modules.footage_player import check_cancel
        stop.wait(5)
        check_cancel(stop)
    monkeypatch.setattr('modules.footage.run_live_replay', wait_for_stop)
    url = API + '/replay'
    def start():
        return client.post(url + '/start', headers=TOKEN, json={'version':'default'})
    first = start()
    assert first.status_code == 202
    key = first.get_json()['data']['id']
    assert client.get(url).get_json()['busy']
    assert start().status_code == 409
    assert client.post(url + '/video', headers=TOKEN, data={'default':'1'}).status_code == 409
    assert upload(client, clip).status_code == 409
    assert client.post(f'{API}/{key}/cancel', headers=TOKEN).status_code == 200
    assert finished(client, key)['status'] == 'cancelled'
    assert not client.get(url).get_json()['busy']
    assert not (service.folder(key) / 'recording').exists()
    assert client.get(f'{API}/{key}/stream').status_code == 404


def test_live_replay_one_pass_private_alert_and_review(rig, tmp_path, monkeypatch):
    from modules.live_replay import mediamtx_binary
    try:
        mediamtx_binary()
    except RuntimeError:
        pytest.skip('Install the local MediaMTX binary to run the loopback test')
    client, service = rig
    monkeypatch.setattr(system, 'deliver_reviews', lambda *a: pytest.fail('Live write attempted'))
    service.replay_default = tmp_path / 'recording.avi'
    recording(service.replay_default)
    result = client.post(API + '/replay/start', headers=TOKEN, json={'version':'default'})
    assert result.status_code == 202
    key = result.get_json()['data']['id']
    run = finished(client, key)
    assert run['status'] == 'completed', run
    assert run['progress']['replay'] and run['progress']['decoded'] == 30
    samples = client.get(f'{API}/{key}/media/samples.jsonl')
    assert samples.status_code == 200
    assert len(samples.data.splitlines()) == run['progress']['analyzed'] == run['progress']['runtime']['samples']
    samples.close()
    assert run['progress']['duration'] == 2.5
    assert len(run['alerts']) == 1
    assert run['alerts'][0]['plate_suggestion'] == '529VXI'
    assert client.get(f"{API}/{key}/media/{run['alerts'][0]['plate_image']}").status_code == 200
    service.test_reader.recognize_best_frame.assert_called_once()
    assert 0 <= run['alerts'][0]['evidence_seconds'] <= 2.5
    assert client.get(f'{API}/{key}/stream').status_code == 404
    assert service.replay_camera is None
    assert (service.folder(key) / 'review.mp4').is_file()
    assert not (service.folder(key) / 'recording').exists()


def choose_pair(client, tmp_path):
    url = API + '/replay/video'
    main = recording(tmp_path / 'front.avi')
    rear = tmp_path / 'rear.avi'
    video = cv2.VideoWriter(str(rear), cv2.VideoWriter_fourcc(*'MJPG'), 24, (320, 240))
    for i in range(72):
        video.write(np.full((240, 320, 3), (i * 3, 180, 20), np.uint8))
    video.release()
    for role, file in [('helmet', main), ('plate', rear.read_bytes())]:
        response = client.post(url, headers=TOKEN, data={'role': role, 'video': (io.BytesIO(file), role+'.avi')})
        assert response.status_code == 200
    pair = client.get(API + '/replay').get_json()['dual']
    return dict(mode='dual', version=pair['helmet']['version'], plate_version=pair['plate']['version'],
                helmet_time=.5, plate_time=1.25)


def test_dual_selection_timing_and_silent_sync_validation(rig, tmp_path):
    from modules.footage import FootageService
    from modules.replay_sync import alignment
    client, service = rig
    url = API + '/replay'
    single = service.replay_selection()
    pair = choose_pair(client, tmp_path)
    assert service.replay_selection() == single
    restarted = FootageService(service.store.engine, service.root)
    assert restarted.replay_selection('plate')['version'] == pair['plate_version']
    assert restarted.replay_selection('helmet')['version'] == pair['version']
    assert client.post(url+'/sync', json=pair).status_code == 403
    assert client.post(url+'/sync', headers=TOKEN, json=pair).status_code == 422
    for bad in (-1, 2.5, None, '2', False, float('nan'), float('inf')):
        assert client.post(url+'/start', headers=TOKEN, json=dict(pair, helmet_time=bad)).status_code == 422
    assert client.post(url+'/start', headers=TOKEN, json=dict(pair, plate_version='stale')).status_code == 409
    assert client.post(url+'/start', headers=TOKEN, json=dict(pair, plate_time=3)).status_code == 422
    assert alignment(3, 1, 8, 10) == dict(helmet_time=3, plate_time=1, helmet_start=2, plate_start=0, duration=6)
    assert service.active is None and not service.store.read()


def test_sound_sync_matches_a_known_delay_in_either_order(rig, tmp_path):
    client, _ = rig
    samples = np.random.default_rng(715).normal(size=8000*7)
    samples *= np.repeat(np.random.default_rng(99).uniform(.01, .65, 140), 400)
    url = API + '/replay'
    versions = {}
    for role, start in [('helmet', 0), ('plate', 10000)]:
        video = tmp_path / (role+'.mp4')
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'color=size=160x90:duration=5', '-f', 'f32le', '-ar', '8000', '-ac', '1',
                        '-i', 'pipe:0', '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(video)],
                       input=samples[start:start+40000].astype('float32').tobytes(), check=True)
        with video.open('rb') as file:
            response = client.post(url+'/video', headers=TOKEN, data={'role':role, 'video':(file,video.name)})
        versions[role] = response.get_json()['selection']['version']
    sync = client.post(url+'/sync', headers=TOKEN, json=dict(
        version=versions['helmet'], plate_version=versions['plate']))
    assert sync.status_code == 200, sync.get_json()
    timing = sync.get_json()['timing']
    assert timing['helmet_start'] == pytest.approx(1.25, abs=.02)
    assert timing['plate_start'] == 0
    from modules.replay_sync import match_sound
    reverse = match_sound(tmp_path/'plate.mp4', tmp_path/'helmet.mp4')
    assert reverse['plate_time'] - reverse['helmet_time'] == pytest.approx(1.25, abs=.02)


def test_auto_sync_rejects_unrelated_audio_and_silence(monkeypatch):
    from modules import replay_sync
    samples = np.random.default_rng(7).normal(size=(2, 32000))
    monkeypatch.setattr(replay_sync, '_sound', lambda i: samples[i])
    with pytest.raises(replay_sync.InvalidVideo):
        replay_sync.match_sound(0, 1)
    samples.fill(0)
    with pytest.raises(replay_sync.InvalidVideo):
        replay_sync.match_sound(0, 1)


def test_dual_rtsp_plays_common_interval_and_reads_only_plate_camera(rig, tmp_path, monkeypatch):
    from modules.live_replay import mediamtx_binary, ReplayCamera
    try:
        mediamtx_binary()
    except RuntimeError:
        pytest.skip('Install the local MediaMTX binary to run the loopback test')
    client, service = rig
    monkeypatch.setattr(system, 'deliver_reviews', lambda *a: pytest.fail('Live write attempted'))
    original = ReplayCamera._open_capture
    def delayed(url):
        if '-plate' in url:
            # Two offline cameras can serialize their opens longer than
            # MediaMTX's default ten-second publisher read timeout.
            time.sleep(10.5)
        return original(url)
    monkeypatch.setattr(ReplayCamera, '_open_capture', staticmethod(delayed))
    pair = choose_pair(client, tmp_path)
    result = client.post(API + '/replay/start', headers=TOKEN, json=pair)
    assert result.status_code == 202, result.get_json()
    key = result.get_json()['data']['id']
    end = time.monotonic() + 28
    while service.replay_plate is None and service.active and time.monotonic() < end:
        time.sleep(.02)
    if service.replay_plate is not None:
        for role in ('helmet', 'plate'):
            stream = client.get(f'{API}/{key}/stream?camera={role}', buffered=False)
            assert stream.status_code == 200 and b'image/jpeg' in next(iter(stream.response))
            stream.close()
    run = finished(client, key)
    assert run['status'] == 'completed', run
    p = run['progress']
    assert p['dual'] and p['plate_name'] == 'plate.avi'
    assert p['duration'] == 2.25 and p['decoded'] == p['plate_decoded'] == 27
    assert p['plate_start'] == .75 and p['helmet_start'] == 0
    assert p['plate_crops'] == 1 and run['alerts'][0]['plate_suggestion'] == '529VXI'
    frames = service.test_reader.recognize_best_frame.call_args.args[0]
    assert frames and all(frame.shape[:2] == (240, 320) for frame in frames)
    assert service.test_reader.recognize_best_frame.call_args.kwargs == dict(save_image_file=False)
    folder = service.folder(key)
    with av.open(str(folder / 'review.mp4')) as review:
        images = list(review.decode(video=0))
        assert len(images) == 27 and images[0].width == 960
        # The right view starts .75 seconds into the 24 fps source.
        assert 47 <= images[0].to_ndarray(format='bgr24')[225, 770, 0] <= 62
    assert not any((folder / name).exists() for name in ('plate-source','plate-recording','source','recording'))
    assert service.replay_camera is service.replay_plate is None
    assert client.get(f'{API}/{key}/stream?camera=plate').status_code == 404


def test_overlapping_test_riders_cannot_receive_the_same_plate(rig, tmp_path):
    from modules.replay_plates import ReplayPlates
    _, service = rig
    camera = Mock(captured_at=10)
    camera.complete.is_set.return_value = True
    camera.get_plate_frames_between.return_value = []
    paired = ReplayPlates(camera, Event())
    try:
        evidence = SimpleNamespace(camera_info={'captured_at':1.0})
        for number in (1, 2):
            paired.trigger(evidence, {'motorcycle_match':{'matched_motorcycle':{'_track_id':number}}},
                           f'{number}.jpg', number)
        assert all(window.ambiguous for window in paired.windows)
        assert paired.finish('run', tmp_path, service.store) == 0
        assert not list(tmp_path.glob('*.jpg'))
    finally:
        paired.close()


def test_cancel_dual_replay_preserves_both_choices_and_cleans_copies(rig, tmp_path, monkeypatch):
    from modules.footage_player import check_cancel
    client, service = rig
    def pause_preparation(source, target, stop, *args, **kwargs):
        stop.wait(5)
        check_cancel(stop)
    monkeypatch.setattr('modules.live_replay.mediamtx_binary', lambda: 'unused-in-cancellation')
    monkeypatch.setattr('modules.live_replay.prepare', pause_preparation)
    pair = choose_pair(client, tmp_path)
    key = client.post(API+'/replay/start', headers=TOKEN, json=pair).get_json()['data']['id']
    assert client.post(API+'/replay/sync', headers=TOKEN, json=pair).status_code == 409
    assert client.post(f'{API}/{key}/cancel', headers=TOKEN).status_code == 200
    assert finished(client, key)['status'] == 'cancelled'
    assert service.replay_selection('helmet')['version'] == pair['version']
    assert service.replay_selection('plate')['version'] == pair['plate_version']
    assert not any(service.folder(key).iterdir())


@pytest.mark.parametrize('moving, alerts', [(True, 1), (False, 0)])
def test_camera_simulation_publishes_private_seekable_review(rig, tmp_path, moving, alerts):
    client, service = rig
    clip = recording(tmp_path / 'input.avi', moving)
    result = upload(client, clip)
    assert result.status_code == 202, result.get_json()
    key = result.get_json()['data']['id']
    assert upload(client, clip).status_code == 409
    run = finished(client, key)
    assert run['status'] == 'completed', run
    assert run['progress']['decoded'] == 30
    assert 0 < run['progress']['analyzed'] < 30
    assert len(run['alerts']) == alerts
    assert service.test_reader.recognize_best_frame.call_count == alerts
    assert not (service.root / key / 'source').exists()
    if moving:
        alert, = client.get(f'{API}/{key}').get_json()['data']['alerts']
        assert alert['plate_suggestion'] == '529VXI' and alert['ocr_confidence'] == .8
        args, kwargs = service.test_reader.recognize_best_frame.call_args
        assert kwargs == {'save_image_file': False} and 1 <= len(args[0]) <= 3
        assert all(view.shape[1] < 200 for view in args[0])
        media = f"{API}/{key}/media/{alert['plate_image']}"
        assert client.get(media).data.startswith(b'\xff\xd8')
        assert system.app.test_client().get(media).status_code == 401
        assert client.get(media.replace(key, 'b'*32)).status_code == 404
        photo = client.get(f'{API}/{key}/media/' + run['alerts'][0]['image'])
        assert photo.data.startswith(b'\xff\xd8')
        assert run['alerts'][0]['evidence_seconds'] <= run['alerts'][0]['confirmed_seconds']
    segment = client.get(f'{API}/{key}/media/review.mp4', headers={'Range': 'bytes=0-31'})
    assert segment.status_code == 206 and len(segment.data) == 32
    segment.close()
    assert client.get(f'{API}/{key}/media/source').status_code == 404
    assert client.delete(f'{API}/{key}', headers=TOKEN).status_code == 200
    assert client.get(f'{API}/{key}').status_code == 404
    assert not (service.root / key).exists()


@pytest.mark.parametrize('broken', [False, True])
def test_unreadable_plate_keeps_private_helmet_review(rig, tmp_path, broken):
    client, service = rig
    reader = service.test_reader.recognize_best_frame
    if broken:
        reader.side_effect = RuntimeError('OCR timed out')
    else:
        reader.return_value.update(is_valid=False, confidence=0., plate_number=None)
    key = upload(client, recording(tmp_path / 'unreadable.avi')).get_json()['data']['id']
    run = finished(client, key)
    assert run['status'] == 'completed'
    alert, = run['alerts']
    assert alert['plate_suggestion'] is None and bool(alert['plate_image']) != broken
    assert client.get(f"{API}/{key}/media/{alert['image']}").status_code == 200


def test_cancellation_and_restart_cleanup(rig, tmp_path):
    client, service = rig
    key = upload(client, recording(tmp_path / 'input.avi')).get_json()['data']['id']
    assert client.post(f'{API}/{key}/cancel', headers=TOKEN).status_code == 200
    assert finished(client, key)['status'] == 'cancelled'
    assert not (service.root / key / 'source').exists()
    from uuid import uuid4
    interrupted = uuid4().hex
    service.store.reserve(interrupted, 'interrupted.mp4')
    path = service.root / interrupted
    path.mkdir()
    (path / 'source').write_bytes(b'unfinished')
    service.recover()
    assert client.get(f'{API}/{interrupted}').get_json()['data']['status'] == 'interrupted'
    assert not (path / 'source').exists()
    with service.store.engine.begin() as conn:
        conn.execute(text('UPDATE footage_tests SET finished_at=1 WHERE id=:id'), {'id': key})
    service.purge()
    assert client.get(f'{API}/{key}').status_code == 404


def test_second_server_startup_leaves_an_active_job_with_its_worker(rig, tmp_path):
    from modules.footage import FootageService
    client, service = rig
    enter, resume = Event(), Event()

    def loading_models():
        enter.set()
        resume.wait(10)
        return detectors()

    service.factory = loading_models
    key = upload(client, recording(tmp_path / 'active.avi')).get_json()['data']['id']
    assert enter.wait(3)
    peer = FootageService(service.store.engine, service.root)
    try:
        peer.recover()
        assert peer.store.read(key)['status'] == 'preparing'
        assert (peer.root / key / 'source').is_file()
    finally:
        resume.set()
    assert finished(client, key)['status'] == 'completed'


def test_truncated_recording_cannot_publish_a_partial_review(rig, tmp_path):
    client, service = rig
    clip = recording(tmp_path / 'truncated.avi')
    result = upload(client, clip[:len(clip) * 2 // 3])
    assert result.status_code == 202
    key = result.get_json()['data']['id']
    assert finished(client, key)['status'] == 'failed'
    assert not (service.root / key / 'source').exists()
    assert client.get(f'{API}/{key}/media/review.mp4').status_code == 404


def test_tracked_preview_moves_before_the_first_helmet_result(rig, tmp_path):
    client, service = rig
    checking, release = Event(), Event()
    def blocked_helmet():
        helmet, gate = detectors()
        process = helmet.process_frame
        def check(frame):
            checking.set()
            release.wait(5)
            return process(frame)
        helmet.process_frame = check
        return helmet, gate
    service.factory = blocked_helmet
    key = upload(client, recording(tmp_path / 'early.avi')).get_json()['data']['id']
    try:
        assert checking.wait(3)
        deadline = time.monotonic() + 1.2
        positions = set()
        while time.monotonic() < deadline and len(positions) < 2:
            response = client.get(f'{API}/{key}/media/analysis.jpg')
            if response.status_code == 200:
                frame = cv2.imdecode(np.frombuffer(response.data, np.uint8), cv2.IMREAD_COLOR)
                x = int(frame[0, 0, 0])
                edge = frame[310, 100+x-3:100+x+4].astype(int)
                if (edge[:, 0] - edge[:, 2]).max() > 85:
                    positions.add(x)
            time.sleep(.02)
        assert len(positions) >= 2
        original = client.get(f'{API}/{key}/media/preview.jpg')
        frame = cv2.imdecode(np.frombuffer(original.data, np.uint8), cv2.IMREAD_COLOR)
        assert np.max(np.abs(frame[:, :, 0].astype(int) - frame[:, :, 2])) < 15
        assert client.get(f'{API}/{key}').get_json()['data']['progress']['analyzed'] == 0
    finally:
        release.set()
    assert finished(client, key)['status'] == 'completed'


def test_slow_detector_finishes_all_samples_without_extending_playback(rig, tmp_path):
    client, service = rig
    def slow_models():
        helmet, gate = detectors()
        fast = helmet.process_frame
        def slow(frame):
            time.sleep(.55)
            return fast(frame)
        helmet.process_frame = slow
        return helmet, gate
    service.factory = slow_models
    key = upload(client, recording(tmp_path / 'slow.avi')).get_json()['data']['id']
    run = finished(client, key)
    assert run['status'] == 'completed' and run['progress']['skipped'] == 0
    assert run['progress']['analyzed'] + run['progress']['skipped'] == 10
    with av.open(str(service.root / key / 'review.mp4')) as clip:
        frames = list(clip.decode(video=0))
    times = [frame.time for frame in frames]
    assert len(times) == 30 and times[-1] == pytest.approx(29/12, abs=.005)
    for index in (1, 2):
        # The detector is still on sample one during these two source frames.
        image = frames[index].to_ndarray(format='bgr24')
        x = index * 7
        bike = image[310, 100+x-2:100+x+3].astype(int)
        head = image[185, 140+x-2:140+x+3].astype(int)
        assert (bike[:, 0] - bike[:, 2]).max() > 85
        assert (head[:, 2] - head[:, 0]).max() > 85


def test_tracked_render_can_stall_without_stopping_raw_preview_or_inference(rig, tmp_path, monkeypatch):
    from modules.display_tracker import DisplayTimeline

    client, _ = rig
    entered, release = Event(), Event()
    advance = DisplayTimeline.advance

    def slow(self, *args):
        if not entered.is_set():
            entered.set()
            release.wait(5)
        return advance(self, *args)

    monkeypatch.setattr(DisplayTimeline, 'advance', slow)
    key = upload(client, recording(tmp_path / 'slow-render.avi')).get_json()['data']['id']
    try:
        assert entered.wait(3)
        deadline = time.monotonic() + 1.8
        while time.monotonic() < deadline:
            progress = client.get(f'{API}/{key}').get_json()['data']['progress']
            if progress['analyzed'] >= 2:
                break
            time.sleep(.02)
        response = client.get(f'{API}/{key}/media/preview.jpg')
        frame = cv2.imdecode(np.frombuffer(response.data, np.uint8), cv2.IMREAD_COLOR)
        assert frame[0, 0, 0] >= 14 and progress['analyzed'] >= 2
    finally:
        release.set()
    assert finished(client, key)['status'] == 'completed'


def test_variable_frame_rate_review_preserves_the_held_final_frame(rig, tmp_path):
    client, service = rig
    path = tmp_path / 'variable.mov'
    times_ms = [0, 40, 100, 160, 200, 285, 320, 405]
    end_ms = 1020
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('mjpeg', rate=25)
        stream.width, stream.height, stream.pix_fmt = 192, 128, 'yuvj420p'
        stream.codec_context.time_base = Fraction(1, 1000)
        for start, end in zip(times_ms, [*times_ms[1:], end_ms]):
            frame = av.VideoFrame.from_ndarray(np.zeros((128, 192, 3), np.uint8), format='bgr24')
            frame.pts, frame.time_base = start, Fraction(1, 1000)
            for packet in stream.encode(frame):
                packet.duration = end - start
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    key = upload(client, path.read_bytes(), path.name).get_json()['data']['id']
    assert finished(client, key)['status'] == 'completed'
    with av.open(str(service.root / key / 'review.mp4')) as clip:
        track = clip.streams.video[0]
        assert float(track.duration * track.time_base) == pytest.approx(end_ms / 1000, abs=.001)
        assert [f.time for f in clip.decode(track)] == pytest.approx([ms / 1000 for ms in times_ms], abs=.001)


@pytest.mark.parametrize('single_photo', [False, True])
def test_live_worker_selects_the_same_evidence_from_the_same_samples(rig, tmp_path, monkeypatch, single_photo):
    client, _ = rig
    samples = []
    if single_photo:
        original = TestHelmet.process_frame
        def first_view(self, frame):
            return original(self, frame) if frame[0, 0, 0] < 5 else {'detections': []}
        monkeypatch.setattr(TestHelmet, 'process_frame', first_view)

    def record_sample(pair, helmet, pipeline):
        samples.append(pair)
        return analyze_frame(pair, helmet, pipeline)

    monkeypatch.setattr('modules.footage_player.analyze_frame', record_sample)
    key = upload(client, recording(tmp_path / 'moving.avi')).get_json()['data']['id']
    run = finished(client, key)
    helmet, gate = detectors()
    pending = Queue()
    found = []
    with patch.multiple(system, helmet_detector=helmet, motorcycle_detector=gate, pipeline=RiderPipeline(gate),
                        ip_camera_manager=None, ai_processing_queue=pending):
        for pair in samples:
            # Replay the captured sample while it is still fresh on the live clock.
            with patch.object(system, 'time', SimpleNamespace(monotonic=lambda: pair.camera_info['captured_at'])):
                system.analyze_pair(pair)
            while not pending.empty():
                evidence, head = pending.get_nowait()
                found.append((head['class_name'], head['confidence'], evidence.timestamp))
        with patch.object(system, 'time', SimpleNamespace(monotonic=lambda: samples[-1].timestamp + 5)):
            system.finish_idle_reviews(None)
        while not pending.empty():
            evidence, head = pending.get_nowait()
            found.append((head['class_name'], head['confidence'], evidence.timestamp))
    assert len(found) == 1
    assert run['alerts'][0]['review_reason'] == ('Single photo' if single_photo else 'Repeated detections')
    photos = run['alerts'][0]['photos']
    assert len({v['evidence_seconds'] for v in photos if not v['context_only']}) == (1 if single_photo else 3)
    if single_photo:
        assert len(photos) == 2 and photos[1]['context_only']
    for view in photos:
        assert client.get(f"{API}/{key}/media/{view['image']}").data.startswith(b'\xff\xd8')
    assert run['alerts'][0]['confirmed_seconds'] == pytest.approx(run['progress']['duration'])
    assert found == [(a['violation_type'], a['confidence'], a['evidence_seconds'])
                     for a in run['alerts']]


@pytest.mark.parametrize('failure', ['model', 'disk'])
def test_failure_cleans_source_and_releases_slot(rig, tmp_path, monkeypatch, failure):
    client, service = rig
    if failure == 'model':
        def unavailable():
            helmet, gate = detectors()
            gate.model = None
            return helmet, gate
        service.factory = unavailable
    else:
        def disk_full(*args):
            raise OSError('Disk full')
        monkeypatch.setattr('modules.footage_player.export_video', disk_full)
    key = upload(client, recording(tmp_path / 'failed.avi')).get_json()['data']['id']
    run = finished(client, key)
    assert run['status'] == 'failed'
    assert not (service.root / key / 'source').exists()
    assert client.get(f'{API}/{key}/media/review.mp4').status_code == 404
    assert client.delete(f'{API}/{key}', headers=TOKEN).status_code == 200


def test_open_media_handle_cannot_leave_a_partially_deleted_review(rig, tmp_path, monkeypatch):
    client, service = rig
    key = upload(client, recording(tmp_path / 'reading.avi', False)).get_json()['data']['id']
    assert finished(client, key)['status'] == 'completed'
    # Windows can keep a served MP4 open until another browser finishes seeking.
    with monkeypatch.context() as m:
        def in_use(key):
            raise PermissionError('Open media handle')
        m.setattr(service, '_remove_files', in_use)
        assert client.delete(f'{API}/{key}', headers=TOKEN).status_code == 200
        assert client.get(f'{API}/{key}/media/review.mp4').status_code == 404
        assert client.get(API).get_json()['data'] == []
    service.purge()
    assert not (service.root / key).exists()
