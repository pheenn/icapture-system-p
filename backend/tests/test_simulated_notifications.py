import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routes.lto import lto_bp


class SimulatedNotificationTests(TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY='test')
        app.register_blueprint(lto_bp)
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session['admin_logged_in'] = True
            session['admin_username'] = 'tester'
            session['admin_role'] = 'admin'
            session['csrf_token'] = 'csrf-test'

    @staticmethod
    def _violation(status='verified'):
        return {
            'id': 7,
            'violation_code': 'VL-20261125-0007',
            'plate_number': 'ABC1234',
            'status': status,
            'violation_datetime': '2026-11-25 08:35:00',
            'camera_location': 'Poctoy Road',
        }

    @staticmethod
    def _owner():
        return {
            'plate_number': 'ABC-1234',
            'owner_name': 'Test Owner',
            'owner_contact': '09170000000',
            'owner_email': 'test.owner@example.test',
            'contact_verified': True,
        }

    def test_lookup_requires_the_current_confirmed_plate_and_csrf(self):
        db = Mock()
        row = dict(self._violation('pending'), plate_number=None, plate_suggestion='529VXL')
        db.get_violation_by_id.return_value = row
        url = '/api/lto/violations/7/lookup'
        def lookup(number):
            return self.client.post(url, json=dict(confirmed_plate=number),
                                    headers={'X-CSRF-Token': 'csrf-test'})
        with patch('routes.lto.get_database', return_value=db):
            assert self.client.get('/api/lto/lookup/529VXL').status_code == 404
            assert self.client.post(url, json={}).status_code == 403
            assert lookup('529VXL').status_code == 409
            row.update(plate_number='529VXI')
            assert lookup('529VXI').status_code == 409
            row.update(plate_confirmed_at='2026-12-16 16:00:00')
            assert lookup('529VXL').status_code == 409
            db.execute_query.assert_not_called()
            db.execute_query.side_effect = [True, dict(self._owner(), plate_number='529VXI'), 1]
            assert lookup('529VXI').get_json()['found']
            assert db.execute_query.call_args_list[1].args[1] == dict(plate='529VXI')

    def test_verified_citation_records_simulated_sms(self):
        database = Mock()
        database.get_violation_by_id.return_value = self._violation()
        database.execute_query.side_effect = [self._owner(), 1]

        with patch('routes.lto.get_database', return_value=database):
            response = self.client.post(
                '/api/lto/notifications/7/send',
                json={'channel': 'sms'},
                headers={'X-CSRF-Token': 'csrf-test'})

        self.assertEqual(response.status_code, 201)
        body = response.get_json()
        self.assertTrue(body['success'])
        self.assertEqual(body['data']['delivery_status'], 'delivered')
        self.assertEqual(body['data']['provider_name'], 'SIMULATED')
        self.assertIn('TEST-', body['data']['notification_reference'])

    def test_pending_violation_cannot_notify_owner(self):
        database = Mock()
        database.get_violation_by_id.return_value = self._violation('pending')

        with patch('routes.lto.get_database', return_value=database):
            response = self.client.post(
                '/api/lto/notifications/7/send',
                json={'channel': 'email'},
                headers={'X-CSRF-Token': 'csrf-test'})

        self.assertEqual(response.status_code, 409)
        self.assertIn('approve the citation', response.get_json()['error'])
        database.execute_query.assert_not_called()

    def test_invalid_channel_is_rejected(self):
        with patch('routes.lto.get_database') as get_database:
            response = self.client.post(
                '/api/lto/notifications/7/send',
                json={'channel': 'messenger'},
                headers={'X-CSRF-Token': 'csrf-test'})

        self.assertEqual(response.status_code, 400)
        get_database.assert_not_called()
