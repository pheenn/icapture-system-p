"""Regression checks for installation boundaries. Only synthetic local fixtures are used."""
from datetime import datetime
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
import pytest
from sqlalchemy import create_engine, text

from modules import admin_account, evidence_manager, installation, ip_camera_manager, maintenance
from modules.footage import FootageService, TestBusy as Busy
from modules.review_journal import ReviewJournal, publish_once
from modules.rider_photos import RiderPhoto
from routes import cameras
from routes.admin_auth import admin_auth_bp
from utils.run_metadata import RunMetadata, fingerprint


@pytest.fixture
def database():
    db = create_engine('sqlite://')
    with db.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE storage_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT)')
        conn.exec_driver_sql('CREATE TABLE violations (id INTEGER, rider_image_path TEXT, plate_image_path TEXT, '
                             'evidence_status TEXT, is_preserved BOOLEAN, is_under_review BOOLEAN)')
        conn.exec_driver_sql('CREATE TABLE footage_tests (id TEXT, status TEXT, active_slot INTEGER, progress TEXT)')
    yield db
    db.dispose()


def test_storage_identity_survives_restart_and_refuses_foreign_media(database, tmp_path):
    root = tmp_path / 'primary'
    with database.connect() as conn:
        first = installation.Installation(conn, root)
        same = installation.Installation(conn, root)
        assert same.identity == first.identity
        with pytest.raises(RuntimeError, match='missing'):
            installation.Installation(conn, tmp_path / 'other')
        (first.archive / '.icapture-root').write_text('another-installation')
        with pytest.raises(RuntimeError, match='archive'):
            first.verify()
        first.lost.set()
        with pytest.raises(RuntimeError, match='ownership'):
            first.verify()


def test_preexisting_media_must_match_before_adoption(database, tmp_path):
    with database.begin() as conn:
        conn.execute(text("INSERT INTO violations VALUES (1,'evidence/a.jpg',NULL,'active',1,1)"))
        with pytest.raises(RuntimeError, match='Missing evidence'):
            installation.Installation(conn, tmp_path)
        assert conn.execute(text('SELECT count(*) FROM storage_settings')).scalar() == 0
        assert not (tmp_path / 'archive').exists()


def test_recovery_never_interrupts_a_run_in_another_folder(tmp_path, database):
    key = '1' * 32
    with database.begin() as conn:
        conn.execute(text("INSERT INTO footage_tests VALUES (:key,'running',1,'{}')"), dict(key=key))
    peer = FootageService(database, tmp_path / 'other')
    with pytest.raises(Busy):
        peer.recover()
    assert peer.store.active_run() == (key, {})


def test_inspection_never_clears_missing_held_evidence(tmp_path, database, monkeypatch):
    active = tmp_path / 'evidence'
    legacy = tmp_path / 'violations'
    active.mkdir()
    legacy.mkdir()
    orphan = active / 'stray.jpg'
    orphan.write_bytes(b'hold')
    monkeypatch.setattr(evidence_manager, 'ACTIVE_ROOT', active)
    monkeypatch.setattr(evidence_manager, 'LEGACY_ROOT', legacy)
    monkeypatch.setattr(evidence_manager, 'get_archive_dir', lambda: tmp_path / 'missing')
    monkeypatch.setattr(evidence_manager, 'engine', database)
    with database.begin() as conn:
        conn.execute(text("INSERT INTO violations VALUES (1,'archive/a.jpg',NULL,'archived',1,1)"))
    issues = evidence_manager.reconcile_storage()
    assert any('Violation 1' in issue for issue in issues)
    assert any('stray.jpg' in issue for issue in issues)
    assert orphan.read_bytes() == b'hold'
    assert not (tmp_path / 'missing').exists()
    with database.connect() as conn:
        assert tuple(conn.exec_driver_sql('SELECT * FROM violations').one()) == (
            1, 'archive/a.jpg', None, 'archived', 1, 1)


@pytest.mark.parametrize('usage', [80, 90, 95, 96])
def test_disk_pressure_cannot_override_mode_or_disabled_automation(monkeypatch, usage):
    monkeypatch.setattr(installation, 'verify_storage', lambda: None)
    monkeypatch.setattr(maintenance.storage_settings, 'get_setting',
                        lambda key, default: False if key.startswith('auto_') else default)
    monkeypatch.setattr(evidence_manager, 'get_physical_storage_status',
                        lambda: {'disk': {'usage_percent': usage}})
    monkeypatch.setattr(evidence_manager, 'reconcile_storage', lambda: ['held'])
    archive, expire, conn = Mock(return_value=(0, 0)), Mock(return_value=(0, 0)), Mock()
    monkeypatch.setattr(maintenance, '_run_archive_cycle', archive)
    monkeypatch.setattr(maintenance, '_run_cleanup_cycle', expire)
    inspect = maintenance._execute_maintenance_pipeline(conn, 'reconcile_only', scheduled=False)
    assert inspect['reconciled_issues'] == ['held']
    conn.cursor.assert_not_called()
    summary = maintenance._execute_maintenance_pipeline(conn)
    assert summary['emergency_triggered'] == (usage >= 95)
    archive.assert_not_called()
    expire.assert_not_called()
    maintenance._execute_maintenance_pipeline(conn, 'archive_only', scheduled=False)
    archive.assert_called_once()
    expire.assert_not_called()


def test_camera_test_pause_and_resume_reconcile_the_registry(monkeypatch):
    manager = ip_camera_manager.IPCameraManager()
    monkeypatch.setattr(cameras, 'ip_camera_manager', manager)
    enabled = dict(camera_id='main', active_status=1, ip_address='192.168.1.10')
    disabled = dict(enabled, camera_id='off', active_status=0)
    test = dict(enabled, camera_id='replay', ip_address='127.0.0.1', rtsp_port=8554, rtsp_path='/test')
    rows = {c['camera_id']: c for c in (enabled, disabled, test)}
    monkeypatch.setattr(cameras, '_camera', rows.get)
    monkeypatch.setattr(ip_camera_manager, 'execute_query', lambda *args, **kwargs: list(rows.values()))
    worker = Mock(side_effect=lambda row: Mock(camera=row))
    monkeypatch.setattr(ip_camera_manager, 'RTSPCameraWorker', worker)
    site = Flask(__name__)
    site.secret_key = 'fixture'
    site.register_blueprint(cameras.cameras_bp)
    client = site.test_client()
    with client.session_transaction() as session:
        session.update(admin_logged_in=True)
    manager.start_active()
    assert list(manager.workers) == ['main']
    assert client.post('/api/cameras/replay/test').status_code == 409
    assert client.post('/api/cameras/off/reconnect').status_code == 409
    manager.stop_all()
    assert client.post('/api/cameras/main/test').status_code == 409
    worker.assert_called_once()
    assert not manager.workers
    rows['main']['active_status'] = 0
    rows['off']['active_status'] = 1
    manager.start_active()
    assert list(manager.workers) == ['off']


def test_delayed_plate_rejection_preserves_a_file_already_committed(tmp_path, monkeypatch):
    import app
    code = 'VL-20261217-AABBCCDD'
    name = 'evidence/' + code + '_' + 'a' * 32 + '_plate.jpg'
    path = tmp_path / name
    path.parent.mkdir()
    path.write_bytes(b'plate')
    db = Mock()
    monkeypatch.setattr(app, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(app, 'get_database', lambda: db)
    db.references_plate.return_value = True
    app._discard_new_plate(name, code)
    assert path.read_bytes() == b'plate'
    db.references_plate.return_value = False
    app._discard_new_plate(name, code)
    assert not path.exists()


def test_journal_restart_corruption_and_immutable_publication(tmp_path):
    code = 'VL-20261217-AABBCCDD'
    row = dict(violation_code=code, violation_datetime=datetime.now(),
               rider_views=[RiderPhoto(11.5, False, b'lead'), RiderPhoto(11.7, True, b'other', True)])
    journal = ReviewJournal(tmp_path)
    journal.submit(row)
    journal.submit(row)
    restarted = ReviewJournal(tmp_path)
    assert restarted.waiting() == [code]
    assert restarted.read(code) == row
    path = restarted.path(code)
    with pytest.raises(FileExistsError):
        publish_once(path, b'different')
    payload = json.loads(path.read_bytes())
    payload['rider_views'][0]['digest'] = 'corrupted'
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match='Invalid journal'):
        restarted.read(code)
    assert path.exists()
    with pytest.raises(ValueError):
        journal.path('../external')


def test_password_change_invalidates_other_sessions_and_survives_restart(tmp_path, monkeypatch):
    owner = SimpleNamespace(roots={'state': tmp_path}, identity='site')
    monkeypatch.setattr(admin_account, 'ADMIN_CREDENTIALS', dict(username='operator', password='initial'))
    def create_site():
        app = Flask(__name__)
        app.secret_key = 'test-signing-key'
        app.register_blueprint(admin_auth_bp)
        admin_account.configure_accounts(app, owner)
        return app

    app = create_site()
    first, second = app.test_client(), app.test_client()
    url = '/api/admin/'
    def login(client, password):
        return client.post(url + 'login', json=dict(username='operator', password=password))
    token = login(first, 'initial').json['csrf_token']
    assert login(second, 'initial').status_code == 200
    old_scope = second.get(url + 'check-session').json['reader_scope']
    changed = first.post(url + 'change-password', headers={'X-CSRF-Token': token},
                         json=dict(current_password='initial', new_password='private-test-value'))
    assert changed.json['csrf_token'] != token
    assert changed.json['reader_scope'] != old_scope
    assert first.get(url + 'check-session').status_code == 200
    assert second.get(url + 'check-session').status_code == 401
    assert 'private-test-value' not in (tmp_path / 'admin.json').read_text()
    after = create_site().test_client()
    assert login(after, 'initial').status_code == 401
    assert login(after, 'private-test-value').status_code == 200
    assert after.get(url + 'check-session').json['reader_scope'] == changed.json['reader_scope']


def test_run_records_cold_warm_and_fallback_without_paths(tmp_path):
    weights = tmp_path / 'private-model.onnx'
    weights.write_bytes(b'model')
    class Detector:
        calls = fallbacks = 0

        def runtime_stats(self):
            return dict(backend='torch-cpu' if self.fallbacks else 'openvino-gpu',
                        source_sha256=fingerprint(weights), calls=self.calls, fallbacks=self.fallbacks)

    detector = Detector()
    for index in range(3):
        run = RunMetadata(detector, None, drops={'stale': 5})
        for timestamp in (0., .25, .5):
            run.sample(timestamp)
            detector.calls += 1
        if index == 2:
            detector.fallbacks += 1
        result = run.report({'stale': 7})
        assert result['initial']['helmet']['calls'] == 3 * index
        assert result['final']['helmet']['calls_during_run'] == 3
        assert result['final']['helmet']['fallbacks_during_run'] == int(index == 2)
        assert result['final']['helmet']['source_sha256'] == sha256(b'model').hexdigest()
        assert result['last_sample_times'] == [0., .25, .5] and result['drops'] == {'stale': 2}
        assert 'private-model' not in json.dumps(result)
