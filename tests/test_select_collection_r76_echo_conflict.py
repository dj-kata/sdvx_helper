"""Readable intermediate source contradictions must outlive endpoint matches."""
from dataclasses import replace
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests import test_select_collection_continuous_driver as live

from tests import test_select_collection_r73_horizontal as intervals
from tests.test_select_collection_tracked_route import Track
from tools.select_collection_route import Halt


class EchoConflict(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        intervals.HorizontalIntervals.setUpClass()
        cls.detector = intervals.HorizontalIntervals.detector

    frame = intervals.HorizontalIntervals.frame
    observation = intervals.HorizontalIntervals.observation
    initial = intervals.HorizontalIntervals.initial
    arrive = intervals.HorizontalIntervals.arrive
    decide = intervals.HorizontalIntervals.decide

    def test_exact_endpoint_cannot_erase_readable_artist_failure(self):
        route = self.initial()
        echo = self.observation(0, 250, artist=True)
        final = self.observation(1, 216)
        self.assertTrue(route.last.sig.same_song(final.sig))
        identity = self.arrive(route, [echo, final])
        w = route._arrow_witness
        self.assertFalse(w.horizontal)
        conflict = w.horizontal_intervals.echo_conflict
        self.assertEqual(conflict["pane"], "artist")
        self.assertEqual(conflict["destination_sequence"], 11)
        with self.assertRaisesRegex(Halt, "horizontal source echo continuity lost: artist:"):
            self.decide(route, final, identity)
        self.assertEqual(w.horizontal_intervals.echo_conflict, conflict)
        self.assertEqual(w.link_reason, "readable_source_echo_conflict")

    def test_tracked_endpoint_cannot_erase_readable_artist_failure(self):
        route = self.initial()
        echo = self.observation(0, 245, artist=True)
        final = self.observation(1, 251)
        self.assertTrue(route.last.sig.tracked_song_matches(final.sig))
        identity = self.arrive(route, [echo, final])
        w = route._arrow_witness
        self.assertFalse(w.horizontal)
        route._next_titles_stationary = True
        route._next_adjacent_consistent = True
        route._next_row_stable = True
        with self.assertRaisesRegex(Halt, "horizontal source echo continuity lost"):
            route.step(final, tracking=Track(identity, True, True), candidate_identity=identity)

    def test_missing_frame_does_not_force_echo_conflict(self):
        route = self.initial()
        echo = self.observation(0, 240)
        final = self.observation(1, 260)
        identity = self.arrive(route, [replace(echo, sig=None), final])
        self.assertIsNone(route._arrow_witness.horizontal_intervals.echo_conflict)
        self.assertEqual(self.decide(route, final, identity), (True, "RIGHT"))

    def test_poison_after_gap_remains_negative_evidence(self):
        route = self.initial()
        echo = self.observation(0, 240)
        poison = self.observation(0, 254, artist=True)
        final = self.observation(1, 260)
        identity = self.arrive(route, [replace(echo, sig=None), poison, final])
        trace = route._arrow_witness.horizontal_intervals
        self.assertEqual(trace.failure, "unreadable_intermediate")
        self.assertEqual(trace.failure_interval["destination_sequence"], 11)
        self.assertEqual(trace.echo_conflict["destination_sequence"], 12)
        with self.assertRaisesRegex(Halt, "horizontal source echo continuity lost"):
            self.decide(route, final, identity)

    def test_ordinary_direct_and_chained_positives(self):
        for destination in (280, 328):
            with self.subTest(destination=destination):
                route = self.initial()
                echo = self.observation(0, 262)
                final = self.observation(1, destination)
                identity = self.arrive(route, [echo, final])
                self.assertIsNone(route._arrow_witness.horizontal_intervals.echo_conflict)
                self.assertEqual(self.decide(route, final, identity), (True, "RIGHT"))

    def test_readable_echo_after_deadline_vetoes_without_minting_a_link(self):
        route = self.initial()
        poison = self.observation(0, 249, artist=True)
        final = self.observation(1, 216)
        route.observe_arrival(poison, generation=1, sequence=15, at=1.42,
                              after=1.01)
        w = route._arrow_witness
        self.assertTrue(w.arrived)
        self.assertIsNone(w.first)
        self.assertFalse(w.horizontal)
        self.assertEqual(w.horizontal_intervals.echo_conflict["destination_sequence"], 15)
        route._next_titles_stationary = True
        route._next_adjacent_consistent = True
        route._next_row_stable = True
        with self.assertRaisesRegex(Halt, "horizontal source echo continuity lost"):
            route.step(final)

    def test_normal_auto_stops_before_second_arrow_on_poison(self):
        # Exercise run_auto itself without a single-operation limit.  The
        # ordinary selection list presents one readable old-slot frame before
        # its new slot, with an independently altered artist in the negative.
        for poison in (False, True):
            with self.subTest(poison=poison):
                clock = live.FakeClock()
                outer = self

                class Source:
                    slot = song = 0
                    folder = False
                    sent = None
                    source_offset = 0

                    def poll(self):
                        now = clock.now
                        n = int(now * 100)
                        if self.sent is None:
                            dx = n * 2
                            slot, altered = 0, False
                            self.source_offset = dx
                        elif self.slot == 1 and now - self.sent <= .16:
                            dx = self.source_offset + 32
                            slot, altered = 0, poison
                        else:
                            dx = self.source_offset + 62 + 4 * (self.slot - 1)
                            slot, altered = self.slot, False
                        image = outer.frame(slot, dx, artist=altered)
                        return live.app.Sample(image, 1, n, now, sender_new=True)

                stream = Source()

                class Keys(live.Keys):
                    def pressed(self, key):
                        return clock.now > 9 if key == self.F9 else .25 <= clock.now < .40

                    def tap(self, key):
                        super().tap(key)
                        stream.sent = clock.now

                keys = Keys(stream, clock)
                with TemporaryDirectory() as tmp, live.cap.Catalog(Path(tmp)/"captures") as catalog:
                    recorder = live.app.Recorder(catalog, "all", "synthetic", log=lambda _: None)
                    try:
                        live.app.run_auto(stream, self.detector, recorder, keys,
                                          mode="all", count=1, clock=clock,
                                          sleep=clock.sleep, log=lambda _: None)
                    except Halt:
                        pass
                    if poison:
                        self.assertEqual((recorder.saved, keys.taps), (1, ["RIGHT"]))
                        self.assertIn("horizontal source echo continuity lost", catalog.progress["stop_reason"])
                    else:
                        self.assertEqual((recorder.saved, keys.taps), (4, ["RIGHT"]*3))

    def test_no_source_echo_is_still_an_ordinary_direct_path(self):
        route = self.initial()
        final = self.observation(1, 252)
        identity = self.arrive(route, [final])
        self.assertIsNone(route._arrow_witness.horizontal_intervals.echo_conflict)
        self.assertEqual(self.decide(route, final, identity), (True, "RIGHT"))


if __name__ == "__main__":
    unittest.main()
