"""Independent synthetic checks for an operation-scoped stationary arrival."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tests.select_collection_test_support import neighbor
from tests.test_select_collection_tracked_route import Track
from tools.select_collection_route import Halt, Point, Route
from tools.select_collection_start import InitialSelection


class StationaryArrival(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector

    def frame(self, slot, offset=0, *, row=True, artist=False, song=False):
        with patch.object(live, 'phases', return_value=(offset, offset, offset)):
            image = live.picture(0, slot, 0, different_artist=artist, different_title=song)
        if row:
            image = neighbor(image, live.picture(1, 0, 0), 174)
        return image

    def observation(self, *args, **kwargs):
        ob = self.detector.observe(self.frame(*args, **kwargs))
        self.assertEqual(ob.kind, 'song')
        return ob

    def setup_route(self, *, origin=True):
        route = Route('all', 1)
        src = self.observation(0, 0)
        dst = self.observation(1, 70)
        route.last = replace(Point.from_observation(src), tracking_identity=object(), row_stable=True)
        route.starts = [route.last]
        route.visited = {0: route.last}
        route.waiting = 'RIGHT'
        route.before_arrow('RIGHT', src, generation=1, sequence=10, at=1.)
        identity = object()
        route.observe_arrival(dst, generation=1, sequence=11, at=1.10,
                              after=1.01, identity=identity, origin=origin)
        return route, dst, identity

    def feed(self, route, observations, identity):
        for i, ob in enumerate(observations):
            route.observe_arrival(ob, generation=1, sequence=12+i,
                                  at=1.20 + .15*i, after=1.01, identity=identity)

    def decide(self, route, ob, identity, tracking=None):
        route._next_titles_stationary = True
        route._next_adjacent_consistent = True
        route._next_row_stable = True
        return route.step(ob, tracking=tracking, candidate_identity=identity)

    def test_stationary_destination_uses_own_identity_and_rows(self):
        route, dst, identity = self.setup_route()
        self.assertTrue(route._arrow_witness.horizontal)
        self.feed(route, [dst]*4, identity)
        self.assertEqual(self.decide(route, dst, identity), (True, 'RIGHT'))
        self.assertIs(route.last.static_arrival_identity, identity)
        self.assertIsNone(route.last.tracking_identity)
        self.assertIn(identity, route._used_tracking_identities)

    def test_missing_or_wrong_candidate_never_bridges(self):
        for origin, wrong in ((False, False), (True, True)):
            with self.subTest(origin=origin, wrong=wrong):
                route, dst, identity = self.setup_route(origin=origin)
                self.feed(route, [dst]*4, identity)
                candidate = object() if wrong else identity
                point = replace(Point.from_observation(dst), static_arrival_identity=candidate)
                self.assertIsNone(route._arrival_link(point))
                # Remove the independent prior moving/stationary path to
                # isolate the missing candidate proof.
                route.last = replace(route.last, tracking_identity=None)
                with self.assertRaises(Halt):
                    self.decide(route, dst, candidate)

    def test_intermediate_motion_cannot_be_erased_by_return(self):
        for offset in (71, 90):
            with self.subTest(offset=offset):
                route, dst, identity = self.setup_route()
                moved = self.observation(1, offset)
                self.feed(route, [dst, moved, dst, dst], identity)
                self.assertIsNotNone(route._arrow_witness.static_failure)
                with self.assertRaisesRegex(Halt, 'stationary arrival proof lost'):
                    self.decide(route, dst, identity)

    def test_intermediate_row_loss_cannot_be_erased_by_return(self):
        route, dst, identity = self.setup_route()
        self.feed(route, [replace(dst, adjacent_below=None), dst, dst, dst], identity)
        self.assertIsNotNone(route._arrow_witness.static_failure)
        with self.assertRaises(Halt):
            self.decide(route, dst, identity)

    def test_generation_change_and_gap(self):
        route, dst, identity = self.setup_route()
        with self.assertRaisesRegex(Halt, 'generation'):
            route.observe_arrival(dst, generation=2, sequence=12, at=1.2,
                                  after=1.01, identity=identity)
        route, dst, identity = self.setup_route()
        route.observe_arrival(dst, generation=1, sequence=12, at=1.52,
                              after=1.01, identity=identity)
        self.assertEqual(route._arrow_witness.static_failure, 'destination_acquisition_gap')

    def test_committed_static_requires_position_and_row_through_next_key(self):
        route, dst, identity = self.setup_route()
        self.feed(route, [dst]*4, identity)
        self.decide(route, dst, identity)
        sample = live.app.Sample(self.frame(1,70), 1, 11, 1.10, sender_new=True)
        track = InitialSelection(dst, sample)
        track.static_arrival_rows = route.last.static_arrival_rows
        self.assertTrue(track.observe(dst, 1.20, log=lambda _: None))
        for changed in (self.observation(1,71), replace(dst,adjacent_below=None),
                        self.observation(1,70,artist=True), self.observation(1,70,song=True)):
            with self.subTest(kind=changed.reason), self.assertRaisesRegex(Halt,'stationary arrival proof lost'):
                track.observe(changed, 1.25, log=lambda _: None)

    def test_ready_dynamic_candidate_can_keep_existing_direct_path(self):
        # Original source and first destination have identical text. Static
        # evidence is not allowed to suppress a genuinely ready new track.
        route = Route('all', 1)
        src, first = self.observation(0, 0), self.observation(1, 0)
        route.last = replace(Point.from_observation(src), row_stable=True)
        route.starts = [route.last]
        route.visited = {0: route.last}
        route.waiting = 'RIGHT'
        route.before_arrow('RIGHT', src, generation=1, sequence=10, at=1.)
        identity = object()
        route.observe_arrival(first, generation=1, sequence=11, at=1.10,
                              after=1.01, identity=identity, origin=True)
        current = self.observation(1, 30)
        self.feed(route, [first, current, current, current], identity)
        self.assertEqual(self.decide(route, current, identity, Track(identity, True, True)),
                         (True, 'RIGHT'))
        self.assertIs(route.last.tracking_identity, identity)
        self.assertIsNone(route.last.static_arrival_identity)


if __name__ == '__main__':
    unittest.main()
