"""Synthetic row-background drift regressions for pinned local authorization."""
from pathlib import Path
import unittest

import numpy as np
from PIL import Image

from tools import select_collection_capture as cap
from tools.select_collection_variants import VariantPolicy, _Reference
from tools.select_propose_image import TITLE_BOXES
import test_select_collection_r33 as r33
from test_select_collection_r30 import Driver


def with_borderline_row(ob, pane):
    """Invent a row with a tied middle pair and borderline stationary ink.

    One background byte crosses the tie, shifting an independently measured
    median by half a level. Several other pixels lie exactly at the contrast
    threshold; their original RGB values do not change.
    """
    file, (left, top, right, bottom) = TITLE_BOXES[pane]
    name = file.removesuffix(".png")
    width = right-left
    y = top + (bottom-top)//2
    n = width//2
    row = np.full(width, 61, dtype=np.uint8)
    row[:n+1] = 60
    row[-4:] = 88
    # Spread the two background levels and faint strokes across the row.
    order = np.random.default_rng(224+pane).permutation(width)
    row = row[order]
    low = left + int(np.flatnonzero(row == 60)[0])
    faint = left + int(np.flatnonzero(row == 88)[0])
    parts = dict(ob.parts)
    image = np.array(parts[name])
    image[y, left:right] = row[:, None]
    parts[name] = Image.fromarray(image)
    pinned = r33.changed(ob, parts)
    drifted = r33.paint(pinned, name, (low,y,low,y), (61,61,61))
    # Check the independent synthetic premise without depending on the
    # internal implementation of the authorization score.
    a = np.asarray(pinned.parts[name])[y,left:right,0]
    b = np.asarray(drifted.parts[name])[y,left:right,0]
    assert np.median(a) == 60 and np.median(b) == 60.5
    assert np.count_nonzero(a != b) == 1
    return pinned, drifted, name, faint, y


class ReferenceRowDrift(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r33.StaticVariant.setUpClass()
        cls.first = r33.StaticVariant.first
        cls.second = r33.StaticVariant.second

    def policy(self, reference):
        return VariantPolicy(Path("/synthetic"), tuple(
            _Reference(ob.sig.exact_key, ob.geometry, ob.levels, ob.parts)
            for ob in (self.first[0], self.first[2], reference)))

    def test_unchanged_borderline_ink_stays_at_its_pinned_position(self):
        for pane in range(3):
            with self.subTest(pane=pane):
                reference, current, *_ = with_borderline_row(self.first[3], pane)
                self.assertTrue(reference.stable_with(current))
                self.assertTrue(self.policy(reference).establishes(current))
                self.assertFalse(cap._recapture_same(current.parts, reference.parts))

    def test_all_two_preserves_return_and_next_song(self):
        reference, current, *_ = with_borderline_row(self.first[3], 2)
        a = self.first[:3] + [current]
        d = Driver(a + a[2::-1] + self.second, self.policy(reference)).run(count=2)
        self.assertEqual((d.keys,d.saved,d.reason),
                         (["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN","RIGHT","RIGHT"],
                          [0,1,2,3,0,1,2],"count_limit"))

    def test_actual_changed_ink_and_strong_pixel_still_fail(self):
        reference, current, name, faint, y = with_borderline_row(self.first[3], 2)
        policy = self.policy(reference)
        for color in ((87,87,87), (60,60,60), (210,25,190)):
            with self.subTest(color=color):
                bad = r33.paint(current, name, (faint,y,faint,y), color)
                self.assertFalse(policy.establishes(bad))

    def test_shift_and_lost_evidence_after_capture_never_send_return(self):
        reference, current, *_ = with_borderline_row(self.first[3], 2)
        policy = self.policy(reference)
        moved = r33.shifted(reference, 1)
        self.assertFalse(policy.establishes(moved))

        def inject(d, ob):
            if len(d.saved)==4 and len(d.keys)==3:
                return moved
            return ob
        a = self.first[:3] + [current]
        d = Driver(a + a[2::-1] + self.second, policy, inject).run(count=2)
        self.assertEqual((d.keys,d.saved), (["RIGHT"]*3, [0,1,2,3]))
        self.assertNotEqual(d.reason,"count_limit")


if __name__ == "__main__":
    unittest.main()
