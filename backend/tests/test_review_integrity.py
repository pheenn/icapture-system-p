"""No database, camera, classifier or persisted images are required."""
from queue import Queue
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import app as system
from modules import violation_logic
from modules.frame_sync import FramePair, LatestFrames
from modules.rider_pipeline import RiderPipeline
from modules.violation_logic import ConsecutiveFrameVerifier, DuplicationChecker
from utils.performance import stage_metrics


def review(bike=1, captured_at=100, **info):
    metadata = dict(camera_id='road', generation=3, sequence=1, pair_id='east',
                    captured_at=captured_at, location='Test', plate_camera_id='plate',
                    plate_generation=7)
    metadata.update(info)
    pair = FramePair(np.zeros((70, 80, 3), np.uint8), None, 1700000000, camera_info=metadata)
    head = dict(tracking_id=f'road:R{bike}', class_name='no_helmet', confidence=.95,
                bbox=[8, 10, 16, 24], motorcycle_match={
                    'matched_motorcycle': {'_track_id': bike, 'bbox': [2, 30, 52, 58]}})
    return pair, head


@pytest.fixture
def isolated(monkeypatch):
    db = Mock()
    db.log_violation.return_value = 41
    db.process_detection.return_value = {'should_log': True, 'violation_code': 'TEST-1'}
    capture = Mock()
    capture.return_value = dict(relative_path='test.jpg', file_size=32)
    manager = Mock()
    manager.paired_source_is_current.return_value = True
    values = dict(ai_processing_queue=Queue(), plate_queue=Queue(), frame_queue=LatestFrames(),
                  ip_camera_manager=manager, save_evidence_image=capture, plate_recognizer=Mock(),
                  violation_manager=db, last_save_error=False, _plate_windows=[],
                  ai_stop_event=Event(), ai_thread=None, logging_thread=None, capture_thread=None,
                  plate_thread=None, pipeline=None, processing_active=True,
                  start_maintenance_worker=Mock(), stop_maintenance_worker=Mock(),
                  get_database=Mock(side_effect=AssertionError('No external database access')))
    for key, value in values.items():
        monkeypatch.setattr(system, key, value)
    monkeypatch.setattr(system, 'observe', Mock())
    monkeypatch.setattr(system, 'increment', Mock())
    monkeypatch.setitem(system.PLATE_DETECTION_CONFIG, 'event_wait_timeout_seconds', 10.)
    monkeypatch.setitem(system.PLATE_DETECTION_CONFIG, 'post_detection_capture_seconds', 1.)
    return db


def test_preferred_photo_keeps_original_event_and_plate_timing(isolated):
    anchor, head = review()
    head['blur_warning'] = True
    preferred, observation = review(captured_at=100.12, sequence=4)
    preferred.timestamp += .12
    preferred.wide_frame[:] = 145
    head['preferred_view'] = (preferred, observation)
    assert system.save_pending(anchor, head) == 41
    row = isolated.log_violation.call_args.args[0]
    selected, original = row['rider_views']
    assert selected.timestamp == preferred.timestamp and original.timestamp == anchor.timestamp
    assert selected.jpeg != original.jpeg and selected.jpeg == system.save_evidence_image.call_args.args[0]
    assert system.save_evidence_image.call_args.kwargs['timestamp'].timestamp() == preferred.timestamp
    assert original.blur_warning and not row['head_blur_warning']
    assert row['violation_datetime'].timestamp() == anchor.timestamp
    assert isolated.process_detection.call_count == 1
    _, _, window = system.plate_queue.get_nowait()
    assert window['started'] == 100 and window['bike'] == 1


def test_plate_search_opens_at_first_observation_without_retiming_the_photo(isolated):
    pair, head = review(captured_at=105.)
    head['_plate_started_at'] = 100.
    assert system.save_pending(pair, head) == 41
    _, _, window = system.plate_queue.get_nowait()
    assert window['started'] == 100.
    assert pair.camera_info['captured_at'] == 105.
    row = isolated.log_violation.call_args.args[0]
    assert row['violation_datetime'].timestamp() == pair.timestamp


def test_retry_reuses_original_photo_and_idempotence_key(isolated):
    pair, head = review()
    pending = {}
    isolated.log_violation.side_effect = [None, 41]
    with pytest.raises(RuntimeError, match='pending row'):
        system.save_pending(pair, head, pending)
    assert system.plate_queue.empty()
    assert system.save_pending(pair, head, pending) == system.save_pending(pair, head, pending) == 41
    assert isolated.process_detection.call_count == system.save_evidence_image.call_count == 1
    first, retry = isolated.log_violation.call_args_list
    assert first == retry and first.args[0]['violation_code'] == 'TEST-1'
    jpeg, code = system.save_evidence_image.call_args.args
    assert jpeg.startswith(b'\xff\xd8') and code == 'TEST-1' and not pair.wide_frame.any()
    view, = first.args[0]['rider_views']
    assert view.jpeg == jpeg and view.timestamp == pair.timestamp
    assert not view.blur_warning and not view.context_only
    assert system.plate_queue.qsize() == 1 and not system.last_save_error
    system.ip_camera_manager.paired_source_is_current.assert_called_once_with(
        'east', camera_id='road', generation=3, plate_camera_id='plate', plate_generation=7)
    assert {call.args[0] for call in system.observe.call_args_list} == {
        'evidence', 'database', 'evidence_age_at_commit'}


def test_failed_save_is_bounded_and_observable(isolated, monkeypatch):
    isolated.log_violation.return_value = None
    monkeypatch.setattr(system.time, 'sleep', Mock())
    system.ai_processing_queue.put(review())
    system.processing_active = False
    system.logging_loop()
    assert isolated.log_violation.call_count == 3
    assert system.last_save_error and system.plate_queue.empty()
    assert system.ai_processing_queue.unfinished_tasks == 0
    system.increment.assert_any_call('save_failures', 'road')
    assert sum(c.args[0] == 'save_retries' for c in system.increment.call_args_list) == 2


@pytest.mark.parametrize('bike,second,expected', [(2, 105, 0), (1, 105, 2), (2, 115, 2)])
def test_ambiguous_windows_retain_reviews_and_distinguish_passengers(isolated, bike, second, expected):
    system.deliver_reviews([review(), review(bike, second)], None)
    for _ in range(2):
        system.save_pending(*system.ai_processing_queue.get_nowait())
    assert isolated.log_violation.call_count == 2
    assert system.plate_queue.qsize() == expected


def test_no_ocr_for_missing_generation_or_overlapping_visible_motorcycles(isolated):
    assert system.save_pending(*review(plate_generation=None))
    pair, head = review()
    assert system.save_pending(pair, dict(head, plate_ambiguous=True))
    assert system.plate_queue.empty() and isolated.log_violation.call_count == 2


@pytest.mark.parametrize('single', [True, False])
def test_read_original_motorcycle_once_on_single_camera_or_disconnect(isolated, monkeypatch, single):
    manager = system.ip_camera_manager
    manager.main_plate_source_is_current.return_value = True
    pair, head = review(**(dict(main_plate_source=True, plate_camera_id=None, plate_generation=None)
                           if single else {}))
    pair.wide_frame[:] = 47
    assert system.save_pending(pair, head) == 41
    pair.wide_frame[:] = 190  # a later pass
    _, code, window = system.plate_queue.get_nowait()
    def disconnect(*args, **kw):
        manager.paired_source_is_current.return_value = False
        return []
    reader = Mock(side_effect=disconnect)
    monkeypatch.setattr(system, 'collect_plate_frames', reader)
    def reconnect(*args, **kwargs):
        # The dedicated feed returns with another motorcycle during main OCR.
        manager.main_plate_source_is_current.side_effect = lambda *a, **kw: kw['plate_camera_id'] is None
        return dict(regions_found=1)
    system.plate_recognizer.recognize_best_frame.side_effect = reconnect
    system._read_event_plate(window, code)
    assert system._plate_source_valid(window)
    assert window['reservation']['source']['plate_camera_id'] == (None if single else 'plate')
    assert reader.call_count == int(not single)
    recognize = system.plate_recognizer.recognize_best_frame
    recognize.assert_called_once()
    [crop] = recognize.call_args.args[0]
    assert np.all(crop == 47) and crop.size < pair.wide_frame.size
    assert isolated.log_violation.call_count == 1


def test_unflagged_rider_never_starts_ocr(isolated):
    isolated.process_detection.return_value = dict(should_log=False)
    assert system.save_pending(*review()) is None
    assert system.plate_queue.empty()
    system.plate_recognizer.recognize_best_frame.assert_not_called()


def process_one_plate(monkeypatch):
    reader = system.ip_camera_manager.triggered_plate_frames
    reader.side_effect = [[(101, 'plate')], ['plate']]
    system.plate_recognizer.has_plate_candidate.return_value = True
    original_get = system.plate_queue.get

    def next_job(**kwargs):
        if system.plate_queue.empty():
            system.processing_active = False
        return original_get(**kwargs)

    monkeypatch.setattr(system.plate_queue, 'get', next_job)
    monkeypatch.setattr(system, 'time', SimpleNamespace(monotonic=lambda: 112))
    system.plate_loop()
    assert reader.call_count == 2 and system.plate_queue.unfinished_tasks == 0
    for call in reader.call_args_list:
        assert call.kwargs['plate_camera_id'] == 'plate' and call.kwargs['plate_generation'] == 7
        assert call.kwargs['camera_id'] == 'road' and call.kwargs['generation'] == 3
    system.plate_recognizer.recognize_best_frame.assert_called_once()


def test_reconnect_between_capture_and_ocr_cannot_attach_to_another_pass(isolated, monkeypatch):
    system.save_pending(*review())
    camera = system.plate_recognizer

    def recognize(*args, **kwargs):
        system.ip_camera_manager.paired_source_is_current.return_value = False
        return {'regions_found': 1, 'plate_crop': 'old plate'}

    camera.recognize_best_frame.side_effect = recognize
    process_one_plate(monkeypatch)
    camera.save_plate_image.assert_not_called()
    system.get_database.assert_not_called()


def test_unique_current_plate_is_attached_to_its_committed_review(isolated, monkeypatch, tmp_path):
    path = '/api/images/test.jpg'
    (tmp_path / 'test.jpg').write_bytes(b'fixture')
    monkeypatch.setattr(system, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(system, 'get_database', lambda: isolated)
    camera = system.plate_recognizer
    camera.recognize_best_frame.return_value = dict(
        regions_found=1, plate_crop='sharp crop', is_valid=True, plate_number='TEST', confidence=.91)
    camera.save_plate_image.return_value = path
    system.save_pending(*review())
    process_one_plate(monkeypatch)
    camera.save_plate_image.assert_called_once_with('sharp crop', 'TEST-1')
    isolated.attach_plate.assert_called_once_with(41, 'TEST', .91, path, 7)
    system.increment.assert_any_call('plate_attached', 'road')


def test_shutdown_flushes_current_reviews_and_rejects_interrupted_or_retired(isolated):
    accepted, interrupted, retired = review(), review(), review(generation=2)
    system.pipeline = SimpleNamespace(passes={'road': {}},
                                      finish_reviews=lambda _: [accepted, interrupted, retired])
    system.ip_camera_manager.is_current.side_effect = lambda info: info['generation'] == 3
    stopped = system.ai_stop_event
    stopped.set()
    system.flush_current_reviews(stopped, interrupted[0])
    assert system.ai_processing_queue.qsize() == 1
    assert system.ai_processing_queue.get_nowait()[0] is accepted[0]


def test_stop_drains_even_if_ai_enqueues_after_stop_request(isolated):
    system.ai_processing_queue.put(review())
    stopped = system.ai_stop_event

    def producer():
        assert stopped.wait(2)
        system.deliver_reviews([review(2)], stopped)

    system.ai_thread = Thread(target=producer)
    system.logging_thread = Thread(target=system.logging_loop)
    system.ai_thread.start()
    system.logging_thread.start()
    assert system.stop_processing()
    assert not system.logging_thread.is_alive() and not system.ai_thread.is_alive()
    assert isolated.log_violation.call_count == 2
    assert system.ai_processing_queue.unfinished_tasks == 0
    assert system.plate_queue.unfinished_tasks == 0


def test_no_restart_while_prior_writer_is_alive(isolated):
    system.processing_active = False
    system.logging_thread = Mock()
    system.logging_thread.is_alive.return_value = True
    assert not system.start_processing()
    system.start_maintenance_worker.assert_not_called()


def test_wall_clock_changes_neither_shorten_cooldown_nor_extend_verification(monkeypatch):
    clock = SimpleNamespace(now=100.)
    monkeypatch.setattr(violation_logic.time, 'monotonic', lambda: clock.now)
    monkeypatch.setattr(violation_logic.time, 'time', lambda: 10**9 - clock.now)
    checker = DuplicationChecker()
    monkeypatch.setattr(checker, 'get_effective_cooldown', lambda: 30)
    verifier = ConsecutiveFrameVerifier(2, 5)
    checker.mark_logged(None, 'road', 'road:R1')
    assert checker.is_duplicate(None, 'road', 'road:R1')
    assert not verifier.add_detection('road:R1')
    clock.now = 106.
    assert not verifier.add_detection('road:R1')
    assert checker.is_duplicate(None, 'road', 'road:R1')
    clock.now = 131.
    assert not checker.is_duplicate(None, 'road', 'road:R1')
    assert not checker.recent_violations
    assert not verifier.add_detection('road:R2') and 'road:R1' not in verifier.detection_buffer


def test_pipeline_reports_one_completed_sample_per_stage_and_resets_at_restart():
    gate = Mock(error=None, config={'head_window_seconds': 1.5, 'track_timeout_seconds': 4.})
    gate.observe_motorcycles.return_value = []
    pipeline = RiderPipeline(gate)
    pair, _ = review(camera_id='isolated-stage-test')
    detector = Mock(side_effect=AssertionError('No motorcycle, no head classification'))
    pipeline.analyze(pair, detector, review_pass=True)
    assert pipeline.analyze(pair, detector, review_pass=True).reason == 'Duplicate frame'
    stages = stage_metrics('isolated-stage-test')['timings_ms']
    for name in ('rider_association', 'rider_tracking', 'rider_confirmation', 'review_selection'):
        assert stages[name]['n'] == 1 and stages[name]['median'] >= 0
    pipeline.reset_run()
    assert not pipeline.history and not pipeline.passes
    assert pipeline.analyze(pair, detector, review_pass=True).reason == 'No motorcycle'
