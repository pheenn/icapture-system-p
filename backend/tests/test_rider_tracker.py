import unittest

from modules.rider_tracker import RiderTracker


class RiderTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = RiderTracker(
            timeout_seconds=4.0, maximum_distance_ratio=0.18)
        self.shape = (720, 1280, 3)

    @staticmethod
    def detection(bbox):
        return {'bbox': bbox, 'is_violation': True}

    def test_three_simultaneous_riders_get_distinct_ids(self):
        detections = [
            self.detection([100, 100, 180, 220]),
            self.detection([450, 110, 530, 230]),
            self.detection([850, 120, 930, 240]),
        ]

        self.tracker.assign('CAM-1', detections, self.shape, now=10.0)

        self.assertEqual(len({d['tracking_id'] for d in detections}), 3)

    def test_same_rider_keeps_id_across_nearby_frames(self):
        first = self.detection([200, 150, 300, 300])
        second = self.detection([225, 165, 335, 325])

        self.tracker.assign('CAM-1', [first], self.shape, now=10.0)
        self.tracker.assign('CAM-1', [second], self.shape, now=11.0)

        self.assertEqual(first['tracking_id'], second['tracking_id'])

    def test_clipped_motorcycle_still_has_one_rider_at_the_edge(self):
        def head(box, motorcycle):
            return dict(bbox=box, motorcycle_match=dict(matched_motorcycle=dict(
                _track_id=7, bbox=motorcycle)))
        # The bike exits right. Its box shortens abruptly, while the head
        # continues along the same trajectory in the full image.
        observations = [
            head([671, 123, 736, 206], [537, 243, 963, 571]),
            head([742, 122, 817, 214], [586, 254, 1023, 570]),
            head([850, 121, 943, 227], [659, 349, 1024, 570])]
        for i, item in enumerate(observations):
            self.tracker.assign('road', [item], (576, 1024, 3), now=6+i*.25)
        self.assertEqual(len({o['tracking_id'] for o in observations}), 1)
        away = head([450, 122, 540, 210], [659, 349, 1024, 570])
        self.tracker.assign('road', [away], (576, 1024, 3), now=6.75)
        self.assertNotEqual(away['tracking_id'], observations[-1]['tracking_id'])

    def test_expired_track_is_not_reused(self):
        first = self.detection([200, 150, 300, 300])
        later = self.detection([205, 155, 305, 305])

        self.tracker.assign('CAM-1', [first], self.shape, now=10.0)
        self.tracker.assign('CAM-1', [later], self.shape, now=15.0)

        self.assertNotEqual(first['tracking_id'], later['tracking_id'])


if __name__ == '__main__':
    unittest.main()
