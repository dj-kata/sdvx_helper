"""Synthetic regressions for partially cropped status fields.

Generated strokes, shading and scenes; no captured graphics or game input.
"""
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image, ImageDraw

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Route, Walk
from tools.select_collection_simulate import frame


def panel(seed=5, *, top=10, width=70, backing=True, touched=False,
          color=(20, 195, 30), main=True, edge=True, full_title=False):
    """Render invented title strokes and a dark field extending outside ROI."""
    height, raster_width = 42, 408
    left = raster_width-width
    y, x = np.indices((height, raster_width+20))
    shade = (37 + y//2 + x//140).astype(np.uint8)
    image = Image.fromarray(np.repeat(shade[:, :, None], 3, axis=2))
    pen = ImageDraw.Draw(image)
    rng = random.Random(seed)
    if main:
        # Irregular, tall strokes that differ by seed and end well left.
        for gx in range(17, 170 if not full_title else left-13, 9+seed%6):
            y0, y1 = 8+rng.randrange(0, 3), 28+rng.randrange(0, 3)
            pen.rectangle((gx, y0, gx+2, y1), fill=(226, 226, 226))
            pen.rectangle((gx, y0+3, gx+6, y0+5), fill=(226, 226, 226))
    if backing:
        pen.rectangle((left-2, top-3, raster_width+15, top+16), fill=(12, 12, 12))
    # No font/template. Separated angular glyphs with varying strokes,
    # roughly half the title height and a clipped final glyph.
    for gx in range(left, raster_width+10 if edge else raster_width-9, 10):
        if gx >= raster_width-8 and not edge:
            break
        pen.rectangle((gx+2, top, gx+8, top+2), fill=color)
        pen.rectangle((gx, top+2, gx+1, top+4), fill=color)
        pen.rectangle((gx+1, top+4, gx+3, top+10), fill=color)
        pen.rectangle((gx+2, top+10, gx+8, top+12), fill=color)
        pen.rectangle((gx+6, top+4, gx+7, top+7), fill=color)
    if edge:
        pen.rectangle((raster_width-2, top+1, raster_width+3, top+3), fill=color)
    if touched:
        pen.rectangle((left-12, top+3, left-1, top+8), fill=(240, 240, 240))
    return image.crop((0, 0, raster_width, height))


class ClippedStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.calibration = cap.load_calibration(root/"calibration.json")

    def observation(self, seed, image):
        scene = frame(seed, 0)
        scene.paste(image, cap.BOXES["title_right"][:2])
        ob = cap.Detector(self.calibration).observe(scene)
        self.assertEqual(ob.kind, "song", ob.reason)
        return ob

    def no_removal(self, image):
        self.assertIsNone(cap._clipped_green_status(image))
        ob = self.observation(0, image)
        expected = cap._text_mask(image.crop(cap.TITLE_BOXES[2][1]), (404, 15))
        np.testing.assert_array_equal(ob.sig.titles[2], expected)
        self.assertTrue(cap._may_scroll(ob.sig.titles[2]))
        return ob

    def test_position_width_and_raw_pixels(self):
        for width, top in ((65, 0), (85, 8), (96, 20)):
            with self.subTest(width=width, top=top):
                image = panel(width=width, top=top)
                self.assertIsNotNone(cap._clipped_green_status(image))
                ob = self.observation(0, image)
                self.assertFalse(cap._may_scroll(ob.sig.titles[2]))
                self.assertEqual(ob.parts["title_right"].tobytes(), image.tobytes())
                self.assertEqual(ob.sig.exact_key, cap.crop_digest(ob.parts))
                # Duplicate evidence retains historical masks unchanged.
                prior = cap._collection_text_masks(ob.parts, clipped_status=False)[2]
                expected = cap._text_mask(image.crop(cap.TITLE_BOXES[2][1]), (404, 15))
                np.testing.assert_array_equal(prior, expected)

    def test_true_green_suffix_without_local_shading(self):
        self.no_removal(panel(backing=False))

    def test_touching_title_and_status_is_ambiguous(self):
        self.no_removal(panel(touched=True))

    def test_non_green_field_is_not_new_status_case(self):
        self.no_removal(panel(color=(224, 224, 224)))

    def test_green_text_over_permanent_dark_column_is_not_a_field(self):
        image = panel()
        # Preserve the green glyphs, but make the right side a permanent dark
        # column rather than a distinct shorter field.
        arr = np.asarray(image).copy()
        green = arr[:, :, 1] > 100
        for y in range(image.height):
            arr[y, 336:][~green[y, 336:]] = (12, 12, 12)
        self.no_removal(Image.fromarray(arr))

    def test_long_green_streak_is_not_multi_glyph_evidence(self):
        image = panel()
        pen = ImageDraw.Draw(image)
        pen.rectangle((338, 10, 407, 22), fill=(12, 12, 12))
        pen.rectangle((338, 10, 407, 14), fill=(20, 195, 30))
        pen.rectangle((338, 19, 407, 22), fill=(20, 195, 30))
        pen.rectangle((338, 14, 339, 19), fill=(20, 195, 30))
        self.no_removal(image)

    def test_missing_title_is_not_independent_evidence(self):
        image = panel(main=False)
        self.assertIsNone(cap._clipped_green_status(image))
        self.assertTrue(cap._may_scroll(self.observation(0, image).sig.titles[2]))

    def test_saturated_flat_green_region_is_not_glyphs(self):
        image = panel()
        ImageDraw.Draw(image).rectangle((338, 10, 407, 22), fill=(20, 195, 30))
        self.no_removal(image)

    def run_transition(self, start, end):
        now = 0.
        walk = Walk(Route("down", 2), now, clock=lambda: now)
        keys, saves = [], []
        for seq in range(1, 60):
            now = seq*.16
            try:
                walk.frame(end if keys else start, generation=1, sequence=seq, timestamp=now,
                           save=lambda ob: saves.append(ob) or "saved", tap=keys.append)
            except Halt:
                break
            if walk.done:
                break
        return walk, keys, saves

    def test_both_title_panes_still_required(self):
        a = self.observation(1, panel(5))
        b = self.observation(0, panel(92, width=86))
        self.assertTrue(a.sig.different_song(b.sig))
        walk, keys, saves = self.run_transition(a, b)
        self.assertEqual((walk.reason, keys, len(saves)), ("count_limit", ["DOWN"], 2))
        for pane in ("title", "title_right"):
            mixed = frame(0, 0)
            for name, box in cap.BOXES.items():
                mixed.paste((a if name == pane else b).parts[name], box[:2])
            mixed.paste(mixed.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))
            same = cap.Detector(self.calibration).observe(mixed)
            self.assertEqual(same.kind, "song", same.reason)
            self.assertFalse(a.sig.different_song(same.sig))
            walk, keys, saves = self.run_transition(a, same)
            self.assertFalse(walk.completed)
            self.assertEqual((keys, len(saves)), (["DOWN"], 1))

    def test_same_title_with_different_status_positions(self):
        a = self.observation(1, panel(5, top=0))
        b = self.observation(1, panel(5, top=20, width=88))
        self.assertTrue(a.sig.same_song(b.sig))
        self.assertFalse(a.sig.different_song(b.sig))

    def test_real_marquee_edges_are_not_erased(self):
        image = panel(5, touched=True)
        pen = ImageDraw.Draw(image)
        pen.rectangle((2, 8, 8, 31), fill=(240, 240, 240))
        pen.rectangle((396, 5, 407, 34), fill=(240, 240, 240))
        a = self.no_removal(image)
        b = self.observation(0, panel(49))
        self.assertFalse(a.sig.different_song(b.sig))


if __name__ == "__main__":
    unittest.main()
