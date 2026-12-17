"""Exercise officer photo approval and cleanup using the real HTTP handlers."""
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask
from PIL import Image
from sqlalchemy import create_engine, text

from modules import citation_photos, evidence_manager
from routes.storage import storage_bp
from routes.violations import violations_bp


@pytest.fixture
def review(tmp_path, monkeypatch):
    engine = create_engine('sqlite://')
    schema = (Path(__file__).resolve().parents[2] / 'database/schema.sql').read_text()
    snapshot_schema = schema.split('-- Approved citation photos')[1].split('-- Footage tests')[0]
    with engine.begin() as conn:
        conn.exec_driver_sql('PRAGMA foreign_keys = ON')
        conn.exec_driver_sql("""CREATE TABLE violations (id INTEGER PRIMARY KEY, status TEXT,
            notes TEXT, plate_number TEXT, rider_image_path TEXT, evidence_status TEXT,
            plate_confirmed_at TEXT)""")
        for statement in snapshot_schema.split(';'):
            if statement.strip():
                conn.exec_driver_sql(statement)
        conn.exec_driver_sql("""INSERT INTO violations VALUES
            (1,'pending',NULL,'ABC123','evidence/rider.jpg','active',CURRENT_TIMESTAMP)""")
    path = tmp_path / 'rider.jpg'
    Image.new('RGB', (60, 80), 'gray').save(path)
    monkeypatch.setattr(citation_photos, 'engine', engine)
    monkeypatch.setattr(evidence_manager, 'ACTIVE_ROOT', tmp_path)
    monkeypatch.setattr(evidence_manager, 'get_archive_dir', lambda: tmp_path / 'archive')

    def get_row(vid):
        with engine.connect() as conn:
            return conn.execute(text('SELECT * FROM violations WHERE id=:id'), {'id': vid}).mappings().first()

    monkeypatch.setattr('routes.violations.get_database', lambda: SimpleNamespace(get_violation_by_id=get_row))
    app = Flask(__name__)
    app.config.update(SECRET_KEY='photo-test', TESTING=True)
    app.register_blueprint(storage_bp)
    app.register_blueprint(violations_bp)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(admin_logged_in=True, admin_role='admin', admin_username='officer', csrf_token='csrf')
    yield client, engine, path
    engine.dispose()


def submit(client, status='issued', **fields):
    return client.put('/api/violations/1', json=dict(status=status, **fields), headers={'X-CSRF-Token': 'csrf'})


def test_pending_legacy_number_cannot_approve_a_photo_without_confirmation(review):
    client, engine, path = review
    with engine.begin() as conn:
        conn.exec_driver_sql('UPDATE violations SET plate_confirmed_at=NULL')
    approval = dict(reviewed_photo=sha256(path.read_bytes()).hexdigest(), reviewed_plate='ABC123',
                    photo_approved=True)
    assert submit(client, **approval).status_code == 409
    assert submit(client, plate_number='ABC123', confirm_plate=True, **approval).status_code == 400
    with engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM citation_photos').scalar() == 0


def test_officer_can_approve_another_view_and_reopen_it_after_cleanup(review):
    client, engine, path = review
    original = path.read_bytes()
    other = path.with_name('other.jpg')
    Image.new('RGB', (70, 85), 'blue').save(other)
    alternate = other.read_bytes()
    digest = sha256(alternate).hexdigest()
    with engine.begin() as conn:
        for slot, photo in enumerate([original, alternate], 1):
            conn.execute(text("""INSERT INTO rider_review_photos VALUES
                (1,:slot,:time,0,:digest,:photo,FALSE)"""), dict(slot=slot, time=100+slot,
                digest=sha256(photo).hexdigest(), photo=photo if slot == 2 else None))
    assert client.get('/api/evidence/1/rider?view=1').data == original
    assert client.get('/api/evidence/1/rider?view=2').data == alternate
    assert client.get('/api/evidence/1/rider?view=3').status_code == 404
    assert client.get('/api/evidence/2/rider?view=2').status_code == 404
    with engine.begin() as conn:
        conn.exec_driver_sql('UPDATE rider_review_photos SET context_only=TRUE WHERE slot=2')
    assert submit(client, photo_approved=True, reviewed_photo=digest, reviewed_plate='ABC123').status_code == 409
    with engine.begin() as conn:
        conn.exec_driver_sql('UPDATE rider_review_photos SET context_only=FALSE WHERE slot=2')
    assert submit(client, photo_approved=True, reviewed_photo=digest, reviewed_plate='ABC123').status_code == 200
    with engine.begin() as conn:
        conn.exec_driver_sql('DELETE FROM rider_review_photos')
        conn.exec_driver_sql("UPDATE violations SET evidence_status='expired'")
    path.unlink()
    assert client.get('/api/evidence/1/rider').data == alternate


@pytest.mark.parametrize('photo', [None, b'unreadable JPEG'])
def test_missing_or_unreadable_alternate_cannot_be_issued(review, photo):
    client, engine, _ = review
    digest = sha256(photo or b'').hexdigest()
    with engine.begin() as conn:
        conn.execute(text("""INSERT INTO rider_review_photos VALUES
            (1,2,102,0,:digest,:photo,FALSE)"""), dict(digest=digest, photo=photo))
    assert client.get('/api/evidence/1/rider?view=2').status_code == 404
    assert submit(client, photo_approved=True, reviewed_photo=digest, reviewed_plate='ABC123').status_code == 409


@pytest.mark.parametrize('status', ['verified', 'issued'])
def test_requires_inspection_even_when_plate_and_notes_are_supplied(review, status):
    client, engine, path = review
    assert submit(client, status, plate_number='ABC123', notes='checked').status_code == 400
    image = client.get('/api/evidence/1/rider')
    assert image.status_code == 200
    approved = dict(photo_approved=True, reviewed_photo=image.headers['X-Photo-SHA256'], reviewed_plate='ABC123')
    Image.new('RGB', (60, 80), 'white').save(path)
    assert submit(client, status, **approved).status_code == 409
    approved['reviewed_photo'] = client.get('/api/evidence/1/rider').headers['X-Photo-SHA256']
    assert submit(client, status, **dict(approved, reviewed_plate='OTHER1')).status_code == 409
    path.write_bytes(b'broken jpeg')
    assert client.get('/api/evidence/1/rider').status_code == 404
    assert submit(client, status, **approved).status_code == 409
    path.unlink()
    assert submit(client, status, **approved).status_code == 409
    with engine.begin() as conn:
        assert conn.exec_driver_sql('SELECT status FROM violations').scalar() == 'pending'
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM citation_photos').scalar() == 0


def test_issued_photo_survives_expiry_and_is_removed_with_the_citation(review):
    client, engine, path = review
    original = path.read_bytes()
    image = client.get('/api/evidence/1/rider')
    digest = sha256(original).hexdigest()
    assert image.data == original and image.headers['X-Photo-SHA256'] == digest
    approved = dict(photo_approved=True, reviewed_photo=digest, reviewed_plate='ABC123')
    assert submit(client, 'verified', **approved).status_code == 200
    assert submit(client, 'issued', **approved).status_code == 200
    path.unlink()
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE violations SET rider_image_path=NULL, evidence_status='expired'")
        assert conn.exec_driver_sql('SELECT approved_by FROM citation_photos').scalar_one() == 'officer'
    assert submit(client, 'issued', **approved).status_code == 200
    reopened = client.get('/api/evidence/1/rider')
    assert reopened.data == original and reopened.headers['X-Photo-SHA256'] == digest
    with client.session_transaction() as session:
        session['admin_role'] = 'viewer'
    assert client.get('/api/evidence/1/rider').status_code == 403
    with engine.begin() as conn:
        conn.exec_driver_sql('DELETE FROM violations')
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM citation_photos').scalar() == 0


def test_migration_retains_available_historical_photos_once(review):
    client, engine, path = review
    original = path.read_bytes()
    archive = path.parent / 'archive'
    archive.mkdir()
    path.rename(archive / path.name)
    with engine.begin() as conn:
        conn.exec_driver_sql("""UPDATE violations SET status='issued', evidence_status='archived',
                                rider_image_path='archive/rider.jpg'""")
        conn.exec_driver_sql("INSERT INTO violations(id, status, evidence_status) VALUES(2,'issued','expired')")
    citation_photos.preserve_existing_citations()
    (archive / path.name).unlink()
    citation_photos.preserve_existing_citations()
    assert client.get('/api/evidence/1/rider').data == original
    assert client.get('/api/evidence/2/rider').status_code == 404
    with engine.begin() as conn:
        assert conn.exec_driver_sql('SELECT violation_id, approved_by FROM citation_photos').all() == [(1, None)]
