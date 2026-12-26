"""Paired synthetic lighting gradients, including one below the digit floor."""
from dataclasses import replace
from types import SimpleNamespace
import unittest

import numpy as np
from PIL import Image

from tests import test_select_collection_continuous_driver as live
from tests.test_select_collection_r30 import Driver
from tests.test_select_collection_r37 import smooth_pane, show
from tools import demo_select_propose as demo
from tools.select_collection_start import digit_failures
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH, DIGIT_HEIGHT, SLOTS


def panel(index=0, step=0, *, mirror=False, sparse=False, levels=demo.LEVELS):
    image = demo.levels_image(levels, SLOTS[index])
    # One corner has a threshold crossing, the other is clipped to zero.
    ramp = np.array([[164, 197, 221, 175], [224, 178, 219, 168]])
    if sparse:
        ramp = np.array([[106, 121, 171, 175], [108, 126, 174, 181]])
    dark = np.array([[86, 101, 115, 120], [99, 106, 123, 124]])
    for side, values in enumerate((ramp, dark)):
        x = DIGIT_X[index] + (2 * DIGIT_WIDTH - 4 if side ^ mirror else 0)
        patch = Image.fromarray((values + step).astype("uint8")).convert("RGB")
        image.paste(patch, (x, 20))
    return image


def compare(a, b, slot=0, levels=demo.LEVELS):
    def obs(image):
        return SimpleNamespace(parts={"levels": image}, slot=slot, levels=levels)
    return digit_failures(obs(a), obs(b))


class PanelShading(unittest.TestCase):
    def test_both_places_all_slots_and_directions(self):
        for index in range(4):
            for mirror in (True, False):
                for sparse in (True, False):
                    a = panel(index, mirror=mirror, sparse=sparse)
                    for step in (1, 3, 8):
                        b = panel(index, step, mirror=mirror, sparse=sparse)
                        with self.subTest(index=index, mirror=mirror, sparse=sparse, step=step):
                            self.assertFalse(compare(a, b, index))
                            self.assertFalse(compare(b, a, index))

    def test_missing_opposing_or_misaligned_rgb_evidence(self):
        a = panel()
        x = DIGIT_X[0] + 2 * DIGIT_WIDTH - 4
        box = (x, 20, x+4, 22)
        for step in (0, -1):
            b = panel(step=1)
            b.paste(panel(step=step).crop(box), box)
            self.assertTrue(compare(a, b))
        b = panel(step=1)
        for image in (a, b):
            image.paste(image.crop(box), (x, 20 + DIGIT_HEIGHT - 2))
            image.paste("black", box)
        self.assertTrue(compare(a, b))

    def test_occlusion_stroke_loss_addition_motion_and_substitution(self):
        a = panel()
        left = DIGIT_X[0] + DIGIT_WIDTH
        box = (left, 20, left + DIGIT_WIDTH, 20 + DIGIT_HEIGHT)
        for patch in (Image.new("RGB", (DIGIT_WIDTH, DIGIT_HEIGHT), "gray"),
                      Image.fromarray(np.roll(np.asarray(a.crop(box)), 1, axis=1)),
                      panel(levels=(8, 8, 14, 17)).crop(box)):
            b = panel(step=1)
            b.paste(patch, box)
            self.assertTrue(compare(a, b))
        for color in ("black", "white"):
            b = panel(step=1)
            b.paste(color, (left+3, 40, left+24, 44))
            self.assertTrue(compare(a, b))

    def test_isolated_flip_inside_solid_area_is_not_a_gradient(self):
        a, b = panel(), panel(step=1)
        x = DIGIT_X[0] + 12
        for image, level in ((a, 197), (b, 198)):
            image.paste("white", (x-4, 36, x+5, 45))
            image.putpixel((x, 40), (level,)*3)
        self.assertTrue(compare(a, b))
        self.assertTrue(compare(b, a))

    def test_unselected_and_blank_slots_cannot_borrow_evidence(self):
        for last in (17, None):
            levels = (*demo.LEVELS[:3], last)
            a, b = (panel(3, step, levels=levels) for step in (0, 1))
            self.assertTrue(compare(a, b, slot=0, levels=levels))

    def test_title_motion_and_other_song_still_stop_before_key(self):
        live.ContinuousCollector.setUpClass()
        detector = live.ContinuousCollector.detector
        pane = smooth_pane()

        def observation(image, step):
            ob = detector.observe(image)
            parts = dict(ob.parts, levels=panel(step=step))
            return replace(ob, parts=parts, sig=live.cap.Signature.make(parts))

        first = observation(show(pane, 0), 0)
        for image in (show(pane, 1), live.frame(1, 0)):
            other = replace(observation(image, 1), levels=first.levels)
            self.assertFalse(digit_failures(first, other))
            run = Driver([first], False, lambda d, ob: other if d.saved else ob).run(count=1)
            self.assertEqual((run.saved, run.keys), ([0], []))
            self.assertNotEqual(run.reason, "count_limit")
