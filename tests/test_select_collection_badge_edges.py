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
