"""Shared Flask authentication, role authorization, and CSRF helpers."""

import secrets
from functools import wraps

from flask import jsonify, request, session


CSRF_SESSION_KEY = "csrf_token"


def _unauthorized():
    return jsonify({"success": False, "error": "Authentication required"}), 401


def _forbidden(message="Administrator access required"):
    return jsonify({"success": False, "error": message}), 403


def get_csrf_token():
    """Return the session CSRF token, creating one when necessary."""
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def login_required(view):
    """Require an authenticated iCapture session."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return _unauthorized()
        return view(*args, **kwargs)
    return wrapped


def roles_required(*allowed_roles):
    """Require authentication and one of the explicitly allowed roles."""
    allowed = set(allowed_roles)

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin_logged_in"):
                return _unauthorized()

            # Existing authenticated sessions predate the role field and were
            # only ever issued by the administrator login.
            role = session.get("admin_role", "admin")
            if role not in allowed:
                return _forbidden()
            return view(*args, **kwargs)
        return wrapped
    return decorator


admin_required = roles_required("admin")


def csrf_protect(view):
    """Require a matching per-session CSRF token for a state-changing route."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        expected = session.get(CSRF_SESSION_KEY)
        supplied = request.headers.get("X-CSRF-Token", "")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            return _forbidden("Invalid or missing CSRF token")
        return view(*args, **kwargs)
    return wrapped
