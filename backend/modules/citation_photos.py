"""Read, verify and retain the exact JPEG inspected by the issuing officer."""
from hashlib import sha256
from io import BytesIO

from PIL import Image
from sqlalchemy import column, select, table, text

from modules.db_pool import engine
from modules.evidence_manager import resolve_stored_photo
from utils.logger import get_logger


class PhotoReviewError(ValueError):
    pass


_violations = table('violations', *(column(name) for name in
                    ('id', 'rider_image_path', 'evidence_status', 'plate_number', 'plate_confirmed_at', 'status')))


def _record(conn, violation_id, *, lock=False):
    statement = select(_violations).where(_violations.c.id == violation_id)
    if lock:
        statement = statement.with_for_update()
    return conn.execute(statement).mappings().first()


def _validate_jpeg(data):
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != 'JPEG':
                raise PhotoReviewError('The rider photo must be a readable JPEG.')
            image.load()
    except OSError as exc:
        raise PhotoReviewError('The rider photo could not be opened.') from exc
    return data


def _readable_photo(row):
    path, _, error = resolve_stored_photo(row['rider_image_path'], row['evidence_status'])
    if error:
        raise PhotoReviewError('The rider photo is unavailable.')
    try:
        return _validate_jpeg(path.read_bytes())
    except OSError as exc:
        raise PhotoReviewError('The rider photo could not be opened.') from exc


def _snapshot(conn, violation_id):
    return conn.execute(text('SELECT photo, sha256 FROM citation_photos WHERE violation_id=:id'),
                        {'id': violation_id}).mappings().first()


def rider_photo(violation_id, slot=None):
    with engine.connect() as conn:
        saved = _snapshot(conn, violation_id)
        if saved and slot is None:
            return saved['photo'], saved['sha256']
        row = _record(conn, violation_id)
        if row is None:
            raise PhotoReviewError('The rider photo is unavailable.')
        view = None
        if slot is not None:
            view = conn.execute(text("""SELECT photo, sha256 FROM rider_review_photos
                WHERE violation_id=:id AND slot=:slot"""), dict(id=violation_id, slot=slot)).mappings().first()
            if view is None:
                raise PhotoReviewError('The selected rider photo is unavailable.')
            if saved and saved['sha256'] == view['sha256']:
                return saved['photo'], saved['sha256']
        if view and slot != 1:
            if not view['photo']:
                raise PhotoReviewError('The selected rider photo is unavailable.')
            data = _validate_jpeg(view['photo'])
        else:
            data = _readable_photo(row)
        return data, sha256(data).hexdigest()


def _save_snapshot(conn, violation_id, photo, digest, officer):
    conn.execute(text("""INSERT INTO citation_photos (violation_id, photo, sha256, approved_by)
                         VALUES (:id, :photo, :digest, :officer)"""),
                 dict(id=violation_id, photo=photo, digest=digest, officer=officer))


def approve_review(violation_id, status, expected_digest, expected_plate, officer, *, notes=None):
    """Serialize issuance with storage maintenance and simultaneous officer decisions."""
    with engine.begin() as conn:
        row = _record(conn, violation_id, lock=True)
        if row and row['status'] == 'dismissed':
            raise PhotoReviewError('Restore this citation to Pending Review first.')
        if (row is None or not expected_plate or row['plate_number'] != expected_plate
                or (not row['plate_confirmed_at'] and row['status'] not in ('verified', 'issued'))):
            raise PhotoReviewError('Reopen the incident and verify the current plate number.')
        saved = _snapshot(conn, violation_id)
        if saved:
            photo = _validate_jpeg(saved['photo'])
        else:
            photo = conn.execute(text("""SELECT photo FROM rider_review_photos
                WHERE violation_id=:id AND sha256=:digest AND photo IS NOT NULL AND context_only=FALSE LIMIT 1"""),
                dict(id=violation_id, digest=expected_digest)).scalar()
            if photo is None:
                photo = _readable_photo(row)
            else:
                _validate_jpeg(photo)
        digest = sha256(photo).hexdigest()
        if digest != expected_digest:
            raise PhotoReviewError('The photo has changed. Open and approve the current photo.')
        if status == 'issued' and saved is None:
            _save_snapshot(conn, violation_id, photo, digest, officer)
        conn.execute(text("""UPDATE violations SET status=:status,
                            notes=COALESCE(:notes, notes) WHERE id=:id"""),
                     dict(status=status, notes=notes, id=violation_id))


def preserve_existing_citations():
    """Retain available historical JPEGs without attributing a new officer approval."""
    with engine.connect() as conn:
        ids = list(conn.execute(text("""SELECT v.id FROM violations v WHERE status='issued'
                  AND NOT EXISTS (SELECT 1 FROM citation_photos p WHERE p.violation_id=v.id)""")).scalars())
    for violation_id in ids:
        with engine.begin() as conn:
            row = _record(conn, violation_id, lock=True)
            if row is None or row['status'] != 'issued' or _snapshot(conn, violation_id):
                continue
            try:
                photo = _readable_photo(row)
            except PhotoReviewError as exc:
                get_logger('migration').warning('Existing citation %s: %s', violation_id, exc)
                continue
            _save_snapshot(conn, violation_id, photo, sha256(photo).hexdigest(), None)
