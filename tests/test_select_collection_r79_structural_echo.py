"""A confirmed source-frame contradiction cannot be redeemed by a later match."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests import test_select_collection_continuous_driver as live
from tests import test_select_collection_r73_horizontal as intervals
from tests import test_select_collection_r33 as variant
from tests.select_collection_test_support import scene
from tests.select_collection_test_support import neighbor
from tests.test_select_collection_tracked_route import Track
from tools.select_collection_route import Halt, Point, Route


class StructuralEcho(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        intervals.HorizontalIntervals.setUpClass()
        cls.detector = intervals.HorizontalIntervals.detector

    initial = intervals.HorizontalIntervals.initial
    arrive = intervals.HorizontalIntervals.arrive

    def frame(self, slot, offset=0, *, upper=57, lower=111, level_change=None):
        image = intervals.HorizontalIntervals.frame(self, slot, offset, row=False)
        if upper is not None:
            image = neighbor(image, scene(1, upper), -174)
        if lower is not None:
            image = neighbor(image, scene(1, lower), 174)
        if level_change is not None:
            # Render actual synthetic level digits; do not mock OCR output.
            levels = list(live.demo.LEVELS)
            index, value = level_change
            levels[index] = value
            image.paste(live.demo.levels_image(levels, live.demo.SLOTS[slot]), (24, 1040))
        return image

    def observation(self, *args, **kwargs):
        result = self.detector.observe(self.frame(*args, **kwargs))
        self.assertEqual(result.kind, "song", result.reason)
        return result

    def decide(self, route, dst, identity):
        route._next_above_consistent = True
        return intervals.HorizontalIntervals.decide(self, route, dst, identity)

    def test_each_retained_neighbor_vetoes_even_exact_endpoint(self):
        for name, changes in (("adjacent_above", {"upper": 194}),
                              ("adjacent_below", {"lower": 231})):
            with self.subTest(name=name):
                route = self.initial()
                echo = self.observation(0, 252, **changes)
                dest = self.observation(1, 216)
                self.assertTrue(route.last.sig.same_song(dest.sig))
                identity = self.arrive(route, [echo, dest])
                w = route._arrow_witness
                conflict = w.horizontal_intervals.echo_conflict
                self.assertFalse(w.horizontal)
                self.assertEqual(conflict["failure"], "neighbor_contradiction")
                self.assertEqual(conflict["destination_sequence"], 11)
                self.assertEqual(set(conflict["row_conflicts"]), {name})
                row = conflict["row_conflicts"][name]
                self.assertEqual(row["reference_sequence"], 10)
                self.assertEqual(row["result"], "contradiction")
                self.assertIn("art_error", row)
                with self.assertRaisesRegex(Halt, "horizontal source echo continuity lost: neighbor_contradiction"):
                    self.decide(route, dest, identity)
                self.assertEqual(w.horizontal_intervals.echo_conflict, conflict)

    def test_inactive_level_change_is_read_not_guessed_and_vetoes_track(self):
        route = self.initial()
        old = route.last.levels
        echo = self.observation(0, 245, level_change=(2, old[2]-1))
        self.assertEqual(echo.levels[0], old[0])
        self.assertEqual(echo.levels[2], old[2]-1)
        dest = self.observation(1, 249)
        self.assertTrue(route.last.sig.tracked_song_matches(dest.sig))
        identity = self.arrive(route, [echo, dest])
        conflict = route._arrow_witness.horizontal_intervals.echo_conflict
        self.assertEqual(conflict["failure"], "levels_contradiction")
        self.assertEqual(conflict["level_changes"],
                         [dict(slot=2, source=old[2], observed=old[2]-1)])
        route._next_titles_stationary = True
        route._next_adjacent_consistent = True
        route._next_above_consistent = True
        route._next_row_stable = True
        with self.assertRaisesRegex(Halt, "horizontal source echo continuity lost: levels_contradiction"):
            route.step(dest, tracking=Track(identity,True,True), candidate_identity=identity)

    def test_conflict_after_unreadable_frame_retains_both_reasons(self):
        route = self.initial()
        gap = replace(self.observation(0, 235), sig=None)
        echo = self.observation(0, 250, lower=231)
        dest = self.observation(1, 263)
        identity = self.arrive(route, [gap, echo, dest])
        chain = route._arrow_witness.horizontal_intervals
        self.assertEqual(chain.failure, "unreadable_intermediate")
        self.assertEqual(chain.failure_interval["destination_sequence"], 11)
        self.assertEqual(chain.echo_conflict["destination_sequence"], 12)
        with self.assertRaisesRegex(Halt, "neighbor_contradiction"):
            self.decide(route, dest, identity)

    def test_late_conflicting_echo_does_not_extend_or_reanchor(self):
        route = self.initial()
        echo = self.observation(0, 250, upper=194)
        dest = self.observation(1, 216)
        route.observe_arrival(echo, generation=1, sequence=15, at=1.44,
                              after=1.01)
        w = route._arrow_witness
        self.assertEqual(w.link_reason, "arrival_expired")
        self.assertFalse(w.horizontal)
        self.assertIsNone(w.first)
        self.assertEqual(w.horizontal_intervals.echo_conflict["destination_sequence"], 15)
        route._next_titles_stationary = True
        route._next_adjacent_consistent = True
        route._next_above_consistent = True
        route._next_row_stable = True
        with self.assertRaisesRegex(Halt, "neighbor_contradiction"):
            route.step(dest)

    def test_missing_neighbors_cannot_be_confused_with_confirmed_conflict(self):
        route = self.initial()
        echo = self.observation(0, 250, upper=None, lower=None)
        dest = self.observation(1, 216)
        identity = self.arrive(route, [echo, dest])
        self.assertEqual(route._arrow_witness.horizontal_intervals.failure, "retained_neighbor_lost")
        self.assertIsNone(route._arrow_witness.horizontal_intervals.echo_conflict)
        self.assertEqual(self.decide(route, dest, identity), (True,"RIGHT"))

    def test_first_conflict_survives_a_second_unrelated_conflict(self):
        route = self.initial()
        echo1 = self.observation(0, 240, upper=194)
        echo2 = self.observation(0, 250, level_change=(1,live.demo.LEVELS[1]-1))
        dest = self.observation(1, 216)
        identity = self.arrive(route, [echo1,echo2,dest])
        conflict = route._arrow_witness.horizontal_intervals.echo_conflict
        self.assertEqual(conflict["destination_sequence"], 11)
        self.assertEqual(set(conflict["row_conflicts"]), {"adjacent_above"})
        self.assertEqual(conflict["level_changes"], [])
        with self.assertRaisesRegex(Halt, "neighbor_contradiction"):
            self.decide(route, dest, identity)

    def test_clean_direct_and_chained_positives_with_two_neighbors(self):
        for phase in (277, 324):
            with self.subTest(phase=phase):
                route = self.initial()
                echo, dest = self.observation(0, 260), self.observation(1, phase)
                identity = self.arrive(route,[echo,dest])
                self.assertIsNone(route._arrow_witness.horizontal_intervals.echo_conflict)
                self.assertEqual(self.decide(route,dest,identity),(True,"RIGHT"))

    def test_approved_variant_still_requires_consistent_source_echo_rows(self):
        variant.StaticVariant.setUpClass()
        references = variant.StaticVariant.first
        policy = variant.StaticVariant.policy
        rows = self.observation(2,216)
        conflict = self.observation(2,216,lower=231)
        nov = references[0]
        exh, app = (replace(o, adjacent_above=rows.adjacent_above,
                            adjacent_below=rows.adjacent_below)
                    for o in (references[2], references[3]))
        self.assertTrue(policy.establishes(exh))
        self.assertTrue(policy.establishes(app))
        for poison in (False, True):
            with self.subTest(poison=poison):
                route = Route("all",1,variant_policy=policy)
                route.last = Point.from_observation(exh,variant_anchor=True)
                first = Point.from_observation(nov,variant_anchor=True)
                route.starts = [first]
                route.visited = {0:first,2:route.last}
                route.waiting = "RIGHT"
                route.before_arrow("RIGHT",exh,generation=1,sequence=10,at=1.)
                echo = replace(exh,adjacent_below=conflict.adjacent_below) if poison else exh
                route.observe_arrival(echo,generation=1,sequence=11,at=1.10,after=1.01)
                route.observe_arrival(app,generation=1,sequence=12,at=1.20,after=1.01)
                witness = route._arrow_witness
                self.assertFalse(witness.horizontal)
                if poison:
                    self.assertEqual(witness.horizontal_intervals.echo_conflict["failure"],
                                     "neighbor_contradiction")
                    with self.assertRaisesRegex(Halt,"neighbor_contradiction"):
                        route.step(app)
                else:
                    self.assertIsNone(witness.horizontal_intervals.echo_conflict)
                    self.assertEqual(route.step(app),(True,None))
                    self.assertTrue(route.variant_authorized)

    def test_actual_auto_entry_cannot_send_next_arrow_after_structural_conflict(self):
        for poison in ("row", "levels", "clean"):
            with self.subTest(poison=poison):
                clock = live.FakeClock()
                owner = self

                class Source:
                    slot = song = 0
                    folder = False
                    sent = None
                    start_offset = 0

                    def poll(self):
                        now = clock.now
                        n = int(now*100)
                        kwargs = {}
                        if self.sent is None:
                            dx, slot = n*2, 0
                            self.start_offset = dx
                        elif self.slot == 1 and now-self.sent <= .16:
                            dx, slot = self.start_offset+32, 0
                            if poison == "row":
                                kwargs["lower"] = 231
                            elif poison == "levels":
                                kwargs["level_change"] = (2, live.demo.LEVELS[2]-1)
                        else:
                            dx, slot = self.start_offset+62+4*(self.slot-1), self.slot
                        image = owner.frame(slot,dx,**kwargs)
                        return live.app.Sample(image,1,n,now,sender_new=True)

                source = Source()

                class Keys(live.Keys):
                    def pressed(self,key):
                        return clock.now>9 if key==self.F9 else .25<=clock.now<.4

                    def tap(self,key):
                        super().tap(key)
                        source.sent=clock.now

                keys = Keys(source,clock)
                with TemporaryDirectory() as tmp, live.cap.Catalog(Path(tmp)/"captures") as catalog:
                    recorder=live.app.Recorder(catalog,"all","synthetic",log=lambda _:None)
                    try:
                        live.app.run_auto(source,self.detector,recorder,keys,mode="all",count=1,
                                          clock=clock,sleep=clock.sleep,log=lambda _:None)
                    except Halt:
                        pass
                    if poison == "clean":
                        self.assertEqual((recorder.saved,keys.taps),(4,["RIGHT"]*3))
                    else:
                        self.assertEqual((recorder.saved, keys.taps),(1,["RIGHT"]))
                        self.assertIn("horizontal source echo continuity lost",catalog.progress["stop_reason"])


if __name__ == "__main__":
    unittest.main()
