"""Generated status contours: weak color is not an unconditional mask permit."""
from dataclasses import replace
from types import SimpleNamespace
import unittest

import numpy as np
from PIL import Image, ImageDraw

from tests.test_select_collection_r32 import panel
from tests import test_select_collection_r80_followup as prior
from tools import select_collection_capture as cap

shift = prior.shift


def contour_panel(seed, top, width, *, count=3, color=(67, 71, 68)):
    """Place attenuated samples along independently generated glyph edges."""
    image = panel(seed=seed, top=top, width=width)
    a = np.array(image, dtype=np.uint8)
    # Preserve the glyphs and backing while varying the broad neutral
    # background (not weak samples); give the edge enough local contrast.
    gray = (a[:, :, 0] == a[:, :, 1]) & (a[:, :, 1] == a[:, :, 2])
    shaded = gray & (a[:, :, 0] >= 30) & (a[:, :, 0] < 64)
    a[shaded] -= 17
    image = Image.fromarray(a)
    a = a.astype(np.int16)
    r, g, b = a.transpose(2, 0, 1)
    strong = (g > 60) & (g-r > 15) & (g-b > 15)
    ys, xs = np.nonzero(strong)
    candidates = []
    for y in range(int(ys.min())+1, int(ys.max())):
        for x in range(int(xs.min())+1, int(xs.max())):
            if strong[y, x]:
                continue
            # The center lies next to a short, continuous edge of a
            # generated stroke. Select different positions, not a template.
            if any((strong[y-1, x-1:x+2].all(),
                    strong[y+1, x-1:x+2].all(),
                    strong[y-1:y+2, x-1].all(),
                    strong[y-1:y+2, x+1].all())):
                candidates.append((x, y))

    rng = np.random.default_rng(seed)
    points = [candidates[i] for i in rng.choice(len(candidates), size=count, replace=False)]
    for point in points:
        image.putpixel(point, color)
    return image, points


class AttenuatedContour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prior.GreenFringe.setUpClass()

    scene = prior.GreenFringe.scene

    def test_multiple_contours_with_varied_tint_location_and_brightness(self):
        for seed, top, width, color, count in (
                (11, 6, 65, (66, 68, 66), 3),
                (42, 15, 85, (68, 72, 69), 8),
                (88, 19, 96, (69, 70, 69), 12)):
            for uniform in (False, True):
                with self.subTest(seed=seed, uniform=uniform):
                    raw, _ = contour_panel(seed, top, width, count=count, color=color)
                    image = shift(raw, 12, uniform=uniform)
                    self.assertIsNotNone(cap._clipped_green_status(raw))
                    self.assertIsNone(cap._clipped_green_status(image))
                    ordinary, veto = cap._right_title_masks(image, collect_veto=True)
                    self.assertIsNotNone(veto)
                    self.assertFalse(cap._may_scroll(veto))
                    np.testing.assert_array_equal(
                        ordinary, cap._text_mask(image.crop(cap.TITLE_BOXES[2][1]), (404, 15)))

    def test_near_neutral_sample_needs_contiguous_direct_corroboration(self):
        # Small independent local models: the helper must look at the
        # actual original glyph contour, not count arbitrarily colored pixels.
        center = (3, 3)
        cases = (
            ([(2, 2), (2, 3)], True),
            ([(3, 2), (4, 2), (4, 3)], True),
            ([(2, 3)], False),
            ([(2, 2), (2, 4)], False),  # corners only, not a direct edge
            ([(2, 3), (4, 3)], False),  # disconnected on opposite sides
            ([(2, 2), (2, 3)], False),  # insufficient contrast
        )
        for k, (neighbors, expected) in enumerate(cases):
            with self.subTest(k=k):
                rgb = np.zeros((7, 7, 3), dtype=np.int16)
                strong = np.zeros((7, 7), bool)
                weak = np.zeros_like(strong)
                contrast = np.zeros((7, 7), dtype=np.int16)
                rgb[center] = (83, 86, 84)
                weak[center] = True
                contrast[center] = 33
                for y, x in neighbors:
                    rgb[y, x] = (28, 165, 32)
                    strong[y, x] = True
                    contrast[y, x] = 36 if k == 5 else 62
                self.assertEqual(cap._green_status_fringe(
                    weak, strong, rgb, contrast, top=1, bottom=6), expected)

    def test_true_gray_white_and_uncertain_hue_remain_unmasked(self):
        raw, points = contour_panel(36, 9, 85)
        image = shift(raw, 13, uniform=True)
        self.assertIsNotNone(cap._clipped_green_status(image, veto_only=True))
        for color in ((84, 84, 84), (188, 188, 188),
                      (84, 85, 82), (87, 84, 82), (142, 145, 143)):
            with self.subTest(color=color):
                invalid = image.copy()
                invalid.putpixel(points[0], color)
                self.assertIsNone(cap._clipped_green_status(invalid, veto_only=True))
        # A bright competing title at the side or in the genuine gap is
        # not a status-field contour, even with strongly green neighbors.
        invalid = image.copy()
        ImageDraw.Draw(invalid).rectangle((390, 5, 407, 35), fill=(228, 228, 228))
        self.assertIsNone(cap._clipped_green_status(invalid, veto_only=True))
        invalid = image.copy()
        # Derive the gap from the generated strong band, not an absolute ROI.
        a = np.asarray(image, dtype=np.int16)
        r, g, b = a.transpose(2, 0, 1)
        _, xs = np.nonzero((g > 60) & (g-r > 15) & (g-b > 15))
        left = int(xs.min())
        ImageDraw.Draw(invalid).rectangle((left-6, 12, left-3, 18),
                                          fill=(92, 95, 92))
        self.assertIsNone(cap._clipped_green_status(invalid, veto_only=True))

    def test_unobservable_neighbor_never_becomes_affirmative_evidence(self):
        raw, _ = contour_panel(47, 11, 95, count=7)
        after = shift(raw, 12)
        run = self.scene(raw, after)
        mixed = run.detector.observe(run.images[3])
        old = run.detector.observe(run.images[0]).sig
        good = run.detector.observe(run.images[1]).sig
        self.assertIsNotNone(mixed.sig.mixed_veto_right)
        self.assertEqual(old.mixed_fixed_titles(mixed.sig), ("same", "different"))
        self.assertEqual(good.mixed_fixed_titles(good), ())
        self.assertFalse(old.different_song(mixed.sig))
        # A known marquee remains unknown even with recovered veto geometry.
        states = SimpleNamespace(panes=tuple(SimpleNamespace(scroll_history=i == 2)
                                             for i in range(3)))
        self.assertEqual(old.mixed_fixed_titles(mixed.sig, source_panes=states), ())
        clipped = mixed.sig.titles[0].copy()
        clipped[:, 0] = 140
        self.assertEqual(old.mixed_fixed_titles(replace(
            mixed.sig, titles=(clipped, *mixed.sig.titles[1:]))), ())
        self.assertEqual(mixed.parts["title_right"].tobytes(), after.tobytes())
        self.assertEqual(mixed.sig.exact_key, cap.crop_digest(mixed.parts))

    def test_persistent_and_transient_mix_through_collection_entrypoint(self):
        raw, _ = contour_panel(54, 8, 90, count=6, color=(68, 72, 68))
        after = shift(raw, 11, uniform=True)
        run = self.scene(raw, after)
        self.assertEqual(run.drive([3])[0], 1)
        self.assertIsNone(run.end["pin"])
        self.assertTrue(any(f["status"] == "mixed_titles" for f in run.frames))
        run = self.scene(raw, after)
        self.assertEqual(run.drive([3, 1]), (2, "count_limit"))
        mixed = [f for f in run.frames if f["status"] == "mixed_titles"]
        self.assertTrue(mixed)
        self.assertTrue(all(f["pin"] is None for f in mixed))
        self.assertGreater(run.end["pin"]["sequence"], mixed[0]["sequence"])
        self.assertEqual(self.scene(raw, after).drive([1]), (2, "count_limit"))


if __name__ == "__main__":
    unittest.main()
