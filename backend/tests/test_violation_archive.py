"""Exercise the review queue and archive using the real routes and SQL."""
import json

import pytest
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from modules import database, db_pool
from routes.dashboard import dashboard_bp
from routes.violations import violations_bp


@pytest.fixture
def archive(monkeypatch):
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TABLE violations (
            id INTEGER PRIMARY KEY, status TEXT, plate_number TEXT, camera_location TEXT,
            violation_datetime DATETIME, violation_type TEXT DEFAULT 'no_helmet',
            notes TEXT DEFAULT 'Review notes', evidence_status TEXT DEFAULT 'active',
            retention_until TEXT DEFAULT '2027-03-01', is_preserved BOOLEAN DEFAULT TRUE)""")
        conn.exec_driver_sql("""INSERT INTO violations
            (id, status, plate_number, camera_location, violation_datetime) VALUES
            (1,'pending','ABC123','North','2026-12-14 09:00'),
            (2,'verified','DEF456','East','2026-12-14 10:00'),
            (3,'issued','ABC456','North','2026-12-14 11:00'),
            (4,'dismissed','ABC789','South','2026-12-14 12:00')""")
        conn.exec_driver_sql('CREATE TABLE citation_photos (violation_id INTEGER, sha256 TEXT, photo BLOB)')
        conn.exec_driver_sql("INSERT INTO citation_photos VALUES (3,'digest',X'0102')")
        conn.exec_driver_sql("""CREATE TABLE rider_review_photos (
            violation_id INTEGER, slot INTEGER, captured_at REAL, blur_warning BOOLEAN,
            context_only BOOLEAN, sha256 TEXT)""")
        conn.exec_driver_sql("""CREATE TABLE audit_logs (
            admin_user TEXT, action TEXT, target_type TEXT, target_id INTEGER, details TEXT)""")
    monkeypatch.setattr(db_pool, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr(database, 'engine', engine)
    app = Flask(__name__)
    app.config.update(SECRET_KEY='archive-test', TESTING=True)
    app.register_blueprint(violations_bp)
    app.register_blueprint(dashboard_bp)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(admin_logged_in=True, admin_role='admin', admin_username='officer', csrf_token='csrf')
    yield client, engine
    engine.dispose()


def ids(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return [row['id'] for row in response.get_json()['data']]


def decide(client, previous, status, **values):
    return client.put('/api/violations/3', headers={'X-CSRF-Token': 'csrf'},
                      json=dict(previous_status=previous, status=status, **values))


def test_archive_is_opt_in_before_search_pagination_and_reporting(archive):
    client, _ = archive
    assert ids(client, '/api/violations/?limit=2') == [3, 2]
    assert ids(client, '/api/violations/?limit=2&offset=2') == [1]
    assert ids(client, '/api/violations/?status=issued') == [3]
    assert ids(client, '/api/violations/?status=dismissed&plate_number=ABC&location=South') == [4]
    assert ids(client, '/api/violations/search?q=ABC') == [3, 1]
    assert ids(client, '/api/violations/search?q=ABC&status=dismissed') == [4]
    assert ids(client, '/api/dashboard/recent') == [3, 2, 1]
    period = 'date_from=2026-12-14&date_to=2026-12-14'
    assert ids(client, '/api/violations/?' + period) == [3, 2, 1]
    stats = client.get('/api/violations/stats?' + period).get_json()['data']
    assert stats['total_violations'] == 3
    assert stats['by_status'] == {'pending': 1, 'verified': 1, 'issued': 1}
    assert stats['by_type'] == {'no_helmet': 3}
    assert {row['camera_location'] for row in stats['by_location']} == {'East', 'North'}


def test_dismiss_and_restore_preserve_the_citation_and_audit_both_decisions(archive):
    client, engine = archive
    original = client.get('/api/violations/3').get_json()['data']
    assert decide(client, 'issued', 'dismissed').status_code == 200
    assert ids(client, '/api/violations/') == [2, 1]
    assert ids(client, '/api/violations/?status=dismissed') == [4, 3]
    assert decide(client, 'dismissed', 'issued').status_code == 409
    assert decide(client, 'dismissed', 'verified').status_code == 409
    assert decide(client, 'dismissed', 'pending').status_code == 200
    assert ids(client, '/api/violations/?status=dismissed') == [4]
    assert ids(client, '/api/violations/?status=pending') == [3, 1]
    assert client.get('/api/violations/3').get_json()['data'] == dict(original, status='pending')
    with engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT photo FROM citation_photos').scalar_one() == b'\x01\x02'
        log = conn.exec_driver_sql('SELECT * FROM audit_logs ORDER BY rowid').mappings().all()
        assert [row['action'] for row in log] == ['violation_dismissed', 'violation_restored']
        assert all(row['admin_user'] == 'officer' and row['target_id'] == 3 for row in log)
        assert json.loads(log[1]['details']) == {'from': 'dismissed', 'to': 'pending'}


def test_stale_restore_cannot_overwrite_a_new_decision(archive):
    client, engine = archive
    assert decide(client, 'dismissed', 'pending').status_code == 409
    # A concurrent change after the HTTP handler's read is also rejected by the UPDATE.
    assert not database.get_database().update_violation(
        3, previous_status='dismissed', status='pending', admin_user='other')
    assert ids(client, '/api/violations/?status=issued') == [3]
    with engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM audit_logs').scalar_one() == 0


def test_restore_requires_admin_and_csrf(archive):
    client, _ = archive
    assert decide(client, 'issued', 'dismissed', notes='Review again').status_code == 200
    assert client.put('/api/violations/3', json={'status': 'pending'}).status_code == 403
    with client.session_transaction() as session:
        session['admin_role'] = 'viewer'
    assert decide(client, 'dismissed', 'pending').status_code == 403
    with client.session_transaction() as session:
        session.clear()
    assert decide(client, 'dismissed', 'pending').status_code == 401
