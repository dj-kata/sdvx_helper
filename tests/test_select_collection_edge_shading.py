"""Generated corner illumination, glyphs reaching the margin and stroke faults."""
import unittest
from types import SimpleNamespace

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools.select_collection_start import _outline_difference, digit_failures
from tools.select_propose_image import DIGIT_X, SLOTS, digit_crop


def glyph(number):
    return digit_crop(demo.levels_image((number, None, None, None), "nov"), "nov", "ones")


def shade(mask, strength):
    y, x = np.indices(mask.shape)
    return np.maximum(mask, strength * np.clip(1 - x/6 - y/5, 0, 1))


class EdgeShading(unittest.TestCase):
    def test_bidirectional_corner_gradient_all_digits_and_corners(self):
        for digit in range(10):
            plain = glyph(digit)
            for rotation in range(4):
                a, b = (np.rot90(shade(plain, level), rotation) for level in (.25, .4))
                with self.subTest(digit=digit, rotation=rotation):
                    self.assertIsNone(_outline_difference(a, b))
                    self.assertIsNone(_outline_difference(b, a))

    def test_all_slots_and_both_places(self):
        levels = (9, 11, 17, 20)
        for slot, name in enumerate(SLOTS):
            def sample(strength):
                panel = demo.levels_image(levels, name)
                for x in (DIGIT_X[slot], DIGIT_X[slot] + 27):
                    values = shade(np.zeros((6, 7)), strength)
                    patch = Image.fromarray((155 + 85 * values).astype("uint8"))
                    panel.paste(patch.convert("RGB"), (x, 20))
                return SimpleNamespace(slot=slot, levels=levels, parts={"levels": panel})
            self.assertFalse(digit_failures(sample(.25), sample(.4)))

    def test_substitution_or_shift_despite_matching_shading(self):
        for old, new in ((0, 6), (0, 8), (6, 8), (1, 7)):
            a, b = shade(glyph(old), .3), shade(glyph(new), .4)
            self.assertIsNotNone(_outline_difference(a, b))
            self.assertIsNotNone(_outline_difference(b, a))
            self.assertIsNotNone(_outline_difference(a, np.roll(a, 1, axis=1)))

    def test_border_stroke_cannot_be_added_removed_or_cut(self):
        a, b = (shade(glyph(8), level) for level in (.25, .4))
        a[21:25, :9] = 1
        self.assertIsNotNone(_outline_difference(a, b))
        self.assertIsNotNone(_outline_difference(b, a))
        b[21:25, :9] = 1
        b[23, 0] = 0
        self.assertIsNotNone(_outline_difference(a, b))

    def test_isolated_dim_spot_or_opposing_change_rejects_whole_pair(self):
        a, b = (shade(glyph(3), level) for level in (.25, .4))
        for y, x in ((25, 0), (0, 24), (9, 16)):
            defect = b.copy()
            defect[y, x] = a[y, x] + .1
            self.assertIsNotNone(_outline_difference(a, defect))
        b[1, 1] = a[1, 1] - .05
        self.assertIsNotNone(_outline_difference(a, b))

    def test_flat_block_or_unconnected_interior_patch_has_no_edge_support(self):
        a = glyph(5)
        b = a.copy()
        b[:5, :5] = .2
        self.assertIsNotNone(_outline_difference(a, b))
        self.assertIsNotNone(_outline_difference(a, np.roll(shade(a, .4) - a, (3, 5), (0, 1)) + a))
