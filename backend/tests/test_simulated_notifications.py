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
