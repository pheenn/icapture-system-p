import cv2
import numpy as np

from modules.display_tracker import DisplayTimeline


def observation(key, box, name='motorcycle', parent=None):
    return dict(track_id=key, parent_id=parent, bbox=box, class_name=name, confidence=.93)


def scene(dx=0):
    frame = np.zeros((160, 240, 3), np.uint8)
    rng = np.random.default_rng(193)
    for x, y, w, h in [(32, 78, 80, 49), (47, 38, 25, 28), (77, 35, 25, 28)]:
        patch = rng.integers(25, 240, (h, w), dtype=np.uint8)
        left, right = max(0, x + dx), min(frame.shape[1], x + dx + w)
        if left < right:
            frame[y:y + h, left:right] = patch[:, left - x - dx:right - x - dx, None]
    return frame


def bikes(dx=0):
    return [observation('1', [32 + dx, 78, 112 + dx, 127])]


def heads(dx=0, rider='no_helmet'):
    return [observation('driver', [47 + dx, 38, 72 + dx, 66], rider, '1'),
            observation('passenger', [77 + dx, 35, 102 + dx, 63], 'with_helmet', '1')]


def boxes(timeline, frame, seq, at):
    return {b['track_id']: b for b in timeline.advance(frame, seq, at)}


def test_brief_closeup_conflict_does_not_flash_a_bare_head_label():
    timeline = DisplayTimeline()
    frame = scene()
    for seq, label in enumerate(['with_helmet', 'no_helmet', 'no_helmet', 'with_helmet']):
        measured = heads(rider=label)
        if label == 'no_helmet':
            measured[0]['display_class'] = 'checking'
        timeline.observe(frame, seq, seq * .25, 'motorcycles', bikes())
        timeline.observe(frame, seq, seq * .25, 'heads', measured)
        current = boxes(timeline, frame, seq, seq * .25)
        assert current['driver']['class_name'] == ('checking' if label == 'no_helmet' else label)
        assert current['passenger']['class_name'] == 'with_helmet'


def test_single_detection_follows_each_textured_subject_through_skipped_samples():
    tracking = DisplayTimeline()
    frame = scene()
    before = frame.copy()
    tracking.observe(frame, 1, 0, 'motorcycles', bikes())
    tracking.observe(frame, 1, 0, 'heads', heads())
    assert np.array_equal(frame, before)
    for step in range(1, 21):
        frame = scene(step * 3)
        visible = boxes(tracking, frame, step + 1, step / 15)
        assert set(visible) == {'1', 'driver', 'passenger'}
        for key, x in [('1', 32), ('driver', 47), ('passenger', 77)]:
            assert abs(visible[key]['bbox'][0] - (x + step * 3)) <= 3
        assert visible['driver']['class_name'] == 'checking'
        assert visible['passenger']['class_name'] == ('checking' if step / 15 > 1 else 'with_helmet')


def test_distinct_votes_conflicts_parent_isolation_and_stopped_rider():
    tr, frame = DisplayTimeline(), scene()
    tr.observe(frame, 1, 0, 'motorcycles', bikes())
    tr.observe(frame, 1, 0, 'heads', heads())
    tr.observe(frame, 1, 0, 'heads', heads())
    assert boxes(tr, frame, 1, 0)['driver']['class_name'] == 'checking'
    tr.observe(frame, 2, .3, 'heads', heads())
    assert boxes(tr, frame, 2, .3)['driver']['class_name'] == 'no_helmet'
    conflict = observation(None, [47, 38, 72, 66], 'checking', '1')
    tr.observe(frame, 3, .4, 'heads', [conflict])
    current = boxes(tr, frame, 3, .4)
    assert current['driver']['class_name'] == 'checking'
    assert current['passenger']['class_name'] == 'with_helmet'
    tr.observe(frame, 4, .5, 'heads', heads(rider='improper_helmet'))
    assert boxes(tr, frame, 4, .5)['driver']['class_name'] == 'checking'
    tr.observe(frame, 5, .7, 'heads', heads(rider='improper_helmet'))
    assert boxes(tr, frame, 5, .7)['driver']['class_name'] == 'improper_helmet'
    tr.clear()
    assert boxes(tr, frame, 1, 0) == {}


def test_late_measurements_are_projected_from_the_original_frame_and_scaled_once():
    tr = DisplayTimeline()
    for step in range(10):
        tr.advance(scene(3 * step), step + 1, .1 * step)
    source = cv2.resize(scene(), (480, 320))
    measured = [observation('1', [64, 156, 224, 254])]
    tr.observe(source, 1, 0, 'motorcycles', measured)
    last = boxes(tr, scene(27), 10, .9)['1']['bbox']
    assert np.allclose(last, [59, 78, 139, 127], atol=3)
    tr.advance(scene(30), 100, 3.2)
    tr.observe(source, 2, .1, 'motorcycles', [observation('old', [64, 156, 224, 254])])
    assert 'old' not in boxes(tr, scene(30), 100, 3.2)


def test_small_head_uses_its_parent_briefly_and_clears_on_loss_and_reentry():
    tr = DisplayTimeline()
    def featureless_head(dx=0):
        frame = scene(dx)
        frame[:75] = 0
        return frame
    tr.observe(featureless_head(), 1, 0, 'motorcycles', bikes())
    tr.observe(featureless_head(), 1, 0, 'heads', heads()[:1])
    for step in range(1, 6):
        visible = boxes(tr, featureless_head(step * 3), step + 1, .1 * step)
        assert abs(visible['driver']['bbox'][0] - (47 + step * 3)) <= 3
    assert 'driver' not in boxes(tr, featureless_head(18), 7, .6)
    empty = np.zeros_like(scene())
    for step in range(1, 10):
        tr.advance(empty, 7 + step, .6 + step / 10)
    assert boxes(tr, empty, 16, 1.5) == {}
    tr.observe(scene(), 17, 1.6, 'motorcycles', bikes())
    tr.observe(scene(), 17, 1.6, 'heads', heads())
    assert boxes(tr, scene(), 17, 1.6)['driver']['class_name'] == 'checking'


def test_new_detector_identity_replaces_a_coincident_prediction_and_its_rider_votes():
    tr, frame = DisplayTimeline(), scene()
    for seq, at in ((1, 0), (2, .3)):
        tr.observe(frame, seq, at, 'motorcycles', bikes())
        tr.observe(frame, seq, at, 'heads', heads()[:1])
        boxes(tr, frame, seq, at)
    tr.observe(frame, 3, .6, 'motorcycles', [dict(bikes()[0], track_id='new')])
    tr.observe(frame, 3, .6, 'heads', [dict(heads()[0], parent_id='new')])
    current = tr.advance(frame, 3, .6)
    assert [b['track_id'] for b in current] == ['new', 'driver']
    assert current[1]['class_name'] == 'checking'


def test_visible_exit_or_reused_bike_id_clears_attached_head_boxes_immediately():
    tr, frame = DisplayTimeline(), scene()
    tr.observe(frame, 1, 0, 'motorcycles', bikes())
    tr.observe(frame, 1, 0, 'heads', heads())
    tr.observe(frame, 2, .25, 'motorcycles', [observation('1', [161, 79, 239, 128])])
    assert set(boxes(tr, frame, 2, .25)) == {'1'}


def test_repeated_measured_misses_retire_a_box_following_background_texture():
    tr, frame = DisplayTimeline(), scene()
    tr.observe(frame, 1, 0, 'motorcycles', bikes())
    for step in range(1, 19):
        at = step / 10
        if step % 4 == 0:
            tr.observe(frame, step + 1, at, 'motorcycles', [])
        current = boxes(tr, frame, step + 1, at)
        if step < 10:
            assert '1' in current
    assert current == {}


def test_parent_correction_moves_a_head_without_its_own_flow():
    tr = DisplayTimeline()
    for i in range(3):
        image = np.zeros_like(scene())
        tr.observe(image, i + 1, i * .2, 'motorcycles', bikes(i * 16))
        if i == 0:
            tr.observe(image, 1, 0, 'heads', heads()[:1])
        assert boxes(tr, image, i + 1, i * .2)['driver']['bbox'][0] == 47 + i * 16


def test_persistent_class_conflict_keeps_location_but_ambiguous_parent_retires_head():
    tr, image = DisplayTimeline(), scene()
    tr.observe(image, 1, 0, 'motorcycles', bikes())
    tr.observe(image, 1, 0, 'heads', heads()[:1])
    region = dict(heads()[0], track_id=None, invalidation='class_conflict')
    for i in range(1, 10):
        at = i * .2
        tr.observe(image, i + 1, at, 'motorcycles', bikes())
        tr.observe(image, i + 1, at, 'heads', [region])
        assert boxes(tr, image, i + 1, at)['driver']['class_name'] == 'checking'
    tr.observe(image, 11, 2, 'heads', [dict(region, invalidation='ambiguous_parent')])
    assert 'driver' not in boxes(tr, image, 11, 2)
