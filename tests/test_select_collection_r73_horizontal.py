"""Horizontal interval evidence is local to one arrow and one acquisition chain."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tests.select_collection_test_support import neighbor

from tests import test_select_collection_r66_stationary as stationary
from tools.select_collection_route import Halt, Point, Route


class HorizontalIntervals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stationary.StationaryArrival.setUpClass()
        cls.detector = stationary.StationaryArrival.detector

    frame = stationary.StationaryArrival.frame
    observation = stationary.StationaryArrival.observation

    def initial(self):
        route = Route("all", 1)
        source = self.observation(0, 216)
        route.last = replace(Point.from_observation(source), tracking_identity=object(), row_stable=True)
        route.starts = [route.last]
        route.visited = {0: route.last}
        route.waiting = "RIGHT"
        route.before_arrow("RIGHT", source, generation=1, sequence=10, at=1.)
        return route

    def arrive(self, route, observations, *, generation=1, start=11):
        identity = object()
        for i, ob in enumerate(observations):
            route.observe_arrival(ob, generation=generation, sequence=start+i,
                                  at=1.10 + .075*i, after=1.01,
                                  identity=identity, origin=ob.slot == 1)
        return identity

    def decide(self, route, dst, identity):
        for seq, at in ((100, 1.40), (101, 1.55), (102, 1.70)):
            route.observe_arrival(dst, generation=1, sequence=seq, at=at, after=1.01,
                                  identity=identity)
        route._next_titles_stationary = True
        route._next_adjacent_consistent = True
        route._next_row_stable = True
        return route.step(dst, candidate_identity=identity)

    def test_three_independent_panes_can_bridge_without_combining_crops(self):
        route = self.initial()
        echo, dest = self.observation(0, 261), self.observation(1, 328)
        self.assertFalse(route.last.sig.transition_song_matches(dest.sig))
        identity = self.arrive(route, [echo, dest])
        w = route._arrow_witness
        self.assertTrue(w.horizontal)
        self.assertTrue(w.horizontal_intervals.chained)
        self.assertEqual(w.horizontal_intervals.echoes, 1)
        self.assertEqual(w.static_frames, 1)  # NOV never counts as ADV stability.
        self.assertEqual(self.decide(route, dest, identity), (True, "RIGHT"))
        self.assertTrue(w.decision["chained_bridge"])

    def test_different_pane_motion_is_independent(self):
        route = self.initial()

        def observation(slot, offsets):
            with patch.object(live, "phases", return_value=offsets):
                image = live.picture(0, slot, 0)
            image = neighbor(image, live.picture(1, 0, 0), 174)
            result = self.detector.observe(image)
            self.assertEqual(result.kind, "song")
            return result

        echo = observation(0, (261, 245, 216))
        dest = observation(1, (328, 280, 283))
        identity = self.arrive(route, [echo, dest])
        witness = route._arrow_witness
        self.assertTrue(witness.horizontal_intervals.chained)
        panes = witness.horizontal_intervals.latest["panes"]
        self.assertEqual([p["dx"] for p in panes.values()], [67, 35, 67])
        self.assertEqual(self.decide(route, dest, identity), (True, "RIGHT"))

    def test_different_pane_or_unreadable_frame_cannot_be_bridged(self):
        echo, dest = self.observation(0, 261), self.observation(1, 328)
        for intermediate in (
            [self.observation(0, 261, artist=True)],
            [replace(echo, sig=None), echo],
            [self.observation(0, 261, row=False)],
            [echo, self.observation(0, 240)],
        ):
            with self.subTest(intermediate=len(intermediate), first=intermediate[0].slot):
                route = self.initial()
                identity = self.arrive(route, [*intermediate, dest])
                self.assertFalse(route._arrow_witness.horizontal)
                self.assertIsNotNone(route._arrow_witness.horizontal_intervals.failure)
                with self.assertRaises(Halt):
                    self.decide(route, dest, identity)

    def test_new_operation_does_not_reuse_old_echo(self):
        route = self.initial()
        echo, dest = self.observation(0, 261), self.observation(1, 328)
        self.arrive(route, [echo])
        route.before_arrow("RIGHT", self.observation(0, 216), generation=1, sequence=10, at=1.)
        identity = self.arrive(route, [dest])
        self.assertFalse(route._arrow_witness.horizontal)
        with self.assertRaises(Halt):
            self.decide(route, dest, identity)

    def test_cached_echo_is_not_counted_and_generation_change_stops(self):
        route = self.initial()
        echo = self.observation(0, 261)
        self.arrive(route, [echo])
        route.observe_arrival(echo, generation=1, sequence=11, at=1.10, after=1.01)
        self.assertEqual(route._arrow_witness.horizontal_intervals.echoes, 1)
        with self.assertRaisesRegex(Halt, "generation"):
            self.arrive(route, [self.observation(1, 328)], start=12, generation=2)

    def test_ordinary_direct_path_without_echo_remains_available(self):
        route = self.initial()
        dest = self.observation(1, 260)
        identity = self.arrive(route, [dest])
        self.assertTrue(route._arrow_witness.horizontal)
        self.assertFalse(route._arrow_witness.horizontal_intervals.chained)
        self.assertEqual(self.decide(route, dest, identity), (True, "RIGHT"))


if __name__ == "__main__":
    unittest.main()
