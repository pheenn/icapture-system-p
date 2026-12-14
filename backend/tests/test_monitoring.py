import time
from unittest import TestCase
from unittest.mock import patch

import numpy as np

import app as system
from modules.frame_sync import FramePair
from routes.cameras import _pair_payload


class MonitorTests(TestCase):
    def setUp(self):
        self.client = system.app.test_client()

    def test_database_up_but_models_missing_is_not_ready(self):
        with patch.object(system, 'check_database_health', return_value={'healthy': True}):
            response = self.client.get('/api/health')
        self.assertNotEqual(response.get_json()['status'], 'ok')

    def test_fresh_config_does_not_supply_shared_credentials(self):
        import os
        import runpy
        from pathlib import Path
        with patch.dict(os.environ, {}, clear=True), patch('dotenv.load_dotenv'):
            settings = runpy.run_path(str(Path(system.__file__).with_name('config.py')))
        self.assertFalse(settings['ADMIN_CREDENTIALS']['password'])
        self.assertEqual(settings['FLASK_CONFIG']['host'], '127.0.0.1')
        self.assertGreaterEqual(len(settings['FLASK_CONFIG']['secret_key']), 48)

    def test_special_characters_in_mysql_password_are_preserved(self):
        from modules import db_pool
        from sqlalchemy.engine import make_url
        with patch.dict(db_pool.DATABASE_CONFIG, password='lab@pass#/?'):
            url = make_url(db_pool.build_database_url())
        self.assertEqual(url.password, 'lab@pass#/?')

    def test_no_plate_cannot_be_verified(self):
        with self.client.session_transaction() as session:
            session.update(admin_logged_in=True, csrf_token='case')
        with patch('routes.violations.get_database') as database:
            database.return_value.get_violation_by_id.return_value = {'id': 1, 'plate_number': None}
            response = self.client.put('/api/violations/1', json={'status': 'verified'},
                                       headers={'X-CSRF-Token': 'case'})
            self.assertEqual(response.status_code, 400)
            database.return_value.update_violation_status.assert_not_called()

    def test_active_evidence_requires_an_admin_session(self):
        self.assertEqual(self.client.get('/api/images/evidence/test.jpg').status_code, 401)

    def test_inference_error_is_not_a_short_head_occlusion(self):
        from types import SimpleNamespace
        detector = SimpleNamespace(model=object(), error='Helmet inference failed',
                                   process_frame=lambda f: dict(detections=[]))
        with patch.multiple(system, motorcycle_detector=detector, helmet_detector=detector), \
                patch.object(system, 'pipeline') as pipeline:
            pair = FramePair(np.zeros((1, 1)), None, time.time(), camera_info={
                'camera_id': 'A', 'captured_at': time.monotonic(), 'sequence': 1})
            system.analyze_pair(pair)
            pipeline.process.assert_not_called()

    def test_main_camera_can_be_registered_without_a_plate_camera(self):
        data = {'pair_name': 'North', 'location': 'Road', 'direction': 'eastbound',
                'main_camera': {'camera_name': 'Roadside', 'ip_address': '192.168.0.9',
                                'rtsp_path': 'stream'}, 'plate_camera': None}
        with system.app.test_request_context(method='POST', json=data):
            try:
                _, _, cameras = _pair_payload()
            except ValueError as exc:
                self.fail(f'Main camera was rejected: {exc}')
        self.assertEqual(list(cameras), ['wide_angle'])

    def test_capture_queue_keeps_one_fresh_frame_per_camera_in_order(self):
        queue = type(system.frame_queue)(maxsize=3)
        for cam, stamp in [('A', 1), ('B', 2), ('A', 3)]:
            queue.put_nowait(FramePair(np.zeros((1, 1)), None, stamp, camera_info={'camera_id': cam}))
        self.assertEqual(queue.qsize(), 2)
        self.assertEqual(queue.get_nowait().timestamp, 3)
        self.assertEqual(queue.get_nowait().timestamp, 2)

    def test_health_requires_current_camera_inference(self):
        from modules.ip_camera_manager import IPCameraManager
        from types import SimpleNamespace
        camera = IPCameraManager()
        detector = SimpleNamespace(model=object(), error=None)
        with patch.multiple(system, processing_active=True, ip_camera_manager=camera,
                            helmet_detector=detector, motorcycle_detector=detector), \
                patch.object(system, 'check_database_health', return_value={'healthy': True}):
            self.assertFalse(self.client.get('/api/health').get_json()['detection']['ready'])
            camera.update_detections('A', [], (720, 1280), captured_at=time.monotonic(),
                                     reason='No motorcycle')
            self.assertTrue(self.client.get('/api/health').get_json()['detection']['ready'])
            camera.update_detections('A', [], (720, 1280), captured_at=time.monotonic() - 60,
                                     reason='No motorcycle')
            self.assertFalse(self.client.get('/api/health').get_json()['detection']['ready'])

    def test_health_warns_when_frames_arrive_too_far_apart_to_verify_a_head(self):
        from modules.ip_camera_manager import IPCameraManager
        from types import SimpleNamespace
        camera = IPCameraManager()
        detector = SimpleNamespace(model=object(), error=None)
        now = time.monotonic()
        with patch.multiple(system, processing_active=True, ip_camera_manager=camera,
                            helmet_detector=detector, motorcycle_detector=detector), \
                patch.object(system, 'check_database_health', return_value={'healthy': True}):
            for t in (now - 4, now - 2, now):
                camera.update_detections('A', [], (720, 1280), captured_at=t)
            detection = self.client.get('/api/health').get_json()['detection']
            self.assertFalse(detection['ready'])
            self.assertIn('slow', detection['message'].lower())
            self.assertAlmostEqual(camera.inference_status()['A']['fps'], .5)

    def test_logical_evidence_also_requires_admin(self):
        with patch('routes.storage.evidence_manager.resolve_evidence_file',
                   return_value=(None, 'active', 'unknown')):
            self.assertEqual(self.client.get('/api/evidence/123/rider').status_code, 401)

    def test_prevent_removing_registered_plate_camera_by_omission(self):
        data = {'pair_name': 'North', 'location': 'Road', 'direction': 'eastbound',
                'main_camera': {'camera_name': 'Roadside', 'ip_address': '192.168.0.9',
                                'rtsp_path': 'stream'}}
        with system.app.test_request_context(method='PUT', json=data):
            with self.assertRaises(ValueError):
                _pair_payload({'plate': {'camera_id': 'P'}})
