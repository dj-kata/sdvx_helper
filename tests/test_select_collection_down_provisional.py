"""Generated publications for deferred DOWN arrival evidence, no live input."""
from dataclasses import replace
import unittest

from PIL import Image

from tests import test_select_collection_live_transition as live
from tests.select_collection_test_support import neighbor
from tests.test_select_collection_r47 import chart
from tests.test_select_collection_title_coherence import copy_pane
from tools import demo_select_propose as demo, select_collection_capture as cap
from tools.select_collection_route import Halt, Point, Route


def board(seed, levels):
    image = chart(0, 3, seed)
    slot = demo.SLOTS[3]
    image.paste(demo.levels_image(levels, slot), cap.BOXES["levels"][:2])
    image.paste(demo.difficulty_image(slot, levels[-1]), cap.BOXES["difficulty"][:2])
    # Independent artwork for each generated list entry; the outer frame
    # markers are unchanged. Draw a distinct central image and thumbnail.
    bx, by, *_ = cap.BOXES["jacket"]
    l, t, _, _ = cap.INNER
    image.paste(demo.jacket(seed).crop(cap.INNER), (bx+l, by+t))
    image.paste(image.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))
    return image


class ProvisionalDown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.Movements.setUpClass()
        cls.detector = live.Movements.detector

    def setUp(self):
        a, b, c, upper = [board(seed, levels) for seed, levels in (
            (118, (3, 8, 12, 15)), (451, (5, 10, 14, 18)),
            (918, (6, 11, 15, 17)), (727, (4, 9, 13, 16)))]
        start = neighbor(neighbor(neighbor(a, upper, -174), b, 174), c, 348)
        correct = neighbor(neighbor(b, a, -174), c, 174)
        skip = neighbor(c, b, -174)
        # Simulate a visible newcomer metadata/title and two retained
        # neighbors while the selected right-list art is still crossfading.
        mid = correct.copy()
        box = (578, 884, 724, 972)
        mid.paste(Image.blend(b.crop(box), a.crop(box), .24), box)
        mixed = correct.copy()
        copy_pane(mixed, start, 0)
        wrong_lower = neighbor(correct, a, 174)
        self.images = [start, correct, skip, mid, mixed, wrong_lower]
        self.start, self.good, self.skip, self.mid, self.mixed, self.wrong = [
            self.detector.observe(im) for im in self.images]
        self.assertTrue(all(o.kind == "song" for o in
                            (self.start, self.good, self.skip, self.mid, self.mixed, self.wrong)))

    def route(self, *, unavailable=False):
        start = replace(self.start, adjacent_two_below=None) if unavailable else self.start
        route = Route("down", 2)
        route.last = replace(Point.from_observation(start), row_stable=True)
        route.starts.append(route.last)
        route.waiting = "DOWN"
        route.before_arrow("DOWN", start, generation=1, sequence=1, at=0.)
        return route

    @staticmethod
    def offer(route, ob, seq, at, identity=None):
        route.observe_arrival(ob, generation=1, sequence=seq, at=at,
                              after=.01, identity=identity, origin=identity is not None)

    def run_driver(self, plan):
        run = live.Movements()
        self.addCleanup(run.doCleanups)
        run.images = self.images
        outcome = run.drive(plan)
        return run, outcome

    def test_timely_newcomer_pins_only_after_coherence(self):
        run, outcome = self.run_driver([3, 1])
        self.assertEqual(outcome, (2, "count_limit"))
        self.assertEqual(run.ops[-1]["row_outcome"], "verified_one_row")
        pending = [f for f in run.frames if f["status"] == "candidate"]
        self.assertTrue(pending)
        self.assertTrue(all(f["pin"] is None for f in pending))
        self.assertEqual(pending[0]["displacement"]["outcome"], "unknown")
        self.assertEqual(pending[0]["rows"]["expected"]["result"], "unverified")
        self.assertLess(pending[0]["ms"], run.end["pin"]["ms"])
        self.assertLessEqual(run.end["pin"]["ms"], 400)
        self.assertEqual(run.end["pin"], run.end["first_valid"])
        self.assertGreaterEqual(run.end["settled_ms"]-run.end["pin"]["ms"], 600)

    def test_persistent_uncertain_newcomer_never_saves_or_pins(self):
        run, outcome = self.run_driver([3])
        self.assertEqual(outcome[0], 1)
        self.assertIn("arrival expired", outcome[1])
        self.assertIsNone(run.end["pin"])
        self.assertIsNone(run.end["first_valid"])
        self.assertEqual(run.end["link"], "arrival_expired")
        self.assertEqual(run.ops[-1]["row_outcome"], "unverified")

    def test_exact_pre_key_deadline_and_no_repin_or_late_fallback(self):
        for at in (.399, .400, .401, .450):
            with self.subTest(at=at):
                route = self.route()
                self.offer(route, self.mid, 2, .13)
                w = route._arrow_witness
                provisional = getattr(w, "down_provisional", None)
                self.assertIsNotNone(provisional)
                first = provisional.copy()
                self.assertEqual(w.down_status, "candidate")
                self.assertFalse(w.arrived)
                self.assertIsNone(w.first)
                # A second ambiguous frame cannot restart the witness or
                # change the stored first-departure identity/time.
                self.offer(route, self.mid, 3, .28)
                self.assertEqual(w.down_provisional, first)
                self.assertEqual(w.at, 0.)
                if at <= .40:
                    self.offer(route, self.good, 4, at, identity=7)
                    self.assertEqual((w.down_status, w.identity, w.jacket_first_sequence),
                                     ("destination", 7, 4))
                else:
                    with self.assertRaisesRegex(Halt, "arrival expired"):
                        self.offer(route, self.good, 4, at, identity=7)
                    self.assertFalse(w.arrived)
                    self.assertIsNone(w.first)
                    self.assertIsNone(w.rows)
                    # Even a direct stable route step is not an alternate
                    # positive path past the missing timely reference.
                    with self.assertRaisesRegex(Halt, "reference unestablished"):
                        route.step(self.good, candidate_identity=7)

    def test_retained_skip_conflict_and_mixed_are_not_cleared(self):
        for bad, attribute in ((2, "skip"), (5, "conflict")):
            with self.subTest(bad=bad):
                run, outcome = self.run_driver([3, bad, 1])
                self.assertEqual(outcome[0], 1)
                self.assertIsNotNone(run.end[attribute])
                self.assertNotEqual(run.ops[-1]["row_outcome"], "verified_one_row")
        run, outcome = self.run_driver([3, 4, 1])
        self.assertEqual(outcome, (2, "count_limit"))
        self.assertTrue(any(f["status"] == "mixed_titles" and f["pin"] is None
                            for f in run.frames))

    def test_genuinely_unavailable_source_retains_ordinary_fallback(self):
        route = self.route(unavailable=True)
        self.offer(route, self.mid, 2, .18, identity=7)
        w = route._arrow_witness
        self.assertFalse(w.jackets.distinct)
        self.assertEqual(w.jackets.outcome, "fallback")
        self.assertIsNone(getattr(w, "down_provisional", None))
        self.assertEqual((w.down_status, w.identity), ("destination", 7))

    def test_late_mixed_frame_keeps_both_vetoes(self):
        route = self.route()
        self.offer(route, self.mid, 2, .20)
        w = route._arrow_witness
        first = getattr(w, "down_provisional", None)
        self.assertIsNotNone(first)
        with self.assertRaisesRegex(Halt, "arrival expired"):
            self.offer(route, self.mixed, 3, .42)
        self.assertEqual(w.down_status, "mixed_titles")
        self.assertEqual(w.link_reason, "arrival_expired")
        self.assertIsNone(w.first)
        self.assertIsNone(w.rows)
        self.assertEqual(w.down_provisional, first)

    def test_deferred_direct_step_cannot_supply_ordinary_commit(self):
        route = self.route()
        self.offer(route, self.mid, 2, .21)
        self.assertIsNone(route.step(self.mid))
        self.assertEqual(len(route.starts), 1)
        self.assertEqual(route.waiting, "DOWN")


if __name__ == "__main__":
    unittest.main()
