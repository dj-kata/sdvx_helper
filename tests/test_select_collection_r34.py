"""Synthetic scrolling and adjacent-row transition evidence; no OS inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import random
import unittest

from PIL import Image, ImageDraw
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tests.select_collection_test_support import generated_calibration
from tools.select_collection_route import Halt, Route, Walk
from tools.select_collection_simulate import frame


from tests.select_collection_test_support import (
    add_adjacent, scene, strokes, title,
)


class R34(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = generated_calibration()

    def observe(self, im):
        ob = cap.Detector(self.cal).observe(im)
        self.assertEqual(ob.kind, "song", ob.reason)
        return ob

    def run_route(self, before, after, count=2, *, pending=None):
        now = 0.
        keys, saves = [], []
        walk = Walk(Route("down", count), now, clock=lambda: now)
        for seq in range(1, 90):
            now = seq*.16
            items = after if keys else before
            ob = items[(seq-1)%len(items)]
            if not keys and walk.pending is not None and pending is not None:
                ob = pending
            try:
                walk.frame(ob, generation=1, sequence=seq, timestamp=now,
                           save=lambda o: saves.append(o) or "saved", tap=keys.append)
            except Halt:
                break
            if walk.done:
                break
        self.assertTrue(walk.done)
        return keys, len(saves), walk.reason

    def pair(self):
        a, b = scene(0, 21, long=True), scene(1, 77)
        a = add_adjacent(a, b)
        return a, b

    def test_static_clipped_and_verified_adjacent(self):
        a, b = map(self.observe, self.pair())
        self.assertTrue(cap._may_scroll(a.sig.titles[0]))
        # The original ordinary title predicate remains conservative.
        self.assertFalse(a.sig.different_song(b.sig))
        self.assertEqual(self.run_route([a], [b]), (["DOWN"], 2, "count_limit"))

    def test_count_one_no_input(self):
        a, b = map(self.observe, self.pair())
        self.assertEqual(self.run_route([a], [b], count=1), ([], 1, "count_limit"))

    def test_missing_adjacent_structure_stays_ambiguous(self):
        a, b = scene(0, 21, long=True), scene(1, 77)
        for im in (a, add_adjacent(a, b, complete_row=False)):
            keys, saves, reason = self.run_route([self.observe(im)], [self.observe(b)])
            self.assertEqual((keys, saves), (["DOWN"], 1))
            self.assertIn("song change uncertain", reason)

    def test_skip_and_lookalike_are_not_proven(self):
        a, b = self.pair()
        skipped = scene(1, 111)
        for im in (skipped, title(b.copy(), 112)):
            keys, saves, reason = self.run_route([self.observe(a)], [self.observe(im)])
            self.assertEqual((keys, saves), (["DOWN"], 1))
            self.assertIn("song change uncertain", reason)

    def test_real_motion_does_not_authorize_long_transition(self):
        _, b = self.pair()
        moving = [self.observe(add_adjacent(scene(0, 21, long=True, shift=s), b))
                  for s in range(0, 30, 3)]
        keys, saves, reason = self.run_route(moving, [self.observe(b)])
        self.assertEqual((keys, saves), (["DOWN"], 1))
        self.assertNotEqual(reason, "count_limit")

    def test_same_song_and_shared_prefix_are_not_proven(self):
        a, b = self.pair()
        old = self.observe(a)
        new = b.copy()
        # A shared prefix in the long pane must not be treated as distinctive
        # text just because the suffix or other pane differs.
        new.paste(a.crop((150, 915, 246, 943)), (150, 915))
        ambiguous = self.observe(add_adjacent(a, new))
        keys, saves, reason = self.run_route([ambiguous], [self.observe(new)])
        self.assertEqual((keys, saves), (["DOWN"], 1))
        self.assertIn("song change uncertain", reason)
        keys, saves, reason = self.run_route([old], [old])
        self.assertEqual((keys, saves), (["DOWN"], 1))
        self.assertNotEqual(reason, "count_limit")

    def test_adjacent_loss_after_save_is_not_silently_accepted(self):
        a, b = self.pair()
        altered = add_adjacent(a, scene(1, 113))
        keys, saves, reason = self.run_route([self.observe(a)], [self.observe(b)],
                                            pending=self.observe(altered))
        self.assertEqual((keys, saves), ([], 1))
        self.assertIn("adjacent", reason)

    def test_noncontinuous_adjacent_and_common_thumbnail_do_not_corroborate(self):
        a, b = self.pair()
        alternating = add_adjacent(a, scene(1, 113))
        keys, saves, reason = self.run_route(
            [self.observe(a), self.observe(alternating)], [self.observe(b)])
        self.assertEqual((keys, saves), (["DOWN"], 1))
        self.assertIn("adjacent row unverified", reason)
        same_art = b.copy()
        same_art.paste(a.crop(cap.BOXES["jacket"]), cap.BOXES["jacket"][:2])
        same_art.paste(a.crop((578, 884, 724, 972)), (578, 884))
        before = self.observe(add_adjacent(a, same_art))
        keys, saves, reason = self.run_route([before], [self.observe(same_art)])
        self.assertEqual((keys, saves), (["DOWN"], 1))
        self.assertIn("thumbnails not independently distinct", reason)

    def test_ordinary_complete_titles_do_not_require_new_witness(self):
        # R40 retains ordinary completion when no independently observed
        # neighboring row exists.
        a, b = map(self.observe, (scene(0, 21), scene(1, 77)))
        self.assertTrue(a.sig.different_song(b.sig))
        self.assertEqual(self.run_route([a], [b]), (["DOWN"], 2, "count_limit"))

    def test_ordinary_complete_titles_reject_observed_contradiction(self):
        # R40: a known contrasting neighboring row is no longer ignored.
        a = self.observe(add_adjacent(scene(0, 21), scene(0, 113)))
        b = self.observe(scene(1, 77))
        self.assertTrue(a.sig.different_song(b.sig))
        keys, saves, reason = self.run_route([a], [b])
        self.assertEqual((keys, saves), (["DOWN"], 1))
        self.assertIn("observed row contradiction", reason)


if __name__ == "__main__":
    unittest.main()
