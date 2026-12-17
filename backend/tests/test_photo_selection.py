"""Exercise inter-sample selection with actual camera buffers and tracking logic."""
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from modules.frame_sync import FramePair, PhotoBuffer
from modules.ip_camera_manager import IPCameraManager, RTSPCameraWorker
from modules.motorcycle_detector import MotorcycleDetector
from modules.rider_photos import encoded_views
from modules.rider_pipeline import RiderPipeline


def road(x=0, sharp=False):
    frame = np.full((480, 640, 3), 35, np.uint8)
    texture = np.random.default_rng(5).integers(0, 256, (140, 170, 1), dtype=np.uint8)
    frame[240:380, 100+x:270+x] = texture
    frame[155:240, 135+x:205+x] = texture[:85, :70]
    if not sharp:
        patch = frame[160:200, 150+x:190+x]
        patch[:] = cv2.GaussianBlur(patch, (9, 9), 2)
    return frame


def head(x=0, label='no_helmet'):
    return dict(bbox=[150+x, 160, 190+x, 200], confidence=.88, class_name=label,
                is_violation=label != 'with_helmet')


def bike(x=0):
    return dict(bbox=[100+x, 240, 270+x, 380], confidence=.92, class_name='motorcycle')


def pipeline_for(verify, second_bike=None):
    with patch.object(MotorcycleDetector, '_load_model'):
        gate = MotorcycleDetector()
    gate.config = dict(gate.config, virtual_line_enabled=False)
    gate.detect_motorcycles = Mock(side_effect=[[bike()], second_bike if second_bike is not None else [bike(12)]])
    return RiderPipeline(gate, verify_heads=verify)


@pytest.mark.parametrize('before', [True, False])
def test_live_unsampled_photo_can_lead_after_one_recheck(before):
    manager = IPCameraManager(ai_fps=4)
    worker = manager.workers['road'] = RTSPCameraWorker(dict(camera_id='road', camera_type='wide_angle',
                                                              location='road'))
    def publish(frame, t):
        with patch('time.monotonic', return_value=t), patch('time.time', return_value=1000+t):
            worker._publish_frame(frame)
    when = 9.92 if before else 10.08
    if before:
        publish(road(12, True), when)
    publish(road(), 10)
    with patch('time.monotonic', return_value=10):
        frame, _, _, info, _ = manager.paired_ai_frames()[0]
    window = manager.photo_buffer_for(info)
    sample = FramePair(frame, None, info['timestamp'], camera_info=info, photo_buffer=window)
    verify = Mock(return_value=[head(12)])
    pipeline = pipeline_for(verify)
    assert not pipeline.analyze(sample, lambda _: [head()], review_pass=True).alerts
    if not before:
        publish(road(12, True), when)
    [(anchor, result)] = pipeline.finish_reviews('road', 15)
    assert anchor is sample and result['review_reason'] == 'Single photo'
    assert len(pipeline.history['road']) == 1
    assert verify.call_count == 1 and pipeline.gate.detect_motorcycles.call_count == 2
    photos = list(encoded_views(anchor, result))
    assert [p.timestamp for p in photos] == [1000+when, 1010]
    assert not any(p.context_only for p in photos)
    assert not photos[0].blur_warning and photos[1].blur_warning
    worker._disconnect()
    assert not window.snapshot() and manager.photo_buffer_for(info) is None


@pytest.mark.parametrize('reason', ['wrong_head', 'helmet', 'competing_head', 'wrong_bike', 'two_bikes', 'error'])
def test_unverified_improvement_cannot_replace_measured_photo(reason):
    verify = Mock(return_value=[head(12)])
    bikes = [bike(12)]
    if reason == 'wrong_head':
        verify.return_value = [head(80)]
    if reason == 'helmet':
        verify.return_value = [head(12, 'with_helmet')]
    if reason == 'competing_head':
        verify.return_value.append(head(15, 'with_helmet'))
    if reason == 'wrong_bike':
        bikes = [bike(240)]
    if reason == 'two_bikes':
        bikes.append(bike(16))
    if reason == 'error':
        verify.side_effect = RuntimeError('recheck failed')
    pipeline = pipeline_for(verify, bikes)
    window = PhotoBuffer()
    sample = FramePair(road(), None, 1, camera_info=dict(camera_id='road', captured_at=1, sequence=1),
                       photo_buffer=window)
    pipeline.analyze(sample, lambda _: [head()], review_pass=True)
    window.add(road(12, True), 1.08, 1.08, 2)
    [(pair, result)] = pipeline.finish_reviews('road')
    photos = list(encoded_views(pair, result))
    assert [(p.timestamp, p.context_only) for p in photos] == [(1, False), (1.08, True)]


def test_bounded_history_skips_old_unrelated_and_equal_quality_frames():
    verify = Mock()
    pipeline = pipeline_for(verify)
    window = PhotoBuffer(max_bytes=road().nbytes * 3)
    for n in range(10):
        window.add(road(12, True), n/20, n/20, n)
    assert len(window.snapshot()) == 3
    sample = FramePair(road(), None, 1, camera_info=dict(camera_id='road', captured_at=1, sequence=20),
                       photo_buffer=window)
    pipeline.analyze(sample, lambda _: [head()], review_pass=True)
    window.add(road(), 1.05, 1.05, 21)
    window.add(np.zeros_like(road()), 1.1, 1.1, 22)
    window.add(road(12, True), 1.3, 1.3, 23)
    [(pair, result)] = pipeline.finish_reviews('road')
    verify.assert_not_called()
    assert len(list(encoded_views(pair, result))) == 1
