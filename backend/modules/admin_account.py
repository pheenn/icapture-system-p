"""One local administrator. The deployment secret remains outside the credential file."""
from datetime import timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4

from flask import session
from werkzeug.security import check_password_hash, generate_password_hash

from config import ADMIN_CREDENTIALS, DASHBOARD_CONFIG


class AdminAccount:
    def __init__(self, path, installation, signing_key, defaults):
        self.path = Path(path)
        self.lock = Lock()
        self.installation = installation
        self.username = defaults['username']
        self._bootstrap = defaults['password']
        self._digest = None
        self.revision = hmac.new(signing_key.encode(), json.dumps(
            [installation, self.username, self._bootstrap]).encode(), 'sha256').hexdigest()
        if self.path.exists():
            record = json.loads(self.path.read_text(encoding='utf-8'))
            if record['installation'] != installation:
                raise RuntimeError('Administrator credentials belong to a different installation.')
            self.username = record['username']
            self.revision = record['revision']
            self._digest = record['digest']
            if not self._digest or not self.revision:
                raise RuntimeError('Invalid administrator credential file.')

    def _matches(self, password):
        return (check_password_hash(self._digest, password) if self._digest else
                bool(self._bootstrap) and hmac.compare_digest(self._bootstrap.encode(), password.encode()))

    def _issue(self):
        session.clear()
        session.permanent = True
        session.update(admin_logged_in=True, admin_username=self.username,
                       admin_role='admin', credential_revision=self.revision)

    def login(self, username, password):
        with self.lock:
            if username != self.username or not self._matches(password):
                return False
            self._issue()
            return True

    def change(self, current, new, username):
        with self.lock:
            if session.get('credential_revision') != self.revision or not self._matches(current):
                return False
            record = dict(username=username or self.username, digest=generate_password_hash(new),
                          revision=uuid4().hex, installation=self.installation)
            with NamedTemporaryFile('w', dir=self.path.parent, delete=False, encoding='utf-8') as temp:
                json.dump(record, temp)
                temp.flush()
                os.fsync(temp.fileno())
            try:
                os.replace(temp.name, self.path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
            self.username, self._digest = record['username'], record['digest']
            self.revision = record['revision']
            self._issue()
            return True

    @property
    def reader_scope(self):
        return hashlib.sha256(json.dumps([self.installation, self.username, self.revision]).encode()).hexdigest()


def configure_accounts(app, owner):
    account = AdminAccount(owner.roots['state'] / 'admin.json', owner.identity, app.secret_key, ADMIN_CREDENTIALS)
    app.extensions['admin_account'] = account
    app.permanent_session_lifetime = timedelta(seconds=DASHBOARD_CONFIG['session_timeout'])

    @app.before_request
    def reject_retired_session():
        if session.get('admin_logged_in') and session.get('credential_revision') != account.revision:
            session.clear()
