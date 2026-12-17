"""Persistence for private footage tests, in separate tables from live incidents."""
import json
import time

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError


class TestBusy(Exception):
    """The single test slot is occupied."""


class FootageStore:
    def __init__(self, engine):
        self.engine = engine

    def reserve(self, key, filename):
        with self.engine.begin() as conn:
            try:
                conn.execute(text("""
                    INSERT INTO footage_tests
                        (id, filename, status, active_slot, created_at, progress, message)
                    VALUES (:id, :filename, 'preparing', 1, :now, '{}', 'Checking recording')
                """), dict(id=key, filename=filename, now=time.time()))
            except IntegrityError as exc:
                raise TestBusy('A footage test is already running.') from exc

    def update(self, key, status, message, progress, *, finished=False):
        fields = ', active_slot=NULL, finished_at=:now' if finished else ''
        with self.engine.begin() as conn:
            conn.execute(text(f"""
                UPDATE footage_tests SET status=:status, message=:message, progress=:progress
                {fields} WHERE id=:id AND active_slot=1
            """), dict(id=key, status=status, message=message[:500],
                       progress=json.dumps(progress), now=time.time()))

    def read(self, key=None):
        with self.engine.connect() as conn:
            query = """SELECT id, filename, status, created_at, finished_at, progress, message
                       FROM footage_tests WHERE status <> 'deleting'"""
            if key:
                query += ' AND id=:id'
            query += ' ORDER BY created_at DESC'
            rows = conn.execute(text(query), {'id': key}).mappings()
            runs = [dict(row, progress=json.loads(row['progress'])) for row in rows]
            if key and runs:
                rows = conn.execute(text("""
                    SELECT image, violation_type, tracking_id, confidence, evidence_seconds, confirmed_seconds,
                           review_reason, blur_warning, photos, plate_image, plate_suggestion, ocr_confidence
                    FROM footage_test_alerts WHERE run_id=:id ORDER BY confirmed_seconds, image
                """), {'id': key}).mappings()
                runs[0]['alerts'] = [dict(r, photos=json.loads(r['photos'] or '[]')) for r in rows]
        return (runs[0] if runs else None) if key else runs

    def add_alert(self, key, alert):
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO footage_test_alerts (run_id, image, violation_type, tracking_id, confidence,
                                                evidence_seconds, confirmed_seconds, review_reason, blur_warning, photos,
                                                plate_image, plate_suggestion, ocr_confidence)
                VALUES (:id, :image, :violation_type, :tracking_id, :confidence, :evidence_seconds,
                        :confirmed_seconds, :review_reason, :blur_warning, :photos,
                        :plate_image, :plate_suggestion, :ocr_confidence)
            """), dict(alert, id=key, photos=json.dumps(alert.get('photos', [])),
                       plate_image=alert.get('plate_image'), plate_suggestion=alert.get('plate_suggestion'),
                       ocr_confidence=alert.get('ocr_confidence')))

    def attach_plate(self, key, image, evidence):
        with self.engine.begin() as conn:
            conn.execute(text("""
                UPDATE footage_test_alerts
                SET plate_image=:plate_image, plate_suggestion=:plate_suggestion, ocr_confidence=:ocr_confidence
                WHERE run_id=:id AND image=:image
            """), dict(evidence, id=key, image=image))

    def active_run(self):
        with self.engine.connect() as conn:
            row = conn.execute(text(
                'SELECT id, progress FROM footage_tests WHERE active_slot=1')).mappings().first()
            return (row['id'], json.loads(row['progress'])) if row else None

    def remove(self, key):
        with self.engine.begin() as conn:
            conn.execute(text('DELETE FROM footage_test_alerts WHERE run_id=:id'), {'id': key})
            conn.execute(text('DELETE FROM footage_tests WHERE id=:id'), {'id': key})

    def mark_deleting(self, key):
        with self.engine.begin() as conn:
            return conn.execute(text("""
                UPDATE footage_tests SET status='deleting'
                WHERE id=:id AND active_slot IS NULL AND status <> 'deleting'
            """), {'id': key}).rowcount == 1

    def pending_deletions(self):
        with self.engine.connect() as conn:
            return list(conn.execute(text(
                "SELECT id FROM footage_tests WHERE status='deleting'")).scalars())

    def expired(self, cutoff):
        with self.engine.connect() as conn:
            return list(conn.execute(text(
                "SELECT id FROM footage_tests WHERE finished_at <= :cutoff AND status <> 'deleting'"
            ), {'cutoff': cutoff}).scalars())
