"""Synthetic scrolling and adjacent-row transition evidence; no OS inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import random
import unittest

from PIL import Image, ImageDraw
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Route, Walk
from tools.select_collection_simulate import frame


def strokes(seed, width, height, *, long=False):
    """Generated text-like strokes, independent of any game glyphs/frames."""
    rng = random.Random(seed)
    strip = Image.new("RGB", (width if not long else width+80, height), (28, 28, 28))
    d = ImageDraw.Draw(strip)
    x = 0 if long else rng.randrange(8, 18)
    stop = strip.width if long else min(width-18, rng.randrange(148, 235))
    while x < stop:
        top, bottom = rng.randrange(1, 9), rng.randrange(height-9, height-1)
        d.rectangle((x, top, x+rng.randrange(2, 6), bottom), fill=(225, 225, 225))
        if rng.random() < .5:
            d.rectangle((x, top+3, x+7, top+5), fill=(245, 245, 245))
        x += rng.randrange(6, 15)
    return strip


def title(scene, seed, *, long=False, shift=0):
    # Left title and the complete right title are separate evidence.
    left = strokes(seed, 380, 28, long=long)
    scene.paste(left.crop((shift, 0, shift+380, 28)), (150, 915))
    right = strokes(seed+101, 408, 30)
    scene.paste((28, 28, 28), (648, 1002, 1056, 1044))
    scene.paste(right, (648, 1007))
    return scene


def scene(song, seed, *, long=False, shift=0):
    slot = 3 if song == 0 else 2
    im = title(frame(song, slot), seed, long=long, shift=shift)
    # An invented two-tone row body and text strip boundary, independent of
    # the thumbnail itself. The narrow light band above the title is present
    # only on a known, complete row.
    im.paste((205, 215, 220), (748, 960, 1044, 1002))
    return im


def add_adjacent(before, after, *, complete_row=True):
    result = before.copy()
    result.paste(after.crop((578, 884, 724, 972)), (578, 1058))
    result.paste(after.crop((648, 1002, 1056, 1044)), (648, 1176))
    if complete_row:
        result.paste((205, 215, 220), (748, 1134, 1044, 1176))
    return result


class R34(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            demo.calibration(base)
            cls.cal = cap.load_calibration(base/"calibration.json")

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
