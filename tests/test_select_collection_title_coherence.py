"""Complete synthetic title masks and virtual publications; no captured game assets."""
import unittest
from dataclasses import replace
from types import SimpleNamespace

from tests import test_select_collection_live_transition as live
from tests.select_collection_test_support import strokes
from tools import select_collection_capture as cap
from tools.select_collection_route import Point, Route


def copy_pane(target, source, index):
    name, (left, top, right, bottom) = cap.TITLE_BOXES[index]
    x, y, _, _ = cap.BOXES[name.removesuffix(".png")]
    box = x+left, y+top, x+right, y+bottom
    target.paste(source.crop(box), box[:2])


class DownTitleCoherence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.Movements.setUpClass()

    def scenario(self, stale, *, complete=True):
        run = live.Movements()
        self.addCleanup(run.doCleanups)
        old, new, later = run.images
        target = new.copy()
        copy_pane(target, old, stale)
        if not complete:
            # A clipped left pane can be unverified rather than old: it
            # cannot establish a positive mixed-title contradiction.
            target.paste(strokes(299,380,28,long=True).crop((0,0,380,28)),(150,915))
        run.images = [old, new, later, target]
        return run

    def test_unresolved_mixed_titles_never_commit_either_orientation(self):
        for stale in (0,2):
            with self.subTest(stale=stale):
                run = self.scenario(stale)
                count, reason = run.drive([3])
                self.assertEqual(count,1,reason)
                before, after = [run.detector.observe(im).sig for im in (run.images[0],run.images[3])]
                self.assertEqual(before.mixed_fixed_titles(after),
                                 ("same","different") if stale == 0 else ("different","same"))
                # A stale right-side row additionally contradicts the
                # expected retained row. Preserve that stronger old veto.
                self.assertTrue(any(f["status"] in ("mixed_titles","contradiction") for f in run.frames))
                self.assertTrue(all(f["pin"] is None for f in run.frames))
                self.assertIsNone(run.end["pin"])

    def test_transient_mixed_frame_cannot_supply_destination_pin_or_stability(self):
        run = self.scenario(0)
        self.assertEqual(run.drive([3,1]),(2,"count_limit"))
        mixed = [f for f in run.frames if f["status"]=="mixed_titles"]
        self.assertTrue(mixed)
        self.assertTrue(all(f["pin"] is None for f in mixed))
        self.assertGreater(run.end["pin"]["sequence"],mixed[0]["sequence"])
        self.assertEqual(run.end["first_valid"]["sequence"],run.end["pin"]["sequence"])

    def test_right_row_contradiction_survives_later_coherent_titles(self):
        run = self.scenario(2)
        count, reason = run.drive([3,1])
        self.assertEqual(count,1,reason)
        self.assertIn("conflict",reason)

    def test_final_gate_holds_without_an_art_arrival_link(self):
        run = self.scenario(0)
        before, mixed = [run.detector.observe(im) for im in (run.images[0],run.images[3])]
        route = Route("down",2)
        route.last = replace(Point.from_observation(before),row_stable=True)
        route.starts = [route.last]
        route.waiting = "DOWN"
        route._next_titles_stationary = route._next_adjacent_consistent = True
        route._next_row_stable = route._next_above_consistent = route._next_two_consistent = True
        self.assertIsNone(route.step(mixed))
        self.assertEqual(route.adjacency_outcome,"mixed_titles")
        self.assertEqual(len(route.starts),1)
        self.assertEqual(route.waiting,"DOWN")

    def test_fixed_same_artist_does_not_veto_clean_song_change(self):
        run = self.scenario(0)
        old, new = run.images[:2]
        self.assertEqual(run.detector.observe(old).sig.mixed_fixed_titles(run.detector.observe(new).sig),())
        self.assertEqual(run.drive([1]),(2,"count_limit"))

    def test_scroll_history_and_incomplete_panes_do_not_create_mixed_veto(self):
        run = self.scenario(2,complete=False)
        a, b = [run.detector.observe(im).sig for im in (run.images[0],run.images[3])]
        self.assertEqual(a.mixed_fixed_titles(b),())
        run = self.scenario(0)
        a, b = [run.detector.observe(im).sig for im in (run.images[0],run.images[3])]
        self.assertEqual(a.mixed_fixed_titles(b),("same","different"))
        known_scroll = SimpleNamespace(panes=tuple(SimpleNamespace(scroll_history=i==0) for i in range(3)))
        self.assertEqual(a.mixed_fixed_titles(b,source_panes=known_scroll),())


if __name__ == "__main__":
    unittest.main()
