"""Isolated Phase 1 authorization tests; no live services are used."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routes.dashboard import dashboard_bp
from routes.admin_auth import admin_auth_bp
from routes.violations import violations_bp


class Phase1AuthorizationTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY="phase1-test-only")
        app.register_blueprint(violations_bp)
        app.register_blueprint(dashboard_bp)
        app.register_blueprint(admin_auth_bp)
        self.client = app.test_client()

    def login_session(self, role="admin", csrf="test-csrf"):
        with self.client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["admin_username"] = "test-admin"
            session["admin_role"] = role
            session["csrf_token"] = csrf

    def test_violation_and_dashboard_reads_require_authentication(self):
        paths = (
            "/api/violations/",
            "/api/violations/1",
            "/api/violations/search?q=ABC",
            "/api/violations/stats",
            "/api/dashboard/stats",
            "/api/dashboard/recent",
            "/api/dashboard/hourly",
        )
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertFalse(response.get_json()["success"])

    def test_non_admin_is_forbidden_before_business_logic(self):
        self.login_session(role="viewer")
        with patch("routes.violations.get_database") as get_database:
            response = self.client.get("/api/violations/")
        self.assertEqual(response.status_code, 403)
        get_database.assert_not_called()

    def test_authorized_violation_list_preserves_response_shape(self):
        self.login_session()
        database = Mock()
        database.get_violations.return_value = []
        with patch("routes.violations.get_database", return_value=database):
            response = self.client.get("/api/violations/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            "success": True, "data": [], "count": 0, "limit": 20, "offset": 0
        })

    def test_authorized_dashboard_recent_preserves_response_shape(self):
        self.login_session()
        database = Mock()
        database.get_violations.return_value = []
        with patch("routes.dashboard.get_database", return_value=database):
            response = self.client.get("/api/dashboard/recent")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            "success": True, "data": [], "count": 0
        })

    def test_status_update_requires_authentication(self):
        response = self.client.put("/api/violations/1", json={"status": "verified"})
        self.assertEqual(response.status_code, 401)

    def test_status_update_rejects_missing_csrf_before_database_call(self):
        self.login_session()
        with patch("routes.violations.get_database") as get_database:
            response = self.client.put("/api/violations/1", json={"status": "verified"})
        self.assertEqual(response.status_code, 403)
        get_database.assert_not_called()

    def test_status_update_accepts_admin_with_valid_csrf(self):
        self.login_session()
        database = Mock()
        database.get_violation_by_id.return_value = {"id": 1, "status": "pending"}
        database.update_violation.return_value = True
        with patch("routes.violations.get_database", return_value=database):
            response = self.client.put(
                "/api/violations/1",
                json={"status": "dismissed"},
                headers={"X-CSRF-Token": "test-csrf"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            "success": True, "message": "Violation updated"
        })
        database.update_violation.assert_called_once_with(
            1, previous_status="pending", admin_user="test-admin", status="dismissed", notes=None)

    def test_session_check_issues_csrf_token_for_authenticated_admin(self):
        self.login_session(csrf="known-token")
        response = self.client.get("/api/admin/check-session")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["role"], "admin")
        self.assertEqual(data["csrf_token"], "known-token")


if __name__ == "__main__":
    unittest.main()
