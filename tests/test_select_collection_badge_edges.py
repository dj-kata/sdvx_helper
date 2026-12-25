"""Independent generated-only checks for sloped folder-badge geometry."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection_simulate import frame


def badge(pack=False):
    y, x = np.indices((58, 76))
    if pack:
        # An oblique region joining a partial-width edge and an end shade.
        distance = np.maximum(y-(11+.25*x), .9*(x-(81-.8*y)))
        dark, light = (38, 64, 45), (113, 90, 125)
        shade = -2*np.maximum(y-42, 0) + .0007*(x-38)**2
    else:
        # A predominantly vertical seam with independently changing slopes.
        distance = x-np.interp(y, (0, 17, 37, 57), (49, 24, 35, 20))
        dark, light = (37, 34, 52), (98, 122, 88)
        shade = .12*y + .002*(x-38)**2
    # Offset the channels slightly to model antialias/chroma registration.
    alpha = np.clip(.5+(distance[:, :, None]+(.25, 0, -.35))/4, 0, 1)
    rgb = np.asarray(dark) + alpha*(np.asarray(light)-dark) + shade[:, :, None]
    return np.rint(rgb).astype(np.int16)


def near_reference_badge(pack=False):
    """Independent palettes with a bright channel near the legacy byte limit."""
    rgb = badge(pack)
    channel = int(np.argmax(np.ptp(rgb, axis=(0, 1))))
    rgb[:, :, channel] += 155-int(rgb[:, :, channel].max())
    return rgb, channel


class BadgeEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.calibration = cap.load_calibration(root/"calibration.json")

    def observe(self, rgb, pack=False, rotate=False):
        image = frame(2, folder=True, pack=pack, shaded=True)
        image.paste(Image.fromarray(rgb.astype(np.uint8)), (568, 978))
        if rotate:
            image = image.transpose(Image.Transpose.ROTATE_90)
            image = image.resize((2048, 1152), Image.Resampling.BILINEAR)
        return cap.Detector(self.calibration).observe(image)

    def test_independent_all_and_pack_seams(self):
        for pack in (False, True):
            rgb = badge(pack)
            self.assertFalse(cap._badge_full_width_bands(rgb))
            for rotate in (False, True):
                with self.subTest(pack=pack, rotate=rotate):
                    ob = self.observe(rgb, pack, rotate)
                    self.assertEqual(ob.kind, "folder", ob.reason)

    def test_dim_number_name_and_shadow_do_not_become_background(self):
        for pack in (False, True):
            for y, x, h, w, delta in ((10, 20, 24, 3, 24), (47, 47, 6, 5, -30)):
                with self.subTest(pack=pack, delta=delta):
                    rgb = badge(pack)
                    rgb[y:y+h, x:x+w] += delta
                    self.assertLessEqual(rgb.max(), 155)
                    self.assertEqual(self.observe(rgb, pack).kind, "unknown")

    def test_small_same_palette_stroke_at_a_seam_bend(self):
        rgb = badge()
        # In-gamut darkening: the rough seam mask survives, but the stroke
        # kinks the observed color contour on the bright side of the bend.
        rgb[18:24, 26:28] -= 24
        self.assertEqual(self.observe(rgb).kind, "unknown")

    def test_contour_aligned_off_palette_stroke(self):
        rgb = badge()
        y = np.arange(12, 25)
        x = np.rint(np.interp(y, (0, 17, 37, 57), (49, 24, 35, 20))).astype(int)
        rgb[y, x] = (73, 91, 116)
        self.assertEqual(self.observe(rgb).kind, "unknown")

    def test_legacy_byte_ceiling_is_not_a_single_pixel_veto(self):
        for pack in (False, True):
            original, channel = near_reference_badge(pack)
            self.assertEqual(original.max(), 155)
            # Local peaks and broad tiny exposure changes are different
            # perturbations of an independently generated background.
            for delta in (1, 2, 4, 8):
                with self.subTest(pack=pack, local_delta=delta):
                    rgb = original.copy()
                    rgb[np.unravel_index(rgb.argmax(), rgb.shape)] += delta
                    self.assertEqual(self.observe(rgb, pack).kind, "folder")
            for delta in (1, 2, 4):
                with self.subTest(pack=pack, offset=delta):
                    self.assertEqual(self.observe(original+delta, pack).kind, "folder")

            # Near-identical brightness but different spatial evidence:
            # a supported isolated peak is not an unexplained thin stroke.
            for stroke in ((slice(34, 40), slice(45, 46)),
                           (slice(35, 36), slice(45, 55))):
                rgb = original.copy()
                rgb[stroke[0], stroke[1], channel] += 9
                self.assertGreater(rgb.max(), 155)
                self.assertEqual(self.observe(rgb, pack).kind, "unknown")
            rgb = original.copy()
            rgb[np.unravel_index(rgb.argmax(), rgb.shape)] += 18
            self.assertEqual(self.observe(rgb, pack).kind, "unknown")

    def test_full_light_band_faint_ridge_is_not_a_peak(self):
        for pack in (False, True):
            original, channel = near_reference_badge(pack)
            for y in (15, 27, 34, 40):
                with self.subTest(pack=pack, row=y):
                    rgb = original.copy()
                    stripe = rgb[y:y+2, :, channel]
                    stripe[stripe > 120] += 9
                    self.assertGreater(rgb.max(), 155)
                    self.assertEqual(self.observe(rgb, pack).kind, "unknown")

    def test_bicubic_crop_resampling_with_bright_palette(self):
        # Crop-only interpolation control; this is not a full live capture.
        for pack in (False, True):
            original, _ = near_reference_badge(pack)
            image = Image.fromarray(original.astype(np.uint8))
            for scale in (.92, 1.08):
                with self.subTest(pack=pack, scale=scale):
                    size = tuple(round(n*scale) for n in image.size)
                    resampled = image.resize(size, Image.Resampling.BICUBIC).resize(
                        image.size, Image.Resampling.BILINEAR)
                    rgb = np.asarray(resampled, dtype=np.int16)
                    self.assertEqual(self.observe(rgb, pack).kind, "folder")

    def test_full_width_models_support_peaks_but_not_bright_paint(self):
        y, x = np.indices((58, 76))
        baseline = np.where((y < 16+.2*x)[:, :, None],
                            (35, 44, 54), (155, 100, 73)).astype(np.int16)
        self.assertTrue(cap._badge_full_width_bands(baseline))
        peak = baseline.copy()
        peak[43, 20, 0] += 8
        self.assertEqual(self.observe(peak).kind, "folder")
        self.assertEqual(self.observe(baseline+2).kind, "folder")
        stroke = baseline.copy()
        stroke[38:48, 20:21, 0] += 9
        self.assertEqual(self.observe(stroke).kind, "unknown")
        too_bright = baseline.copy()
        too_bright[y >= 16+.2*x] = (205, 125, 91)
        self.assertEqual(self.observe(too_bright).kind, "unknown")

    def test_thin_band_closed_glyph_and_bright_blocks_rejected(self):
        y, x = np.indices((58, 76))
        floor = np.empty((58, 76, 3), dtype=np.int16)
        floor[:] = (48, 45, 60)
        stripe = floor.copy()
        stripe[abs(y-(15+.2*x)) < 1.5] = (122, 93, 127)
        loop = floor.copy()
        radius = ((x-38)/10)**2 + ((y-27)/17)**2
        loop[(radius > .45) & (radius < 1.)] = (118, 90, 116)
        for rgb in (stripe, loop, np.full_like(floor, 148),
                    np.broadcast_to((145, 19, 99), floor.shape)):
            self.assertEqual(self.observe(rgb).kind, "unknown")


if __name__ == "__main__":
    unittest.main()
