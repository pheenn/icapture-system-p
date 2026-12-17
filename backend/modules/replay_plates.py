"""Read a replay's private plate camera only for a flagged motorcycle pass."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
from threading import Event

from config import PLATE_DETECTION_CONFIG as CONFIG
from modules import footage_player

LOG = logging.getLogger(__name__)


@dataclass
class Window:
    started: float
    bike: object
    image: str
    number: int
    ambiguous: bool
    job: object = None


class ReplayPlates:
    """Keep slow OCR off the playback clock and out of the live alert queue."""

    def __init__(self, camera, stop):
        self.camera, self.stop = camera, stop
        self.closed = Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='replay-ocr')
        self.windows = []
        self.wait = max(0, CONFIG['event_wait_timeout_seconds'])
        self.before = max(0, CONFIG['pre_detection_capture_seconds'])
        self.after = max(0, CONFIG['post_detection_capture_seconds'])

    def close(self):
        self.closed.set()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def trigger(self, evidence, head, image, number):
        bike = head['motorcycle_match']['matched_motorcycle'].get('_track_id')
        event = Window(head.get('_plate_started_at', evidence.camera_info['captured_at']), bike, image, number,
                       head.get('plate_ambiguous', False) or bike is None)
        # A driver and passenger may share a plate. Two different bikes
        # entering overlapping capture windows cannot be assigned safely.
        for other in self.windows:
            if other.bike != bike and abs(other.started - event.started) <= self.wait + self.after:
                other.ambiguous = event.ambiguous = True
        self.windows.append(event)
        if not event.ambiguous:
            event.job = self.pool.submit(self._read, event)

    def _read(self, event):
        camera = self.camera
        reader = footage_player.get_recognizer()
        if reader.plate_model is None:
            return None
        deadline = event.started + self.wait
        last = arrival = None
        while not (self.closed.is_set() or self.stop.is_set() or event.ambiguous):
            # The two RTSP readers can finish decoding the same tick in either
            # order. Compare their aligned clip times, not thread arrival times.
            done = camera.complete.is_set()
            if arrival is None:
                samples = camera.get_plate_frames_between(
                    event.started if last is None else last, deadline, with_times=True)
                for captured, frame in samples:
                    if captured != last and reader.has_plate_candidate(frame):
                        arrival = captured
                        break
                    last = captured
                if arrival is None and (done or camera.plate_clock >= deadline):
                    return None
            if arrival is not None and (done or camera.plate_clock >= arrival + self.after):
                frames = camera.get_plate_frames_between(max(event.started, arrival - self.before),
                                                         arrival + self.after)
                if frames:
                    result = reader.recognize_best_frame(frames, save_image_file=False)
                    # Do not retain full camera frames for the rest of a long run.
                    return {k: result.get(k) for k in ('regions_found', 'plate_crop', 'is_valid',
                                                        'plate_number', 'confidence')}
                return None
            self.closed.wait(.1)

    def finish(self, key, folder, store):
        # Commit only after all helmet reviews have had a chance to declare
        # overlapping passes, including riders still visible at the last frame.
        count = 0
        for event in self.windows:
            footage_player.check_cancel(self.stop)
            if event.ambiguous or event.job is None:
                continue
            try:
                fields = footage_player.plate_evidence(event.job.result(), folder, event.number)
            except Exception:
                LOG.exception('Could not read the paired test plate')
                continue
            if fields:
                store.attach_plate(key, event.image, fields)
                count += 1
        return count
