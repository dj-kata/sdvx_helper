"""Independent synthetic gradients on the boundary of a stationary stroke."""
from dataclasses import replace
import unittest

import numpy as np
from PIL import Image

from tests import test_select_collection_continuous_driver as live
from tests.test_select_collection_edge_shading import glyph
from tests.test_select_collection_r30 import Driver
from tools.select_collection_start import _outline_difference
from tools.select_propose_image import DIGIT_X


def stripe(a, steps):
    # Two rows straddle the same contour throughout the illumination ramp.
    out = a.copy()
    out[:2, 9:16] = (np.array([[17], [55]]) + steps) / 85
    return out


class QuantizedContour(unittest.TestCase):
    def test_stable_gradient_in_both_directions(self):
        for number in range(10):
            for steps in range(1, 10):
                a, b = (stripe(glyph(number), n) for n in (0, steps))
                with self.subTest(number=number, steps=steps):
                    self.assertIsNone(_outline_difference(a, b))
                    self.assertIsNone(_outline_difference(b, a))

    def test_isolated_or_opposite_or_strong_changes_are_not_shading(self):
        a = stripe(glyph(7), 0)
        for where in ((0, 12), (1, 10)):
            single = a.copy()
            single[where] += 1/85
            self.assertIsNotNone(_outline_difference(a, single))
            opposite = stripe(a, 1)
            opposite[where] = a[where] - 1/85
            self.assertIsNotNone(_outline_difference(a, opposite))
        self.assertIsNotNone(_outline_difference(a, stripe(a, 14)))
        moved = np.roll(stripe(a, 1), 1, axis=1)
        self.assertIsNotNone(_outline_difference(a, moved))

    def test_detached_rounding_needs_dominant_rim_and_solid_ink(self):
        a = stripe(glyph(2), 0)
        a[:3, :4] = 76/85
        b = stripe(a, 1)
        b[0, 1] += 1/85
        self.assertIsNone(_outline_difference(a, b))
        self.assertIsNone(_outline_difference(b, a))
        isolated = a.copy()
        isolated[0, 1] += 1/85
        self.assertIsNotNone(_outline_difference(a, isolated))
        for point in ((1, 1), (0, 20)):
            defect = stripe(a, 1)
            defect[point] += 1/85
            self.assertIsNotNone(_outline_difference(a, defect))
        b[0, 1] += 1/85
        self.assertIsNotNone(_outline_difference(a, b))

    def test_both_places_after_save_and_each_pre_send_probe(self):
        live.ContinuousCollector.setUpClass()
        detector = live.ContinuousCollector.detector
        observations = [detector.observe(live.frame(0, slot)) for slot in range(4)]

        def shaded(steps):
            image = live.frame(0, 0)
            patch = Image.fromarray((stripe(np.zeros((50, 27)), steps)[:2, 9:16]*85
                                     + 155).round().astype("uint8")).convert("RGB")
            for offset in (0, 27):
                image.paste(patch, (24 + DIGIT_X[0] + offset + 9, 1060))
            parts = live.cap.crops(image)
            return replace(observations[0], parts=parts, sig=live.cap.Signature.make(parts))

        observations[0] = shaded(0)
        lit = shaded(1)
        for gate in (1, 2, 3):
            def inject(driver, ob):
                return lit if driver.saved and driver.poll_after_save == gate and not driver.keys else ob
            run = Driver(observations, False, inject).run(count=1)
            self.assertEqual((run.saved, run.keys), ([0, 1, 2, 3], ["RIGHT"]*3), run.reason)
