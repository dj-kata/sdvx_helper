"""Independent collection-title geometry, identity and route regressions."""
import random
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

import numpy as np
from PIL import Image, ImageDraw

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Route, Walk
from tools.select_collection_simulate import frame


def title_panel(seed, *, boxed=True, color=(220, 220, 220), wide=False,
                x_shift=0, y_shift=0, long=False, touching=False):
    """Synthetic row shading and invented strokes; no actual UI image/font."""
    width, height = 408, 42
    y, x = np.indices((height, width))
    shade = (28 + y//2 + (x//90)).astype(np.uint8)
    image = Image.fromarray(np.repeat(shade[:, :, None], 3, axis=2))
    pen = ImageDraw.Draw(image)
    rng = random.Random(seed)
    last = 374 if long else 155
    step = 10 if seed % 2 else 15
    for gx in range(7+seed%5, last, step):
        top = 8+rng.randrange(0, 5)
        bottom = 29+rng.randrange(0, 4)
        pen.rectangle((gx, top, gx+2, bottom), fill=(226, 227, 225))
        pen.rectangle((gx, top+4, gx+6+rng.randrange(0, 3), top+5), fill=(226, 227, 225))
    w = 46 if wide else 24
    left = width-8-w+x_shift
    top = 15+y_shift
    if boxed:
        pen.rectangle((left, top, left+w-1, top+18), fill=(9, 10, 8))
    for ix in range(left+4, left+w-4, 8):
        pen.rectangle((ix, top+4, ix+2, top+13), fill=color)
        pen.rectangle((ix, top+4, ix+5, top+6), fill=color)
        if seed % 2:
            pen.rectangle((ix+4, top+8, ix+5, top+13), fill=color)
    if touching:
        pen.rectangle((left-7, top-3, left-1, top+15), fill=(226, 226, 226))
    return image


class BadgeAndTransition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.calibration = cap.load_calibration(root/"calibration.json")

    def observation(self, song=0, *, panel=None, scrolling=None):
        image = frame(song, 0)
        if panel is not None:
            image.paste(panel, cap.BOXES["title_right"][:2])
        if scrolling is not None:
            image.paste(scrolling, (150, 915))
        ob = cap.Detector(self.calibration).observe(image)
        self.assertEqual(ob.kind, "song", ob.reason)
        return ob

    def test_boxed_badge_position_size_color_and_resize(self):
        for seed, wide, color, x_shift, y_shift in (
            (31, False, (231, 232, 232), 0, 0),
            (28, False, (213, 213, 213), -4, 1),
            (19, True, (45, 235, 87), 3, -1),
        ):
            panel = title_panel(seed, color=color, wide=wide,
                                x_shift=x_shift, y_shift=y_shift)
            for candidate in (panel, panel.resize((394, 40), Image.Resampling.BILINEAR)
                              .resize(panel.size, Image.Resampling.BILINEAR)):
                with self.subTest(seed=seed, native=candidate is panel):
                    self.assertIsNotNone(cap._detached_right_badge(candidate))
                    ob = self.observation(panel=candidate)
                    self.assertFalse(cap._may_scroll(ob.sig.titles[2]))
                    self.assertEqual(ob.parts["title_right"].tobytes(), candidate.tobytes())

    def test_only_geometry_identifies_detached_status(self):
        # A terminal bright glyph, green word, or touching box is not
        # established to be UI. Keep it in the mask and retain edge caution.
        for candidate in (title_panel(10, boxed=False),
                          title_panel(11, boxed=False, wide=True, color=(30, 235, 85)),
                          title_panel(13, long=True),
                          title_panel(15, touching=True)):
            self.assertIsNone(cap._detached_right_badge(candidate))
            ob = self.observation(panel=candidate)
            expected = cap._text_mask(candidate.crop(cap.TITLE_BOXES[2][1]), (404, 15))
            np.testing.assert_array_equal(expected, ob.sig.titles[2])
            self.assertTrue(cap._may_scroll(ob.sig.titles[2]))

    def test_same_music_not_changed_by_box_and_no_raw_pixel_removal(self):
        before = self.observation(panel=title_panel(34))
        after = self.observation(panel=title_panel(34, wide=True, color=(30, 230, 86),
                                                  x_shift=-3, y_shift=1))
        self.assertTrue(before.sig.same_song(after.sig))
        self.assertFalse(before.sig.different_song(after.sig))
        self.assertNotEqual(before.sig.exact_key, after.sig.exact_key)
        self.assertEqual(before.sig.exact_key, cap.crop_digest(before.parts))
        self.assertEqual(after.sig.exact_key, cap.crop_digest(after.parts))

    def test_short_titles_with_boxes_require_both_panes(self):
        before = self.observation(panel=title_panel(9))
        after = self.observation(1, panel=title_panel(18, x_shift=-3))
        self.assertTrue(before.sig.different_song(after.sig))
        mixed = {**after.parts, "title_right": before.parts["title_right"]}
        wrong = cap.Signature.make(mixed)
        self.assertFalse(before.sig.different_song(wrong))
        self.assertIn("right title", before.sig.different_song_reason(wrong))
        mixed = {**after.parts, "title": before.parts["title"]}
        wrong = cap.Signature.make(mixed)
        self.assertFalse(before.sig.different_song(wrong))
        self.assertIn("left title", before.sig.different_song_reason(wrong))

    def scrolling_frames(self):
        strip = Image.new("RGB", (530, 28))
        draw = ImageDraw.Draw(strip)
        rng = random.Random(67)
        for x in range(0, 520, 6):
            draw.rectangle((x, rng.randrange(0, 8), x+2, rng.randrange(19, 28)), fill="white")
        return [self.observation(panel=title_panel(4), scrolling=strip.crop(
            (shift, 0, shift+380, 28))) for shift in range(0, 27, 3)]

    def test_static_edge_risk_and_observed_motion_are_distinct(self):
        scroll = self.scrolling_frames()
        other = self.observation(1, panel=title_panel(17))
        self.assertTrue(cap._may_scroll(scroll[0].sig.titles[0]))
        self.assertFalse(cap._may_scroll(scroll[0].sig.titles[2]))
        self.assertFalse(scroll[0].sig.different_song(other.sig))
        reason = scroll[0].sig.different_song_reason(other.sig)
        self.assertIn("left title: before", reason)
        self.assertIn("possible clipping/marquee", reason)
        self.assertNotIn("matching horizontal shift", reason)
        self.assertEqual(scroll[0].sig.text_motion(scroll[-1].sig), ("left title",))

    def test_a_single_clipped_edge_during_whitespace_is_not_clear_text(self):
        middle = np.zeros((14, 378), dtype=np.int16)
        middle[3:11, 100:103] = 140
        middle[2:10, 125:130] = 140
        for edge, section in (("left", slice(0, 5)), ("right", slice(-5, None))):
            clipped = middle.copy()
            clipped[2:12, section] = 140
            self.assertTrue(cap._may_scroll(clipped))
            self.assertFalse(cap._different_text(clipped, middle))
            self.assertIn(edge + " edge", cap._different_text_reason(clipped, middle))

    def test_walk_does_not_send_extra_down_after_long_left(self):
        scroll = self.scrolling_frames()
        dest = self.observation(1, panel=title_panel(17))
        for moving in (False, True):
            with self.subTest(moving=moving):
                now = 0.
                keys, saves = [], []
                walk = Walk(Route("down", 2), now, clock=lambda: now)
                for seq in range(1, 60):
                    now = seq*.16
                    item = dest if keys else scroll[min(seq-1, len(scroll)-1) if moving else 0]
                    try:
                        walk.frame(item, generation=1, sequence=seq, timestamp=now,
                                   save=lambda ob:saves.append(ob) or "saved", tap=keys.append)
                    except Halt:
                        break
                    if walk.done:
                        break
                self.assertFalse(walk.completed)
                self.assertEqual((keys, len(saves)), (["DOWN"], 1))
                self.assertIn("left title", walk.reason)
                self.assertEqual("matching horizontal shift" in walk.reason, moving)


if __name__ == "__main__":
    unittest.main()
