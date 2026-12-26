"""Synthetic frame lighting independent of the game, Spout, and OS input."""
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
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH, SLOTS


def glow(level=0, slot=0, *, exterior=True, sides=(0, 1), flat=False, levels=demo.LEVELS):
    panel = demo.levels_image(levels, SLOTS[slot])
    left = DIGIT_X[slot]
    width = 2 * DIGIT_WIDTH
    rgb = np.array(panel)
    color = np.array([.8, 1., .9])
    if exterior:
        rgb[15:20, left:left+width] = 98 + np.rint(level * color)
    y, x = np.indices((7, 7))
    slope = np.maximum(0, 1 - y/6 - x/3)
    for side in (0, 1):
        intensity = (np.where(slope > 0, 1, 0) if flat else slope)
        if side:
            intensity = intensity[:, ::-1]
        offset = left + side * (width-7)
        rgb[20:27, offset:offset+7] = 155 + np.rint(
            (level if side in sides else 0) * intensity[:, :, None] * color)
    return Image.fromarray(rgb)


def compare(a, b, index=0):
    def obs(panel):
        return SimpleNamespace(parts={"levels": panel}, slot=index, levels=demo.LEVELS)
    return digit_failures(obs(a), obs(b))


class FrameGlow(unittest.TestCase):
    def test_rising_and_falling_light_all_slots(self):
        for index in range(4):
            base = glow(slot=index)
            for level in (2, 12, 36, 72):
                lit = glow(level, index)
                with self.subTest(index=index, level=level):
                    self.assertFalse(compare(base, lit, index))
                    self.assertFalse(compare(lit, base, index))

    def test_requires_exterior_both_sides_color_and_falloff(self):
        wrong_color = glow(72)
        x = DIGIT_X[0]
        wrong_color.paste((170, 101, 100), (x, 15, x+2*DIGIT_WIDTH, 20))
        for bad in (glow(72, exterior=False), glow(72, sides=(0,)), glow(72, sides=(1,)),
                    glow(72, flat=True), wrong_color):
            self.assertTrue(compare(glow(), bad))
            self.assertTrue(compare(bad, glow()))

    def test_pulse_does_not_cover_corner_damage_or_stroke_faults(self):
        x = DIGIT_X[0]
        for color in ("white", "black"):
            for dx, dy in ((0, 20), (51, 20), (10, 40), (35, 40)):
                bad = glow(72)
                box = (x+dx, dy, x+dx+3, dy+5)
                original = bad.crop(box).tobytes()
                bad.paste(color, box)
                self.assertNotEqual(original, bad.crop(box).tobytes())
                self.assertTrue(compare(glow(), bad))
        bad = glow(72)
        bad.paste(bad.crop((x, 20, x+54, 70)), (x, 21))
        self.assertTrue(compare(glow(), bad))
        self.assertTrue(compare(glow(), glow(72, levels=(8, 8, 14, 17))))
        self.assertTrue(compare(glow(), glow(72, slot=1)))

    def test_pinned_digit_and_title_checks_after_save(self):
        live.ContinuousCollector.setUpClass()
        detector = live.ContinuousCollector.detector
        pane = smooth_pane()

        def observation(image, panel):
            ob = detector.observe(image)
            parts = dict(ob.parts, levels=panel)
            return replace(ob, parts=parts, sig=live.cap.Signature.make(parts))

        first = observation(show(pane, 0), glow())
        for image, panel in ((show(pane, 1), glow(72)), (live.frame(1, 0), glow(72)),
                             (show(pane, 0), glow(72, sides=(0,)))):
            bad = replace(observation(image, panel), levels=first.levels)
            for gate in (1, 2, 3):
                def inject(driver, ob):
                    return bad if driver.saved and driver.poll_after_save == gate else ob
                run = Driver([first], False, inject).run(count=1)
                self.assertEqual((run.saved, run.keys), ([0], []), run.reason)
                self.assertNotEqual(run.reason, "count_limit")
