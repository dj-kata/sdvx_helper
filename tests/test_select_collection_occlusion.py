"""Generated relief at both ends of the panel, with independent flat obstructions."""
from dataclasses import replace
import unittest

import numpy as np
from PIL import Image

from tests import test_select_collection_continuous_driver as live
from tests.test_select_collection_frame_glow import compare, glow
from tests.test_select_collection_r30 import Driver
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH


def relief(bright, obstruction=None):
    rgb = np.array(glow(64 if bright else 0))
    for edge in (0, 1):
        x = DIGIT_X[0] + edge * (2 * DIGIT_WIDTH - 3)
        y, u = np.indices((4, 3))
        base = (198 + (3*y + 5*u) % 8)[:, :, None]
        light = (50 - 7*y - 7*(2-u if edge else u))[:, :, None]
        rgb[20:24, x:x+3] = base + (light if bright else 0)
    image = Image.fromarray(rgb)
    if obstruction:
        side, start, width, height, color = obstruction
        x = DIGIT_X[0] + side * (2 * DIGIT_WIDTH - width)
        image.paste(color, (x, 20+start, x+width, 20+start+height))
    return image


class PulseOcclusion(unittest.TestCase):
    def test_clean_relief_and_flattened_stroke_both_directions(self):
        dim, bright = relief(False), relief(True)
        self.assertFalse(compare(dim, bright))
        self.assertFalse(compare(bright, dim))
        for side in (0, 1):
            for obstruction in ((side, 0, 3, 3, (188, 192, 185)),
                                (side, 1, 2, 3, (194,)*3),
                                (side, 0, 3, 4, (180, 182, 181))):
                damaged = relief(False, obstruction)
                with self.subTest(obstruction=obstruction):
                    self.assertTrue(compare(bright, damaged))
                    self.assertTrue(compare(damaged, bright))
                    self.assertTrue(compare(dim, damaged))

    def test_occlusion_cannot_be_saved_or_authorize_any_send_probe(self):
        live.ContinuousCollector.setUpClass()
        anchor = live.ContinuousCollector.detector.observe(live.frame(0, 0))

        def ob(panel):
            parts = dict(anchor.parts, levels=panel)
            return replace(anchor, parts=parts, sig=live.cap.Signature.make(parts))

        good = ob(relief(True))
        bad = ob(relief(False, (1, 0, 3, 4, (186,)*3)))
        for gate in (0, 1, 2, 3):
            def inject(driver, original):
                if gate == 0:
                    return bad if driver.now > 1.4 else original
                return bad if driver.saved and driver.poll_after_save == gate else original
            run = Driver([good], False, inject).run(count=1)
            self.assertEqual((run.saved, run.keys), ([0] if gate else [], []), run.reason)
            self.assertIn("digit image changed", run.reason)

    def test_color_gradient_without_stroke_contrast(self):
        bright = relief(True)
        for side in (0, 1):
            x = DIGIT_X[0] + side * (2*DIGIT_WIDTH - 3)
            for step in (5, 9, 14):
                damaged = relief(False)
                for row in range(3):
                    color = [186]*3
                    color[side] = 192 + row*step
                    damaged.paste(tuple(color), (x, 20+row, x+3, 21+row))
                with self.subTest(side=side, step=step):
                    self.assertTrue(compare(bright, damaged))
                    self.assertTrue(compare(damaged, bright))
