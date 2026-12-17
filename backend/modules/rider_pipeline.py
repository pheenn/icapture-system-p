"""Join head observations to moving motorcycle tracks using capture time."""
from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import hypot
from queue import SimpleQueue, Empty
from time import perf_counter

import numpy as np

from modules.motorcycle_detector import _compute_containment, _compute_iou
from modules.photo_selection import PhotoSearch, MIN_GAIN, photo_rank
from modules.rider_tracker import RiderTracker
from modules.rider_photos import MAX_RIDER_PHOTOS, nearby_view, rider_image
from utils.image_processing import is_blurry
from utils.logger import get_logger
from utils.performance import observe


@dataclass
class Decision:
    overlays: list = field(default_factory=list)
    # Keep the image and the box from the same observation, including on dropout.
    alerts: list = field(default_factory=list)
    reason: str = 'No motorcycle'
    observations: list = field(default_factory=list)


def _bike(head):
    return head['motorcycle_match']['matched_motorcycle']


def _observation(detection, class_name, track_id, parent_id=None):
    return {
        'track_id': str(track_id) if track_id is not None else None,
        'parent_id': str(parent_id) if parent_id is not None else None,
        'class_name': class_name,
        'bbox': np.asarray(detection['bbox']).tolist(),
        'confidence': 0.0 if class_name == 'checking' else float(detection['confidence']),
    }


def _invalidation(detection, reason):
    return dict(_observation(detection, 'checking', None), invalidation=reason,
                observed_class=detection['class_name'], confidence=float(detection['confidence']))


def _movement(first, last):
    return tuple((last[i] + last[i + 2] - first[i] - first[i + 2]) / 2 for i in (0, 1))


def _clipped_exit(first, bike, frame_width, config):
    """At a side exit, the trailing edge keeps moving after the leading edge disappears."""
    if config.get('virtual_line_enabled'):
        return False
    x, _, right, _ = bike['bbox']
    width = max(1, first[2] - first[0])
    margin = frame_width * .02
    if first[0] <= margin or first[2] >= frame_width - margin or right - x >= width:
        return False
    distance = width * config['minimum_motion_box_ratio']
    outward = ((right >= frame_width - margin and x - first[0] >= distance)
               or (x <= margin and first[2] - right >= distance))
    motion = bike.get('_motion_details', {})
    return (outward and motion.get('latest_motion_confirmed', False)
            and motion['meaningful_motion_steps'] >= config['minimum_meaningful_motion_steps']
            and motion['direction_consistency'] >= config['minimum_direction_consistency'])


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


@dataclass
class RiderPass:
    last_seen: float
    first_head: dict
    views: list = field(default_factory=list)
    nearby: list = field(default_factory=list)
    search: PhotoSearch = field(default_factory=PhotoSearch)
    positives: int = 0
    mixed_readings: bool = False
    confirmed: bool = False
    shared_motion: bool = False
    helmet_count: int = 0
    last_helmet_at: float | None = None
    bare_count: int = 0
    first_bare_at: float | None = None
    plate_starts: dict = field(default_factory=dict)

    def brief_helmet_conflict(self, now, window):
        """Evaluate the next bare-head reading against this rider's earlier observations."""
        if self.last_helmet_at is None or now - self.last_helmet_at > window:
            return False
        # A visible face inside an open helmet can produce consecutive bare-head
        # predictions. Require a clear helmet majority and a short contradiction.
        if self.helmet_count < max(3, 2 * (self.bare_count + 1)):
            return False
        return self.first_bare_at is None or now - self.first_bare_at < .5

    def record_reading(self, head, now):
        if head['class_name'] == 'with_helmet' and head['confidence'] >= .5:
            self.helmet_count += 1
            self.last_helmet_at = now
            # A reliable helmet observation interrupts a run of contradictory
            # labels. Keep the pass-wide counts for the majority check.
            self.first_bare_at = None
        elif head['class_name'] == 'no_helmet' and head['is_violation']:
            self.bare_count += 1
            if self.first_bare_at is None:
                self.first_bare_at = now

    @property
    def best_score(self):
        rank, _, _ = self.views[0]
        return rank[0]


@dataclass
class BikePass:
    first_box: list
    first_seen: float
    last_seen: float
    samples: int = 0
    travelling: bool = False
    clipped_exit: bool = False
    moved: bool = False
    plate_ambiguous: bool = False
    riders: dict = field(default_factory=dict)


class RiderPipeline:
    """One processing worker. History is isolated by camera, bike and head."""
    def __init__(self, gate, publish=None, *, verify_heads=None):
        self.gate = gate
        self.publish = publish
        self.verify_heads = verify_heads
        self.config = gate.config
        self.tracker = RiderTracker()
        self.history = defaultdict(lambda: deque(maxlen=3))
        self.reported = {}
        self._last_sample = {}
        self._retries = SimpleQueue()
        self.passes = defaultdict(dict)

    def retry(self, tracking_id):
        """Let the inference thread clear a failed save on the next sample."""
        self._retries.put(tracking_id)

    def reset_run(self):
        """Keep rider IDs unique, but never carry observations into a restart."""
        for camera in self._last_sample:
            self.gate.reset_camera(camera)
            self.tracker.reset_camera(camera)
        self._last_sample.clear()
        self.history.clear()
        self.reported.clear()
        self.passes.clear()

    def _associate(self, head, bikes, shape):
        if not self.gate._valid_rider_evidence(head['bbox'], shape):
            return None, False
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
            return None, False
        if len(candidates) > 1 and candidates[1]['relationship_score'] >= .9 * candidates[0]['relationship_score']:
            return None, True
        return candidates[0], False

    def _accept_sample(self, info):
        """Reserve a unique capture before either detector can update state."""
        camera = info['camera_id']
        sequence = info['sequence']
        now = info['captured_at']
        generation = info.get('generation', 0)
        previous = self._last_sample.get(camera)
        if previous is None or generation > previous[0]:
            # A pipeline may start a new run with a previously loaded detector.
            self.gate.reset_camera(camera)
            self.tracker.reset_camera(camera)
            self.history.pop(camera, None)
            self.passes.pop(camera, None)
            for rider, (reported_camera, _) in list(self.reported.items()):
                if reported_camera == camera:
                    del self.reported[rider]
        else:
            old_generation, old_sequence, old_time = previous
            if generation < old_generation or sequence <= old_sequence or now <= old_time:
                return False
        self._last_sample[camera] = (generation, sequence, now)
        return True

    def _publish(self, pair, stage, observations, decision):
        decision.observations.extend(observations)
        if self.publish is not None:
            self.publish(pair, stage, observations)

    def analyze(self, pair, detect_heads, *, review_pass=False):
        """Publish measured motorcycle boxes before asking for the helmet result."""
        if not self._accept_sample(pair.camera_info):
            return Decision(reason='Duplicate frame')
        camera = pair.camera_info['camera_id']
        now = pair.camera_info['captured_at']
        # Pin pre-detection frames only while inference is running. The camera
        # continues filling its bounded history without waiting for the models.
        earlier = pair.photo_buffer.snapshot(sampled_at=now) if review_pass and pair.photo_buffer else ()
        bikes = self.gate.observe_motorcycles(pair.wide_frame, camera, captured_at=now)
        if self.gate.error:
            raise RuntimeError(self.gate.error)
        decision = Decision(reason='Awaiting head match' if bikes else 'No motorcycle')
        observations = [_observation(bike, 'motorcycle', bike['_track_id']) for bike in bikes]
        self._publish(pair, 'motorcycles', observations, decision)
        detections = detect_heads(pair.wide_frame) if bikes or not review_pass else []
        return self._finish(pair, bikes, detections, decision, review_pass, earlier)

    def process(self, pair, detections):
        """Process heads that an existing synchronous caller has already detected."""
        return self.analyze(pair, lambda _: detections)

    def _finish(self, pair, bikes, detections, decision, review_pass=False, earlier=()):
        camera = pair.camera_info['camera_id']
        now = pair.camera_info['captured_at']
        started = perf_counter()
        history = self.history[camera]
        while history and now - history[0][0].camera_info['captured_at'] > self.config['head_window_seconds']:
            history.popleft()
        decision.overlays.extend(dict(bike, class_name='motorcycle', is_violation=False)
                                 for bike in bikes)
        heads = []
        invalidations = []
        for raw in detections:
            if raw['class_name'] not in ('with_helmet', 'no_helmet', 'improper_helmet'):
                continue
            if any(other is not raw and other['class_name'] != raw['class_name']
                   and _compute_containment(raw['bbox'], other['bbox']) > .5
                   for other in detections):
                invalidations.append(_invalidation(raw, 'class_conflict'))
                continue
            match, ambiguous = self._associate(raw, bikes, pair.wide_frame.shape)
            if ambiguous:
                invalidations.append(_invalidation(raw, 'ambiguous_parent'))
            if match:
                head = dict(raw)
                head['motorcycle_match'] = match
                heads.append(head)
        observe('rider_association', (perf_counter() - started) * 1000, camera)
        started = perf_counter()
        self.tracker.assign(camera, heads, pair.wide_frame.shape, now=now)
        observe('rider_tracking', (perf_counter() - started) * 1000, camera)
        observations = list(invalidations)
        for head in heads:
            # A larger detection may enclose a smaller conflicting class. Keep
            # the measured alert evidence intact while suppressing both display votes.
            if any(_compute_containment(region['bbox'], head['bbox']) > .5 for region in invalidations):
                continue
            bike_id = _bike(head)['_track_id']
            observation = _observation(head, head['class_name'], head['tracking_id'], bike_id)
            if review_pass and head['class_name'] == 'no_helmet' and head['is_violation']:
                bike = self.passes.get(camera, {}).get(bike_id)
                prior = bike.riders.get(head['tracking_id']) if bike else None
                if (prior and now - prior.last_seen <= self.config['track_timeout_seconds']
                        and prior.brief_helmet_conflict(now, self.config['head_window_seconds'])):
                    # Retain the raw model output for diagnostics. Neither the
                    # preview nor the single-photo path may promote this reading.
                    observation['display_class'] = 'checking'
                    head['_helmet_conflict'] = True
            observations.append(observation)
        self._publish(pair, 'heads', observations, decision)
        started = perf_counter()
        current = {head['tracking_id']: head for head in heads}
        history.append((pair, current))
        while True:
            try:
                self.reported.pop(self._retries.get_nowait(), None)
            except Empty:
                break
        self.reported = {rider: (reported_camera, seen)
                         for rider, (reported_camera, seen) in self.reported.items()
                         if reported_camera != camera or now - seen <= self.config['track_timeout_seconds']}
        moving = {b['_track_id']: b for b in bikes if b['_motion_confirmed']}
        if heads:
            decision.reason = 'Checking rider' if moving else 'Awaiting motorcycle motion'
        for rider in {key for _, frame in history for key in frame}:
            seen = [(p, frame[rider]) for p, frame in history if rider in frame]
            latest_pair, latest = seen[-1]
            bike_id = _bike(latest)['_track_id']
            if rider in self.reported:
                if rider in current:
                    self.reported[rider] = (camera, now)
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
                    or any(not d['is_violation'] or d.get('_helmet_conflict') or d['class_name'] != latest['class_name']
                           for _, d in seen)):
                continue
            if not _moves_together(seen[0][1], latest):
                decision.reason = 'Head motion differs from motorcycle'
                continue
            best = max(seen, key=lambda item: (item[1]['confidence'], item[0].timestamp))
            decision.alerts.append(best)
            self.reported[rider] = (camera, now)
            decision.reason = 'Rider flagged for review'
        for head in heads:
            overlay = dict(head)
            if head.get('_helmet_conflict') or (head['is_violation'] and head['tracking_id'] not in self.reported):
                overlay.update(class_name='checking', is_violation=False)
            decision.overlays.append(overlay)
        observe('rider_confirmation', (perf_counter() - started) * 1000, camera)
        if review_pass:
            started = perf_counter()
            self._review_pass(pair, bikes, heads, invalidations, decision, earlier)
            observe('review_selection', (perf_counter() - started) * 1000, camera)
        return decision

    def _review_pass(self, pair, bikes, heads, invalidations, decision, earlier):
        camera = pair.camera_info['camera_id']
        now = pair.camera_info['captured_at']
        confirmed = {h['tracking_id'] for _, h in decision.alerts}
        # Close expired passes before assigning any observations from this sample.
        decision.alerts = self.finish_reviews(camera, now, earlier=earlier)
        active = self.passes[camera]
        history = self.history[camera]
        previous = history[-2][0] if len(history) > 1 else None
        for bike in bikes:
            key = bike['_track_id']
            track = active.setdefault(key, BikePass(bike['bbox'], now, now))
            # A downstream camera cannot identify which of two bikes in this
            # view supplied its plate. Keep the rider reviews independent.
            track.plate_ambiguous |= len(bikes) > 1
            track.last_seen = now
            track.samples += 1
            width = max(1, track.first_box[2] - track.first_box[0])
            distance = hypot(*_movement(track.first_box, bike['bbox']))
            track.moved |= distance >= width * self.config['minimum_latest_step_box_ratio']
            track.travelling |= bike['_motion_confirmed'] or (
                not self.config.get('virtual_line_enabled') and
                distance >= width * self.config['minimum_motion_box_ratio'])
            if not track.travelling:
                track.clipped_exit |= _clipped_exit(track.first_box, bike, pair.wide_frame.shape[1], self.config)
        for head in heads:
            if any(_compute_containment(region['bbox'], head['bbox']) > .5 for region in invalidations):
                continue
            track = active[_bike(head)['_track_id']]
            rider = track.riders.setdefault(head['tracking_id'], RiderPass(now, head))
            rider.last_seen = now
            rider.record_reading(head, now)
            rider.confirmed |= head['tracking_id'] in confirmed
            rider.mixed_readings |= head['class_name'] != rider.first_head['class_name']
            rider.shared_motion |= _moves_together(rider.first_head, head)
            if not head['is_violation'] or head.get('_helmet_conflict'):
                continue
            x, y, right, bottom = head['bbox']
            crop = pair.wide_frame[max(0, y):bottom, max(0, x):right]
            if crop.size == 0 or np.all(crop == crop[0, 0]):
                continue
            # A later photo may be sharper even though the motorcycle has
            # already left the plate view. Keep the first eligible observation
            # on this exact camera generation, separately from photo ranking.
            identity = (head['class_name'], pair.camera_info.get('generation'),
                        pair.camera_info.get('plate_camera_id'), pair.camera_info.get('plate_generation'))
            head['_plate_started_at'] = rider.plate_starts.setdefault(identity, pair.camera_info.get('plate_clock', now))
            rider.positives += 1
            # Equivalent clarity scores are common across adjacent frames.
            rank = photo_rank(crop, head['confidence'])
            if len(rider.views) < MAX_RIDER_PHOTOS or rank > rider.views[-1][0]:
                rider.views.append((rank, pair, dict(head, blur_warning=bool(is_blurry(crop)[0]))))
                rider.views.sort(key=lambda view: view[0], reverse=True)
                del rider.views[MAX_RIDER_PHOTOS:]
            rider.search.start(pair, head, earlier, rider.best_score)
            if rider.positives == 1 and previous:
                view = nearby_view(pair, head, previous)
                if view is not None:
                    rider.nearby.append(view)
            elif rider.positives > 1:
                rider.nearby.clear()
        if previous:
            for track in active.values():
                for rider in track.riders.values():
                    if rider.positives == 1 and rider.views[0][1] is previous:
                        view = nearby_view(previous, rider.views[0][2], pair)
                        if view is not None:
                            rider.nearby.append(view)
        if decision.alerts:
            decision.reason = 'Rider flagged for review'
        elif confirmed:
            decision.reason = 'Selecting rider photo'

    def _verify_photo(self, pair, candidate, minimum):
        """Recheck one exposure without advancing either tracker or casting a vote."""
        frame = pair.wide_frame
        bikes = self.gate.detect_motorcycles(frame)
        if self.gate.error or not any(_compute_iou(b['bbox'], candidate.bike_box) >= .55 for b in bikes):
            return None
        detections = self.verify_heads(frame)
        overlapping = [h for h in detections if _compute_iou(h['bbox'], candidate.head_box) > .2]
        if len(overlapping) != 1:
            return None
        head = overlapping[0]
        if (not head['is_violation'] or head['class_name'] != candidate.label
                or _compute_iou(head['bbox'], candidate.head_box) < .5):
            return None
        if any(other is not head and other['class_name'] != head['class_name'] and
               max(_compute_containment(head['bbox'], other['bbox']),
                   _compute_containment(other['bbox'], head['bbox'])) > .5 for other in detections):
            return None
        match, ambiguous = self._associate(head, bikes, frame.shape)
        if not match or ambiguous or _compute_iou(match['matched_motorcycle']['bbox'], candidate.bike_box) < .55:
            return None
        x, y, right, bottom = map(int, head['bbox'])
        if not (0 <= x < right <= frame.shape[1] and 0 <= y < bottom <= frame.shape[0]):
            return None
        crop = frame[y:bottom, x:right]
        if photo_rank(crop, head['confidence'])[0] < minimum + MIN_GAIN:
            return None
        return dict(head, motorcycle_match=match, blur_warning=bool(is_blurry(crop)[0]))

    def _choose_photo(self, rider, pair, head):
        candidate = rider.search.best
        if (candidate is None or candidate.label != head['class_name']
                or any(p.timestamp == candidate.sample.timestamp for _, p, _ in rider.views)):
            return
        source = candidate.as_pair(pair)
        verified = None
        if self.verify_heads:
            try:
                verified = self._verify_photo(source, candidate, rider.best_score)
            except Exception as exc:
                # An optional recheck must never discard a completed review.
                get_logger('photo_selection').warning('Photo recheck unavailable (%s)', type(exc).__name__)
        if verified:
            head['preferred_view'] = (source, verified)
        elif not head['other_views']:
            # Tracking alone can supply a comparison, never an approvable photo.
            estimate = dict(bbox=candidate.head_box,
                            motorcycle_match={'matched_motorcycle': {'bbox': candidate.bike_box}})
            comparison = rider_image(source, estimate)
            others = [(t, image) for t, image in rider.nearby if t != source.timestamp]
            others.sort(key=lambda view: -abs(view[0] - source.timestamp))
            head['nearby_views'] = [(source.timestamp, comparison), *others[:1]]

    def finish_reviews(self, camera, now=None, *, earlier=()):
        """Close inactive rider tracks or drain the camera at the end of a recording."""
        active = self.passes.get(camera, {})
        timeout = self.config['track_timeout_seconds']
        alerts = []
        for bike_id, bike in list(active.items()):
            for rider_id, rider in list(bike.riders.items()):
                if rider.views:
                    if earlier:
                        rider.search.scan(rider.best_score, earlier)
                    rider.search.scan(rider.best_score)
                if now is not None and now - rider.last_seen <= timeout:
                    continue
                del bike.riders[rider_id]
                # A single captured bike view has unknown motion and is review-only.
                brief = bike.last_seen - bike.first_seen < self.config['minimum_observation_seconds']
                short_pass = (bike.samples == 1 or bike.moved and (brief or rider.positives == 1))
                short_pass = short_pass and not self.config.get('virtual_line_enabled')
                plausible = (bike.travelling or short_pass) and (rider.positives == 1 or rider.shared_motion)
                # Never promote a single photo or a fixed head using edge motion alone.
                plausible |= bike.clipped_exit and rider.positives >= 2 and rider.shared_motion
                if rider.views and (rider.confirmed or plausible):
                    _, pair, head = rider.views[0]
                    head['other_views'] = [(source, observation) for _, source, observation in rider.views[1:]
                                           if observation['class_name'] == head['class_name']]
                    head['nearby_views'] = rider.nearby
                    self._choose_photo(rider, pair, head)
                    if bike.plate_ambiguous:
                        head['plate_ambiguous'] = True
                    head['review_reason'] = 'Repeated detections' if rider.positives > 1 else 'Single photo'
                    if rider.mixed_readings:
                        head['review_reason'] = ('Multiple photos, mixed readings' if rider.positives > 1
                                                 else 'Single photo, mixed readings')
                    alerts.append((pair, head))
            if now is None or now - bike.last_seen > timeout:
                del active[bike_id]
        if not active:
            self.passes.pop(camera, None)
        return alerts
