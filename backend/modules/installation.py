"""A serving process owns one database session and its matching media roots."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4
import re

from filelock import FileLock
from sqlalchemy import text

from config import DATA_DIR
from modules.db_pool import engine


_current = None


def _marker(root):
    return root / '.icapture-root'


def _read(root):
    path = _marker(root)
    return path.read_text(encoding='ascii').strip() if path.is_file() else None


def _roots(data, archive):
    roots = {'state': data / 'runtime', 'evidence': data / 'evidence',
             'legacy': data / 'violations', 'archive': archive,
             'tests': data / 'footage-tests', 'pending': data / 'pending-reviews'}
    resolved = [p.resolve() for p in roots.values()]
    if any(a.is_relative_to(b) for i, a in enumerate(resolved)
           for j, b in enumerate(resolved) if i != j):
        raise RuntimeError('Storage directories must be separate and non-overlapping.')
    return roots


def _check_existing(conn, data, archive):
    """Only adopt pre-marker installations when the referenced media is present."""
    for row in conn.execute(text("""SELECT rider_image_path, plate_image_path, evidence_status
            FROM violations WHERE evidence_status IN ('active','archived')""")):
        for value in row[:2]:
            if value:
                name = value.replace('\\', '/').removeprefix('/api/images/').removeprefix('api/images/').removeprefix('/api/evidence/')
                root = archive if row[2] == 'archived' else data
                path = (root / (name.removeprefix('archive/') if root == archive else name)).resolve()
                if not path.is_relative_to(root) or not path.is_file():
                    raise RuntimeError('Missing evidence. Verify storage before adopting this database.')
    for key, status in conn.execute(text('SELECT id, status FROM footage_tests')):
        folder = data / 'footage-tests' / key
        if not re.fullmatch('[0-9a-f]{32}', key) or not folder.is_dir() or (
                status == 'completed' and not (folder / 'review.mp4').is_file()):
            raise RuntimeError('Footage history does not match this storage root.')


class Installation:
    def __init__(self, conn, data):
        self.data = Path(data).resolve()
        self.lost = Event()
        self._closed = Event()
        archive = conn.execute(text(
            "SELECT setting_value FROM storage_settings WHERE setting_key='archive_storage_path'")).scalar()
        self.archive = Path((archive or '').strip() or self.data / 'archive').resolve()
        self.roots = _roots(self.data, self.archive)
        self.identity = conn.execute(text(
            "SELECT setting_value FROM storage_settings WHERE setting_key='installation_id'")).scalar()
        if not self.identity:
            if archive and not self.archive.is_dir():
                raise RuntimeError('Connect the configured archive volume first.')
            _check_existing(conn, self.data, self.archive)
            if _read(self.roots['state']) is not None:
                raise RuntimeError('This storage is already paired. Restore its matching database and markers.')
            self.identity = uuid4().hex
            for role, root in self.roots.items():
                if _read(root) not in (None, self.token(role)):
                    raise RuntimeError('Storage already belongs to another installation.')
            for role, root in self.roots.items():
                root.mkdir(parents=True, exist_ok=True)
                if _read(root) is None:
                    with _marker(root).open('x', encoding='ascii') as out:
                        out.write(self.token(role))
            conn.execute(text("""INSERT INTO storage_settings (setting_key,setting_value)
                              VALUES ('installation_id',:id)"""), {'id': self.identity})
        self.verify()
        for name in ('faces', 'plates'):
            (self.roots['legacy'] / name).mkdir(exist_ok=True)
        conn.commit()

    def token(self, role):
        return self.identity if role == 'state' else self.identity + '/' + role

    def verify(self):
        if self.lost.is_set():
            raise RuntimeError('Processing ownership lost. Stop the server and check the database.')
        for role, root in self.roots.items():
            if _read(root) != self.token(role):
                raise RuntimeError(f'Wrong or missing {role} storage. Restore the original volume.')

    def monitor(self, conn, name):
        # Never reconnect this session. Losing it releases the MySQL ownership lock.
        while not self._closed.wait(2):
            try:
                self.verify()
                held = conn.execute(text('SELECT IS_USED_LOCK(:key) = CONNECTION_ID()'),
                                    {'key': name}).scalar()
                conn.rollback()
                if held != 1:
                    self.lost.set()
                    return
            except Exception:
                self.lost.set()
                return


def prepare_archive_change(cursor, value):
    """Called only under the same advisory lock as archive and expiry."""
    verify_storage()
    owner = _current
    archive = Path(value.strip() or owner.data / 'archive').resolve()
    roots = _roots(owner.data, archive)
    if archive != owner.archive:
        cursor.execute("SELECT 1 FROM violations WHERE evidence_status='archived' LIMIT 1")
        if cursor.fetchone():
            raise ValueError('Existing archived evidence must stay on its original volume.')
        if not archive.is_dir():
            raise ValueError('Choose an existing, dedicated archive folder.')
        if _read(archive) != owner.token('archive'):
            if any(archive.iterdir()):
                raise ValueError('The new archive folder must be empty and dedicated to this installation.')
            with _marker(archive).open('x', encoding='ascii') as out:
                out.write(owner.token('archive'))

    def activate():
        owner.archive, owner.roots = archive, roots
    return activate


def verify_storage():
    if _current is None:
        raise RuntimeError('Storage maintenance requires an active installation owner.')
    _current.verify()
    from modules.evidence_manager import get_archive_dir
    if get_archive_dir() != _current.archive:
        raise RuntimeError('Archive path changed. Verify the archive and restart the owner.')


@contextmanager
def acquire(database=engine, data=DATA_DIR):
    global _current
    root = Path(data) / 'runtime'
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(root / 'server.lock', timeout=0), database.connect() as conn:
        schema = conn.execute(text('SELECT DATABASE()')).scalar_one()
        name = 'icapture:' + sha256(schema.lower().encode()).hexdigest()[:48]
        if conn.execute(text('SELECT GET_LOCK(:key, 0)'), {'key': name}).scalar() != 1:
            raise RuntimeError('Another iCapture process owns this database.')
        try:
            owner = Installation(conn, data)
            thread = Thread(target=owner.monitor, args=(conn, name), daemon=True, name='DatabaseOwner')
            thread.start()
            _current = owner
            try:
                yield owner
            finally:
                _current = None
                owner.lost.set()
                owner._closed.set()
                thread.join()
        finally:
            # Pool rollback alone does not release named MySQL locks.
            conn.invalidate()
