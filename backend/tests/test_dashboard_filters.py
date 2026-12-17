from datetime import datetime
from unittest.mock import patch

from flask import Flask
from sqlalchemy import create_engine, text
from modules.database import DatabaseManager
from routes.violations import violations_bp


def test_reports_include_the_entire_last_day_and_reject_invalid_ranges():
    app = Flask(__name__)
    app.secret_key = 'test'
    app.register_blueprint(violations_bp)
    client = app.test_client()
    with client.session_transaction() as session:
        session['admin_logged_in'] = True
    class Rows:
        def get_violations(self, filters, limit, offset):
            rows = [datetime(2026, 12, 14, 23, 59, 59), datetime(2026, 12, 15)]
            return [dict(id=i, violation_datetime=d) for i, d in enumerate(rows)
                    if filters['date_from'] <= d <= filters['date_to']]
        def get_statistics(self, date_from, date_to):
            return {'total_violations': int(date_from <= datetime(2026, 12, 14, 23, 59, 59) <= date_to)}
    with patch('routes.violations.get_database', return_value=Rows()):
        response = client.get('/api/violations/?date_from=2026-12-14&date_to=2026-12-14')
        assert response.get_json()['count'] == 1
        assert client.get('/api/violations/?date_to=invalid').status_code == 400
        response = client.get('/api/violations/stats?date_from=2026-12-14&date_to=2026-12-14')
        assert response.get_json()['data']['total_violations'] == 1
        assert client.get('/api/violations/stats?date_from=2026-12-15&date_to=2026-12-14').status_code == 400


def test_filter_options_include_historical_locations():
    app = Flask(__name__)
    app.secret_key = 'test'
    app.register_blueprint(violations_bp)
    client = app.test_client()
    assert client.get('/api/violations/locations').status_code == 401
    with client.session_transaction() as session:
        session['admin_logged_in'] = True
    db = create_engine('sqlite://')
    with db.begin() as conn:
        conn.execute(text('CREATE TABLE violations(camera_location TEXT)'))
        conn.execute(text("INSERT INTO violations VALUES ('West'),('West'),('East'),('')"))
        with patch('routes.violations.execute_query', lambda sql: list(conn.execute(text(sql)).mappings())):
            assert client.get('/api/violations/locations').get_json()['data'] == ['East', 'West']


def test_plate_confirmation_clears_previous_owner_and_blocks_late_ocr():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TABLE violations(id INTEGER PRIMARY KEY, status TEXT, plate_number TEXT,
            plate_suggestion TEXT, plate_confirmed_at TEXT, plate_confirmed_by TEXT, lto_owner_name TEXT,
            lto_lookup_status TEXT, lto_document_status TEXT, lto_has_unpaid_fines BOOLEAN, ocr_confidence REAL,
            plate_image_path TEXT, evidence_status TEXT, evidence_size INTEGER)""")
        conn.exec_driver_sql('CREATE TABLE citation_photos(violation_id INTEGER)')
        conn.exec_driver_sql("INSERT INTO violations(id,status,evidence_status) VALUES(1,'pending','active')")
        def update(sql, params, mode):
            return conn.execute(text(sql), params).rowcount
        def row():
            return conn.exec_driver_sql('SELECT * FROM violations').mappings().one()
        db = DatabaseManager()
        with patch('modules.database.execute_query', update):
            assert db.attach_plate(1, '529VXL', .8, 'plate.jpg', 100)
            assert row()['plate_number'] is None and row()['plate_suggestion'] == '529VXL'
            assert db.confirm_plate(1, '529VXL', 'officer', None)
            conn.exec_driver_sql("UPDATE violations SET status='verified', lto_owner_name='Old', lto_lookup_status='found'")
            assert db.confirm_plate(1, '529VXI', 'officer', '529VXL')
            assert not db.confirm_plate(1, '529VXL', 'other', '529VXL')
            assert not db.attach_plate(1, '529VXL', .9, 'late.jpg', 123)
            assert row()['lto_owner_name'] is None and row()['lto_lookup_status'] == 'not_checked'
            assert row()['status'] == 'pending' and row()['plate_number'] == '529VXI'
            assert row()['plate_confirmed_at'] and row()['plate_confirmed_by'] == 'officer'
            assert row()['plate_image_path'] == 'plate.jpg' and row()['evidence_size'] == 100


def test_dashboard_statistics_use_the_requested_period():
    db = create_engine('sqlite://')
    with db.begin() as conn:
        conn.execute(text('CREATE TABLE violations(violation_datetime DATETIME, status TEXT, violation_type TEXT, camera_location TEXT)'))
        conn.execute(text("INSERT INTO violations VALUES ('2026-12-14 16:00','pending','no_helmet','North'),"
                          "('2026-12-12 12:00','verified','improper_helmet','South')"))
        def query(sql, args, fetch_mode):
            rows = conn.execute(text(sql), args).mappings()
            return rows.first() if fetch_mode == 'one' else rows.all()
        with patch('modules.database.execute_query', query):
            stats = DatabaseManager().get_statistics(datetime(2026,12,14), datetime(2026,12,15))
            assert stats['total_violations'] == 1 and stats['by_status'] == {'pending':1}
