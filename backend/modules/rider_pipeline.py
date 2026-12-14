"""Join head observations to moving motorcycle tracks using capture time."""
from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import hypot
from queue import SimpleQueue, Empty

from modules.motorcycle_detector import _compute_containment
from modules.rider_tracker import RiderTracker


@dataclass
class Decision:
    overlays: list = field(default_factory=list)
    # Keep the image and the box from the same observation, including on dropout.
    alerts: list = field(default_factory=list)
    reason: str = 'No motorcycle'


def _bike(head):
    return head['motorcycle_match']['matched_motorcycle']


def _movement(first, last):
    return tuple((last[i] + last[i + 2] - first[i] - first[i + 2]) / 2 for i in (0, 1))


def _moves_together(first, last):
    a, b = _bike(first)['bbox'], _bike(last)['bbox']
    dx, dy = _movement(a, b)
    hx, hy = _movement(first['bbox'], last['bbox'])
    distance = hypot(dx, dy)
    if distance < .08 * (a[2] - a[0]):
        return False
    # Require motion in the same direction, with comparable image displacement.
    forward = (dx * hx + dy * hy) / distance
    lateral = abs(dx * hy - dy * hx) / distance
    return .25 * distance <= forward <= 2.5 * distance and lateral <= .8 * distance


class RiderPipeline:
    """One processing worker. History is isolated by camera, bike and head."""
    def __init__(self, gate):
        self.gate = gate
        self.config = gate.config
        self.tracker = RiderTracker()
        self.history = defaultdict(lambda: deque(maxlen=3))
        self.reported = {}
        self._retries = SimpleQueue()

    def retry(self, tracking_id):
        """Let the inference thread clear a failed save on the next sample."""
        self._retries.put(tracking_id)

    def _associate(self, head, bikes, shape):
        if not self.gate._valid_rider_evidence(head['bbox'], shape):
            return None
        candidates = []
        for bike in bikes:
            match = self.gate.is_rider_on_motorcycle(head['bbox'], [bike])
            if not match['on_motorcycle']:
                continue
            if (bike['confidence'] < self.config['confirmation_confidence_threshold']
                    and match['relationship_score'] < self.config['low_confidence_min_relationship']):
                continue
            candidates.append(match)
        candidates.sort(key=lambda m: m['relationship_score'], reverse=True)
        if not candidates:
            return None
        if len(candidates) > 1 and candidates[1]['relationship_score'] >= .9 * candidates[0]['relationship_score']:
            return None
        return candidates[0]

    def process(self, pair, detections):
        info = pair.camera_info
        camera = info['camera_id']
        now = info['captured_at']
        history = self.history[camera]
        if history:
            previous = history[-1][0].camera_info
            if now <= previous['captured_at'] or info['sequence'] == previous['sequence']:
                return Decision(reason='Duplicate frame')
        while history and now - history[0][0].camera_info['captured_at'] > self.config['head_window_seconds']:
            history.popleft()
        bikes = self.gate.observe_motorcycles(pair.wide_frame, camera, captured_at=now)
        decision = Decision(reason='Awaiting head match' if bikes else 'No motorcycle')
        decision.overlays.extend(dict(bike, class_name='motorcycle', is_violation=False)
                                 for bike in bikes)
        heads = []
        for raw in detections:
            if raw['class_name'] not in ('with_helmet', 'no_helmet', 'improper_helmet'):
                continue
            head = dict(raw)
            if any(other is not raw and other['class_name'] != raw['class_name']
                   and _compute_containment(head['bbox'], other['bbox']) > .5
                   for other in detections):
                continue
            match = self._associate(head, bikes, pair.wide_frame.shape)
            if match:
                head['motorcycle_match'] = match
                heads.append(head)
        self.tracker.assign(camera, heads, pair.wide_frame.shape, now=now)
        current = {head['tracking_id']: head for head in heads}
        history.append((pair, current))
        while True:
            try:
                self.reported.pop(self._retries.get_nowait(), None)
            except Empty:
                break
        self.reported = {key: seen for key, seen in self.reported.items()
                         if now - seen <= self.config['track_timeout_seconds']}
        moving = {b['_track_id']: b for b in bikes if b['_motion_confirmed']}
        if heads:
            decision.reason = 'Checking rider' if moving else 'Awaiting motorcycle motion'
        for rider in {key for _, frame in history for key in frame}:
            seen = [(p, frame[rider]) for p, frame in history if rider in frame]
            latest_pair, latest = seen[-1]
            bike_id = _bike(latest)['_track_id']
            if rider in self.reported:
                if rider in current:
                    self.reported[rider] = now
                continue
            if bike_id not in moving:
                continue
            if rider not in current:
                # Only a true gap can be bridged. Conflicting or unmatched
                # detections can also signal that the rider has changed.
                if (now - latest_pair.camera_info['captured_at'] > self.config['head_dropout_seconds']
                        or moving[bike_id]['confidence'] < self.config['confirmation_confidence_threshold']
                        or detections):
                    continue
            if (len(seen) < 2 or not latest['is_violation']
                    or any(not d['is_violation'] or d['class_name'] != latest['class_name']
                           for _, d in seen)):
                continue
            if not _moves_together(seen[0][1], latest):
                decision.reason = 'Head motion differs from motorcycle'
                continue
            best = max(seen, key=lambda item: (item[1]['confidence'], item[0].timestamp))
            decision.alerts.append(best)
            self.reported[rider] = now
            decision.reason = 'Rider flagged for review'
        for head in heads:
            overlay = dict(head)
            if head['is_violation'] and head['tracking_id'] not in self.reported:
                overlay.update(class_name='checking', is_violation=False)
            decision.overlays.append(overlay)
        return decision
