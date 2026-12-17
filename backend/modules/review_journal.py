"""Private, restartable live review jobs. Only measured JPEGs and insert fields persist."""
from base64 import b64decode, b64encode
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock

from modules.rider_photos import RiderPhoto


def publish_once(path, payload):
    """Publish a flushed file without replacing any earlier evidence."""
    with NamedTemporaryFile(dir=path.parent, prefix='.writing-', delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        try:
            os.link(temp, path)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != payload:
                raise
    finally:
        temp.unlink(missing_ok=True)
    if os.name != 'nt':
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _encoded(view):
    return dict(timestamp=float(view.timestamp), blur_warning=bool(view.blur_warning),
                context_only=bool(view.context_only), jpeg=b64encode(view.jpeg).decode('ascii'),
                digest=sha256(view.jpeg).hexdigest())


def _decoded(item):
    jpeg = b64decode(item['jpeg'], validate=True)
    if sha256(jpeg).hexdigest() != item['digest']:
        raise ValueError('Invalid journal image')
    return RiderPhoto(item['timestamp'], item['blur_warning'], jpeg, item['context_only'])


class ReviewJournal:
    def __init__(self, root, check_storage=None):
        self.check_storage = check_storage or (lambda: None)
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()
        self._waiting = {p.stem for p in self.root.glob('*.json')}

    def path(self, code):
        if not re.fullmatch(r'VL-[0-9]{8}-[0-9A-F]{8}', code):
            raise ValueError('Invalid review identifier')
        return self.root / (code + '.json')

    def submit(self, row):
        self.check_storage()
        payload = dict(row, violation_datetime=row['violation_datetime'].isoformat(),
                       rider_views=[_encoded(v) for v in row['rider_views']])
        publish_once(self.path(row['violation_code']), json.dumps(
            payload, allow_nan=False, separators=(',', ':')).encode())

    def read(self, code):
        self.check_storage()
        row = json.loads(self.path(code).read_bytes())
        if row['violation_code'] != code:
            raise ValueError('Mismatched review identifier')
        row['violation_datetime'] = datetime.fromisoformat(row['violation_datetime'])
        row['rider_views'] = [_decoded(v) for v in row['rider_views']]
        return row

    def defer(self, code):
        with self.lock:
            self._waiting.add(code)

    def waiting(self):
        with self.lock:
            return sorted(self._waiting)

    def complete(self, code):
        self.check_storage()
        self.path(code).unlink(missing_ok=True)
        with self.lock:
            self._waiting.discard(code)
