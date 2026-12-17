"""Own the upload, isolated inference worker, private media and seven-day lifecycle."""
import json
import logging
from pathlib import Path
import re
import shutil
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from filelock import FileLock, Timeout

from modules.footage_player import Cancelled, InvalidVideo, inspect_video, run_camera_test
from modules.footage_store import FootageStore, TestBusy
from modules.live_replay import CAMERA_DIR, run_live_replay
from modules.replay_sync import alignment, match_sound

LOG = logging.getLogger(__name__)
EXTENSIONS = {'.mp4', '.m4v', '.mov', '.avi', '.mkv', '.webm'}
RETENTION = 7 * 86400
SELECTIONS = {'single': 'replay-selection.json', 'helmet': 'replay-helmet.json',
              'plate': 'replay-plate.json'}


class UploadTooLarge(ValueError):
    pass


def local_detectors():
    from modules.helmet_detection import HelmetDetector
    from modules.motorcycle_detector import MotorcycleDetector
    return HelmetDetector(), MotorcycleDetector()


def upload_name(upload):
    filename = Path((upload.filename or '').replace('\\', '/')).name
    if not filename or len(filename) > 255 or Path(filename).suffix.lower() not in EXTENSIONS:
        raise InvalidVideo('Choose an MP4, MOV, M4V, AVI, MKV or WebM file.')
    return filename


def save_upload(upload, dest, limit):
    size = 0
    with dest.open('xb') as target:
        while chunk := upload.stream.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise UploadTooLarge('The file exceeds the upload limit.')
            target.write(chunk)
    return inspect_video(dest)


class FootageService:
    def __init__(self, engine, root, detector_factory=local_detectors):
        self.root = Path(root).resolve()
        self.store = FootageStore(engine)
        self.factory = detector_factory
        self.check_storage = lambda: None
        self.lock = Lock()
        # The request reserves the slot and the worker releases it on another
        # thread. The OS also releases this lock when a server process exits.
        self.run_lock = FileLock(self.root / '.worker.lock', timeout=0, thread_local=False)
        self.stop = Event()
        self.closing = Event()
        self.worker = self.janitor = self.active = None
        self.previews = {}
        self.replay_default = CAMERA_DIR / 'road.mp4'
        self.replay_camera = self.replay_plate = self.replay_models = None

    def folder(self, key):
        if not re.fullmatch('[a-f0-9]{32}', key):
            raise KeyError(key)
        folder = self.root / key
        if folder.resolve().parent != self.root:
            raise KeyError(key)
        return folder

    def _selection(self, role='single'):
        self.check_storage()
        meta = self.root / SELECTIONS[role]
        if meta.is_file():
            item = json.loads(meta.read_text(encoding='utf-8'))
            if re.fullmatch('[a-f0-9]{32}', item['id']):
                path = self.root / ('selection-' + item['id'])
                if path.is_file():
                    return item['name'], path, item['id'], item.get('duration')
        if role == 'single':
            return self.replay_default.name, self.replay_default, 'default', None
        return None, None, None, None

    def replay_selection(self, role='single'):
        name, path, version, duration = self._selection(role)
        return dict(name=name, available=path is not None and path.is_file(), version=version,
                    duration=duration, default_available=role == 'single' and self.replay_default.is_file())

    def choose_replay(self, upload, limit, role='single'):
        """Commit a validated local copy atomically. Never rename the original."""
        self.check_storage()
        if role not in SELECTIONS or (role != 'single' and upload is None):
            raise InvalidVideo('Choose a video for this camera.')
        with self.lock:
            if self.active:
                raise TestBusy('Finish the current test before changing the video.')
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            # A distinct FileLock instance cannot re-enter the worker's lock.
            with FileLock(self.root / '.worker.lock', timeout=0):
                _, previous, version, _ = self._selection(role)
                meta = self.root / SELECTIONS[role]
                if upload is None:
                    if not self.replay_default.is_file():
                        raise InvalidVideo('road.mp4 is missing. Choose a video instead.')
                    meta.unlink(missing_ok=True)
                else:
                    filename = upload_name(upload)
                    ident = uuid4().hex
                    dest = self.root / ('selection-' + ident)
                    tmp = meta.with_suffix('.tmp')
                    try:
                        duration = save_upload(upload, dest, limit)
                        tmp.write_text(json.dumps(dict(name=filename, id=ident, duration=duration)),
                                       encoding='utf-8')
                        tmp.replace(meta)
                    except Exception:
                        dest.unlink(missing_ok=True)
                        tmp.unlink(missing_ok=True)
                        raise
                if previous is not None and version != 'default':
                    try:
                        previous.unlink(missing_ok=True)
                    except OSError:
                        LOG.warning('An earlier replay selection is still in use.')
                return self.replay_selection(role)
        except Timeout as exc:
            raise TestBusy('Finish the current test before changing the video.') from exc

    def _pair(self, version, plate_version):
        main, rear = self._selection('helmet'), self._selection('plate')
        if main[1] is None or rear[1] is None:
            raise InvalidVideo('Choose both the helmet and plate videos.')
        if main[2] != version or rear[2] != plate_version:
            raise TestBusy('A selected video changed. Check both videos and their sync times.')
        return main, rear

    def sync_replay(self, version, plate_version):
        self.check_storage()
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            with FileLock(self.root / '.worker.lock', timeout=0):
                main, rear = self._pair(version, plate_version)
                times = match_sound(main[1], rear[1])
                return alignment(**times, helmet_duration=main[3], plate_duration=rear[3])
        except Timeout as exc:
            raise TestBusy('Finish the current test before syncing videos.') from exc

    def replay_detectors(self):
        # Only this private test slot uses these models. Each run gets a new
        # pipeline and clears all per-camera tracking state when it finishes.
        from utils.openvino_backend import replay_acceleration
        if self.replay_models is None or any(getattr(d, 'error', None) for d in self.replay_models):
            with replay_acceleration():
                self.replay_models = self.factory()
            if self.factory is local_detectors:
                # Compile the actual 16:9 inference shape before any riders enter.
                import numpy as np
                frame = np.zeros((720, 1280, 3), dtype=np.uint8)
                helmet, gate = self.replay_models
                if helmet.model is not None and gate.model is not None:
                    gate.detect_motorcycles(frame)
                    helmet.detect_helmets(frame)
        return self.replay_models

    def submit(self, upload, limit, *, replay_version=None, dual=None):
        self.check_storage()
        replay = replay_version is not None
        if not replay:
            filename = upload_name(upload)
        key = uuid4().hex
        folder = self.folder(key)
        with self.lock:
            if self.active:
                raise TestBusy('A footage test is already running.')
            self.root.mkdir(parents=True, exist_ok=True)
            try:
                self.run_lock.acquire()
            except Timeout as exc:
                raise TestBusy('A footage test is already running.') from exc
            try:
                if dual is not None:
                    main, rear = self._pair(replay_version, dual.get('plate_version'))
                    filename, selected, _, duration = main
                    sync = alignment(dual.get('helmet_time'), dual.get('plate_time'), duration, rear[3])
                elif replay:
                    filename, selected, version, _ = self._selection()
                    if replay_version != version:
                        raise TestBusy('The selected video changed. Check the file and start again.')
                    if not selected.is_file():
                        raise InvalidVideo('Choose a video before starting the replay.')
                self._recover_interrupted()
                folder.mkdir()
                try:
                    self.store.reserve(key, filename)
                except Exception:
                    folder.rmdir()
                    raise
            except Exception:
                self.run_lock.release()
                raise
            self.active = key
            self.stop = Event()
            self.previews = {}
        try:
            if replay:
                shutil.copyfile(selected, folder / 'recording')
                if dual is not None:
                    shutil.copyfile(rear[1], folder / 'plate-recording')
                    progress = dict(sync, replay=True, dual=True, plate_name=rear[0])
                else:
                    progress = {'duration': inspect_video(selected), 'replay': True}
                self.store.update(key, 'preparing', 'Preparing video for real-time playback', progress)
            else:
                duration = save_upload(upload, folder / 'source', limit)
                progress = {'duration': duration}
                self.store.update(key, 'preparing', 'Loading local detectors', progress)
            self.worker = Thread(target=self._run, args=(key, progress), name='footage-test', daemon=True)
            self.worker.start()
        except Exception:
            try:
                self._remove_files(key)
                self.store.remove(key)
            finally:
                with self.lock:
                    self._release_worker()
            raise
        return key

    def _run(self, key, progress):
        folder = self.folder(key)
        def update(status, message):
            self.store.update(key, status, message, progress)
        def preview(name, jpg):
            with self.lock:
                self.previews[name] = jpg
        status, message = 'completed', 'Review ready'
        try:
            if progress.get('replay'):
                def show(camera, plate=None):
                    with self.lock:
                        self.replay_camera = camera
                        self.replay_plate = plate
                run_live_replay(key, folder, self.stop, self.replay_detectors, self.store,
                                update, progress, show)
            else:
                run_camera_test(key, folder, self.stop, self.factory, self.store, preview, update, progress)
        except Cancelled:
            status, message = 'cancelled', 'Test cancelled'
        except Exception as exc:
            LOG.exception('Footage test %s failed', key)
            status = 'failed'
            message = str(exc) if isinstance(exc, (InvalidVideo, RuntimeError)) else (
                'Could not read or write the test files. Check the recording and available disk space.')
        finally:
            with self.lock:
                try:
                    self._clear_work_files(key)
                    if status == 'completed' and self.stop.is_set():
                        status, message = 'cancelled', 'Test cancelled'
                        (folder / 'review.mp4').unlink(missing_ok=True)
                    if status != 'completed':
                        (folder / 'samples.jsonl').unlink(missing_ok=True)
                    self.store.update(key, status, message, progress, finished=True)
                except Exception:
                    LOG.exception('Could not finish footage test %s; recovery will retry', key)
                finally:
                    self._release_worker()

    def _release_worker(self):
        self.active = None
        self.replay_camera = self.replay_plate = None
        self.previews.clear()
        self.run_lock.release()

    def _clear_work_files(self, key):
        for name in ('source', 'recording', 'plate-source', 'plate-recording', 'overlays.jsonl', 'encoding.mp4'):
            (self.folder(key) / name).unlink(missing_ok=True)

    def _remove_files(self, key):
        folder = self.folder(key)
        if folder.exists():
            shutil.rmtree(folder)

    def cancel(self, key):
        with self.lock:
            if self.active != key:
                raise TestBusy('This test is no longer running.')
            self.stop.set()

    def delete(self, key):
        self.check_storage()
        with self.lock:
            if self.active == key:
                raise TestBusy('Cancel the running test before deleting it.')
            if not self.store.mark_deleting(key):
                if self.store.read(key):
                    raise TestBusy('Cancel the running test before deleting it.')
                raise KeyError(key)
            self._finish_deletion(key)

    def _finish_deletion(self, key):
        # Open video streams on Windows can temporarily hold the file. The
        # database hides the entire review until maintenance can finish.
        try:
            self._remove_files(key)
        except OSError as exc:
            LOG.info('Cleanup of footage test %s will be retried: %s', key, exc)
            return
        self.store.remove(key)

    def _recover_interrupted(self):
        run = self.store.active_run()
        if run:
            key, progress = run
            if not self.folder(key).is_dir():
                raise TestBusy('This active test belongs to another or unavailable storage root.')
            self._clear_work_files(key)
            (self.folder(key) / 'samples.jsonl').unlink(missing_ok=True)
            (self.folder(key) / 'review.mp4').unlink(missing_ok=True)
            self.store.update(key, 'interrupted', 'The server stopped during this test.', progress, finished=True)

    def recover(self):
        self.check_storage()
        with self.lock:
            if self.active:
                return
            self.root.mkdir(parents=True, exist_ok=True)
            try:
                with self.run_lock.acquire():
                    self._recover_interrupted()
            except Timeout:
                return  # Another local server owns the current run.

    def purge(self):
        self.check_storage()
        with self.lock:
            for key in self.store.pending_deletions():
                self._finish_deletion(key)
        for key in self.store.expired(time.time()-RETENTION):
            try:
                self.delete(key)
            except KeyError:
                pass

    def start(self):
        def maintain():
            while not self.closing.wait(60):
                try:
                    self.recover()
                    self.purge()
                except Exception:
                    LOG.exception('Footage history maintenance failed')
        self.recover()
        self.purge()
        self.janitor = Thread(target=maintain, name='footage-retention', daemon=True)
        self.janitor.start()

    def shutdown(self):
        self.closing.set()
        self.stop.set()
        for thread in (self.worker, self.janitor):
            if thread:
                thread.join(timeout=10)

    def media(self, key, name):
        if name in ('preview.jpg', 'analysis.jpg'):
            with self.lock:
                if self.active == key and self.replay_camera is not None:
                    camera = self.replay_plate if name == 'preview.jpg' and self.replay_plate else self.replay_camera
                    jpeg, _ = camera.wait_for_preview(None, .1)
                    if jpeg:
                        return jpeg
                if self.active == key and name in self.previews:
                    return self.previews[name]
            raise KeyError(name)
        run = self.store.read(key)
        if not run:
            raise KeyError(key)
        if (name in ('review.mp4', 'samples.jsonl') and run['status'] == 'completed') or any(
                alert['image'] == name or alert.get('plate_image') == name
                or any(view['image'] == name for view in alert['photos'])
                for alert in run['alerts']):
            return self.folder(key) / name
        raise KeyError(name)
