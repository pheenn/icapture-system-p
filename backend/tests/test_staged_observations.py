import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from modules.frame_analysis import analyze_frame
from modules.frame_sync import FramePair
from modules.motorcycle_detector import MotorcycleDetector
from modules.rider_photos import encoded_views
from modules.rider_pipeline import RiderPipeline


def pair(seq, at, generation=1, camera='road'):
    return FramePair(np.zeros((480, 640, 3), np.uint8), None, at,
                     camera_info=dict(camera_id=camera, sequence=seq, captured_at=at,
                                      generation=generation))


def bike(x=100):
    return dict(bbox=[x, 240, x + 170, 380], confidence=.9, class_name='motorcycle')


def head(x=150, label='no_helmet', score=.91):
    return dict(bbox=[x, 160, x + 40, 200], confidence=score, class_name=label,
                is_violation=label != 'with_helmet')


@pytest.fixture
def gate():
    with patch.object(MotorcycleDetector, '_load_model'):
        detector = MotorcycleDetector()
    detector.config = dict(detector.config, virtual_line_enabled=False)
    detector.detect_motorcycles = Mock(side_effect=lambda _: [bike()])
    return detector


def test_motorcycle_stage_precedes_helmet_and_keeps_raw_head_classes(gate):
    frame = pair(3, 4)
    stages = []
    heads = [head(120), head(205, 'with_helmet')]
    heads[0].update(bbox=np.array(heads[0]['bbox'], dtype=np.int32), confidence=np.float32(.91))

    def publish(source, stage, observations):
        assert source is frame
        stages.append((stage, json.loads(json.dumps(observations))))

    def classify(source):
        assert source is frame.wide_frame
        assert [name for name, _ in stages] == ['motorcycles']
        assert not source.any()
        return {'detections': heads}

    decision = analyze_frame(frame, SimpleNamespace(process_frame=classify), RiderPipeline(gate, publish))
    gate.detect_motorcycles.assert_called_once_with(frame.wide_frame)
    assert [name for name, _ in stages] == ['motorcycles', 'heads']
    assert decision.observations == stages[0][1] + stages[1][1]
    motor, driver, passenger = decision.observations
    assert motor == {'track_id': '1', 'parent_id': None, 'class_name': 'motorcycle',
                     'bbox': [100, 240, 270, 380], 'confidence': .9}
    assert driver == {'track_id': decision.overlays[1]['tracking_id'], 'parent_id': '1',
                      'class_name': 'no_helmet', 'bbox': [120, 160, 160, 200],
                      'confidence': pytest.approx(.91)}
    assert passenger['track_id'] != driver['track_id'] and passenger['parent_id'] == '1'
    assert passenger['class_name'] == 'with_helmet'
    assert decision.overlays[1]['class_name'] == 'checking'
    assert not decision.alerts and not frame.wide_frame.any()


def run_helmet_pass(gate, labels, *, helmet_score=.8, passenger=False, gap=0):
    pipeline = RiderPipeline(gate)
    decisions = []
    for seq, label in enumerate(labels):
        # Four frames must cover the motion gate's 0.6 motorcycle widths.
        offset = seq * 36
        sample = pair(seq, seq * .25 + (gap if seq >= 6 else 0))
        gate.detect_motorcycles.side_effect = lambda _, x=offset: [bike(100+x)]
        items = [head(120+offset, 'with_helmet' if label == 'H' else 'no_helmet',
                      score=helmet_score if label == 'H' else .95)]
        if passenger:
            items.append(head(200+offset))
        for item in items:
            x, y, right, bottom = item['bbox']
            sample.wide_frame[y:bottom, x:right] = np.arange(40, dtype=np.uint8)[None, :, None] + 80
        decisions.append(pipeline.analyze(sample, lambda _: items, review_pass=True))
    return decisions, pipeline


@pytest.mark.parametrize('reverse,parked,line,expected', [
    (False, False, False, 1), (True, False, False, 1),
    (False, True, False, 0), (False, False, True, 0),
])
def test_clipped_exit_with_repeated_rider_readings(gate, reverse, parked, line, expected):
    gate.config.update(virtual_line_enabled=line, virtual_line_axis='y', virtual_line_position=.5)
    pipeline = RiderPipeline(gate)
    # A near motorcycle moves right. Only its trailing edge is still visible
    # in the final sample, so the measured center travels under .6 widths.
    views = [
        ([517, 233, 904, 569], [636, 127, 698, 204]),
        ([553, 248, 993, 570], [691, 122, 760, 208]),
        ([607, 289, 1022, 570], [773, 121, 852, 217]),
        ([685, 365, 1023, 570], [896, 119, 1001, 233]),
        ([803, 407, 1023, 570], None),
    ]
    def flip(box):
        return [1024-box[2], box[1], 1024-box[0], box[3]] if reverse else box

    for i, (box, face) in enumerate(views):
        if parked:
            box, face = views[2]
        item = pair(i, 100+i/4)
        item.wide_frame = np.zeros((576, 1024, 3), np.uint8)
        gate.detect_motorcycles.side_effect = lambda _, b=box: [dict(bike(), bbox=flip(b))]
        heads = []
        if face:
            x, y, right, bottom = flip(face)
            item.wide_frame[y:bottom, x:right:2] = 255
            heads.append(dict(head(), bbox=flip(face)))
        pipeline.analyze(item, lambda _: heads, review_pass=True)
    assert len(pipeline.finish_reviews('road')) == expected


@pytest.mark.parametrize('reconnected,expected_start', [(False, 0.), (True, .5)])
def test_plate_capture_tracks_first_eligible_view_on_same_source(gate, reconnected, expected_start):
    pipeline = RiderPipeline(gate)
    for seq in range(4):
        sample = pair(seq, 100 + seq * .25)
        sample.camera_info.update(plate_clock=seq*.25, plate_camera_id='rear',
                                  plate_generation=2 if reconnected and seq >= 2 else 1)
        x = 100 + seq*36
        gate.detect_motorcycles.side_effect = lambda _, left=x: [bike(left)]
        sample.wide_frame[160:200, x+50:x+90:2] = 255 if seq == 3 else 10
        pipeline.analyze(sample, lambda _: [head(x+50, score=.8+seq*.05)], review_pass=True)
    [(best, alert)] = pipeline.finish_reviews('road')
    assert best.camera_info['sequence'] == 3
    assert alert['_plate_started_at'] == expected_start


@pytest.mark.parametrize('tail', ['N', 'NN', 'NNH', 'NNHN'])
def test_brief_closeup_after_consistent_helmet_stays_unconfirmed(gate, tail):
    decisions, pipeline = run_helmet_pass(gate, 'HHHHHH' + tail)
    for decision in decisions[6:]:
        measured = decision.observations[-1]
        if measured['class_name'] == 'no_helmet':
            assert measured['display_class'] == 'checking'
            assert decision.overlays[-1]['class_name'] == 'checking'
            assert not decision.overlays[-1]['is_violation']
        else:
            assert measured['class_name'] == 'with_helmet'
        assert not decision.alerts
    assert pipeline.finish_reviews('road', 8) == []
    assert pipeline.finish_reviews('road') == []


def test_helmet_history_is_scoped_to_each_rider_on_same_motorcycle(gate):
    decisions, pipeline = run_helmet_pass(gate, 'HHHHHHNNH', passenger=True)
    [(evidence, result)] = pipeline.finish_reviews('road')
    driver, passenger = decisions[-1].observations[-2:]
    assert result['tracking_id'] == passenger['track_id'] != driver['track_id']
    assert result['review_reason'] == 'Repeated detections'


@pytest.mark.parametrize('labels,score,gap', [
    ('HHHHHHNNNN', .8, 0),  # sustained change
    ('HHHHHHNNHNNNN', .8, 0),  # sustained change after a brief interruption
    ('HHHHHHNNHNN', .8, 0),  # intermittent bare heads no longer outnumbered two to one
    ('HHHHHHNN', .35, 0),  # weak helmet predictions
    ('HHHHHHNN', .8, 1.7),  # the last helmet reading is stale
    ('HHNN', .8, 0),  # no strong majority
])
def test_helmet_history_does_not_veto_a_reviewable_pass(gate, labels, score, gap):
    _, pipeline = run_helmet_pass(gate, labels, helmet_score=score, gap=gap)
    [(_, result)] = pipeline.finish_reviews('road')
    assert result['class_name'] == 'no_helmet'
    assert 'mixed readings' in result['review_reason']


def test_departed_rider_keeps_best_measured_head_despite_later_mixed_reading(gate):
    pipeline = RiderPipeline(gate)
    photos = []
    for seq, (offset, label) in enumerate([(0, 'no_helmet'), (60, 'no_helmet'), (120, 'with_helmet')]):
        sample = pair(seq, seq * .4)
        photos.append(sample)
        subject = head(150 + offset, label, score=.99 if seq == 0 else .81)
        left, top, right, bottom = subject['bbox']
        pixels = np.random.default_rng(2).integers(0, 256, (40, 40, 3), dtype=np.uint8)
        if seq == 0:
            pixels = np.tile(np.arange(90, 130, dtype=np.uint8)[None, :, None], (40, 1, 3))
        sample.wide_frame[top:bottom, left:right] = pixels
        gate.detect_motorcycles.side_effect = lambda _, x=offset: [bike(100+x)]
        assert not pipeline.analyze(sample, lambda _: [subject], review_pass=True).alerts
    gate.detect_motorcycles.side_effect = lambda _: []
    decision = pipeline.analyze(pair(4, 6), Mock(side_effect=AssertionError), review_pass=True)
    assert len(decision.alerts) == 1
    frame, result = decision.alerts[0]
    assert frame is photos[1] and result['bbox'] == [210, 160, 250, 200]
    assert result['review_reason'] == 'Multiple photos, mixed readings'
    assert result['blur_warning'] is False
    assert not pipeline.finish_reviews('road')


@pytest.mark.parametrize('two_bikes,flat,expected', [(True, False, 0), (False, True, 0), (False, False, 1)])
def test_single_frame_requires_a_visible_head_and_unambiguous_bike(gate, two_bikes, flat, expected):
    pipeline = RiderPipeline(gate)
    sample = pair(0, 0)
    if not flat:
        sample.wide_frame[160:200, 150:190] = np.arange(40, dtype=np.uint8)[None, :, None] + 100
    gate.detect_motorcycles.side_effect = lambda _: [bike(), bike()] if two_bikes else [bike()]
    assert not pipeline.analyze(sample, lambda _: [head()], review_pass=True).alerts
    alerts = pipeline.finish_reviews('road')
    assert len(alerts) == expected
    if alerts:
        assert alerts[0][0] is sample and alerts[0][1]['review_reason'] == 'Single photo'
        assert alerts[0][1]['blur_warning']
    assert not pipeline.finish_reviews('road')


@pytest.mark.parametrize('neighbors,expected', [
    ('matching', [.75, 1.25]),
    ('duplicate', []),
    ('empty', []),
    ('unrelated', []),
    ('late', []),
])
def test_single_detection_can_include_only_nearby_comparison_frames(gate, neighbors, expected):
    pipeline = RiderPipeline(gate)
    gate.detect_motorcycles.side_effect = [[], [bike()], []]
    rng = np.random.default_rng(3)
    subject = rng.integers(0, 256, (110, 80, 3), dtype=np.uint8)
    for seq in range(3):
        sample = pair(seq, 1 + (seq - 1) * (.5 if neighbors == 'late' else .25))
        x = 130 if neighbors == 'duplicate' else 130 + (seq - 1) * 10
        if seq == 1 or neighbors != 'empty':
            sample.wide_frame[160:270, x:x+80] = (
                rng.integers(0, 256, subject.shape, dtype=np.uint8)
                if seq != 1 and neighbors == 'unrelated' else subject)
        pipeline.analyze(sample, lambda _: [head()], review_pass=True)
    [(source, result)] = pipeline.finish_reviews('road')
    assert result['review_reason'] == 'Single photo'
    photos = list(encoded_views(source, result))
    assert [(p.timestamp, p.context_only) for p in photos] == [(1, False)] + [(t, True) for t in expected]


def test_neighboring_riders_keep_their_own_photos(gate):
    pipeline = RiderPipeline(gate)
    frames = [pair(i, .3*i) for i in range(3)]
    for seq, sample in enumerate(frames):
        shift = 25 * seq
        positions = (55 + shift, 265 + shift)
        gate.detect_motorcycles.side_effect = lambda _, positions=positions: [bike(x) for x in positions]
        heads = [head(x + 55, 'no_helmet' if seq == index else 'with_helmet')
                 for index, x in enumerate(positions)]
        for item in heads:
            x, y, right, bottom = item['bbox']
            sample.wide_frame[y:bottom, x:right] = np.arange(40, dtype=np.uint8)[None, :, None]
        assert not pipeline.analyze(sample, lambda _: heads, review_pass=True).alerts
    alerts = sorted(pipeline.finish_reviews('road'), key=lambda item: item[0].timestamp)
    assert len(alerts) == 2 and len({head['tracking_id'] for _, head in alerts}) == 2
    for index, (sample, rider) in enumerate(alerts):
        assert sample is frames[index]
        assert rider['bbox'][0] == (110, 345)[index]
        assert rider['motorcycle_match']['matched_motorcycle']['bbox'][0] == (55, 290)[index]


def test_empty_stages_are_published_and_invalid_frames_do_not_touch_either_model(gate):
    stages = []
    pipeline = RiderPipeline(gate, lambda _, stage, obs: stages.append((stage, obs)))
    gate.detect_motorcycles.side_effect = lambda _: []
    classify = Mock(return_value=[])
    first = pipeline.analyze(pair(7, 1), classify)
    assert first.observations == [] and stages == [('motorcycles', []), ('heads', [])]

    for seq, at in [(7, 1.1), (5, 1.2), (8, .9), (8, 1)]:
        skipped = pipeline.analyze(pair(seq, at), classify)
        assert skipped.reason == 'Duplicate frame' and not skipped.observations
    assert gate.detect_motorcycles.call_count == classify.call_count == 1
    assert len(stages) == 2
    pipeline.analyze(pair(8, 1.4), classify)
    assert len(stages) == 4


def test_conflicting_classes_and_equally_plausible_bikes_emit_invalidation_regions(gate):
    pipeline = RiderPipeline(gate)
    conflict = pipeline.process(pair(1, 1), [head(), head(label='with_helmet'),
                                             head(220, 'improper_helmet')])
    heads = [o for o in conflict.observations if o['class_name'] != 'motorcycle']
    assert {o['class_name'] for o in heads} == {'checking', 'improper_helmet'}
    for region in (o for o in heads if o['class_name'] == 'checking'):
        assert region['track_id'] is None and region['confidence'] == pytest.approx(.91)
        assert region['invalidation'] == 'class_conflict'
        assert region['bbox'] == [150, 160, 190, 200]
    gate.detect_motorcycles.side_effect = lambda _: [bike(), bike()]
    ambiguous = pipeline.process(pair(2, 1.2), [head()])
    assert ambiguous.observations[-1] == {'track_id': None, 'parent_id': None,
                                           'class_name': 'checking', 'bbox': [150, 160, 190, 200],
                                           'confidence': .91, 'observed_class': 'no_helmet',
                                           'invalidation': 'ambiguous_parent'}
    assert all(o['class_name'] == 'motorcycle' for o in ambiguous.overlays)
    assert not ambiguous.alerts


def test_nested_conflicting_classes_cannot_start_a_display_head(gate):
    large = dict(head(label='with_helmet'), bbox=[137, 149, 215, 216])
    decision = RiderPipeline(gate).process(pair(1, 0), [large, head()])
    assert {o['class_name'] for o in decision.observations} == {'motorcycle', 'checking'}
    assert all(o['track_id'] is None for o in decision.observations[1:])


def test_new_run_cannot_inherit_motion_from_a_reused_detector(gate):
    first_run = RiderPipeline(gate)
    first_run.process(pair(1, 0), [head()])
    first_run.process(pair(2, .4), [head()])
    second_run = RiderPipeline(gate).process(pair(1, 0), [head()])
    assert second_run.overlays[0]['_motion_observations'] == 1
    assert second_run.overlays[0]['_motion_confirmed'] is False


def test_reconnect_drops_prior_motion_and_head_evidence_only_for_its_camera(gate):
    pipeline = RiderPipeline(gate)

    def sample(seq, at, generation, x, camera='road'):
        gate.detect_motorcycles.side_effect = lambda _: [bike(x)]
        return pipeline.process(pair(seq, at, generation, camera), [head(x + 40)])

    first = sample(101, 10, 8, 100)
    old_bike, old_rider = [o['track_id'] for o in first.observations]
    sample(102, 10.4, 8, 160)
    other = sample(17, 10.4, 1, 100, 'other').observations
    reconnected = sample(1, 10.8, 9, 220)
    assert not reconnected.alerts
    assert reconnected.overlays[0]['_motion_observations'] == 1
    assert {old_bike, old_rider}.isdisjoint(o['track_id'] for o in reconnected.observations)
    assert ('road', int(old_bike)) not in gate._motion_histories
    assert old_rider not in pipeline.tracker._tracks['road']
    stale = sample(103, 11, 8, 230)
    assert stale.reason == 'Duplicate frame' and not stale.observations
    second = sample(2, 11.2, 9, 280)
    assert not second.alerts
    assert [o['track_id'] for o in second.observations] == [o['track_id'] for o in reconnected.observations]
    assert sample(18, 10.8, 1, 120, 'other').observations[1]['track_id'] == other[1]['track_id']


def test_helmet_failure_preserves_early_publication_but_cannot_count_as_a_head_sample(gate):
    stages = []
    pipeline = RiderPipeline(gate, lambda _, stage, obs: stages.append(stage))
    helmet = SimpleNamespace(process_frame=lambda _: {'detections': [head()]},
                             error='Helmet inference failed')
    with pytest.raises(RuntimeError, match='Helmet inference failed'):
        analyze_frame(pair(1, 1), helmet, pipeline)
    assert stages == ['motorcycles'] and not pipeline.history.get('road')
    assert pipeline.process(pair(1, 1.1), [head()]).reason == 'Duplicate frame'
    assert gate.detect_motorcycles.call_count == 1


def test_gate_failure_skips_helmet_and_publication(gate):
    publish = Mock()
    pipeline = RiderPipeline(gate, publish)
    classify = Mock()
    gate.error = 'Motorcycle inference failed'
    with pytest.raises(RuntimeError, match='Motorcycle inference failed'):
        pipeline.analyze(pair(1, 1), classify)
    classify.assert_not_called()
    publish.assert_not_called()
