"""Generated row-phase residual guards; no field images or input devices."""
from dataclasses import replace
import unittest

import numpy as np

from tests import test_select_collection_row_phase as generated


class PhaseResidual(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowPhases.setUpClass()

    def setUp(self):
        self.fixture = generated.RowPhases()
        self.fixture.setUp()

    def pair(self, direction=1):
        # Complete generated ink with space on both sides. Both signed
        # translations retain the entire title; neither is a clipped crop.
        raw = np.zeros_like(self.fixture.base.title)
        raw[:, 32:354] = generated.strip(7863, 322)
        before = replace(self.fixture.base, title=raw)
        mid = replace(before, title=np.roll(raw, -direction*13, axis=1))
        last = replace(before, title=np.roll(raw, -direction*26, axis=1))
        return before, mid, last

    def test_signed_shift_with_internal_substitution(self):
        for direction in (-1, 1):
            before, mid, last = self.pair(direction)
            for col in (83, 199, 279):
                with self.subTest(direction=direction, col=col):
                    changed = last.title.copy()
                    # Remove and redraw one internal glyph component.
                    changed[:, col:col+8] = 0
                    changed[2:12, col:col+3] = 140
                    bad = replace(last, title=changed)
                    self.assertEqual(mid.phase_motion(bad), direction*13)
                    self.assertTrue(mid.phase_interior_agrees(last, direction*13))
                    self.assertFalse(mid.phase_interior_agrees(bad, direction*13))

    def test_boundary_mask_does_not_call_interior_substitution(self):
        # A near-filled long title, cropped at the input boundary; mimic
        # a display mask touching the boundary of the overlap.
        source = generated.strip(7548, 600)
        before, current = (replace(self.fixture.base, title=source[:, i:i+402].copy())
                           for i in (18, 35))
        current.title[:, :5] = 0
        self.assertEqual(before.phase_motion(current), 17)
        self.assertTrue(before.phase_interior_agrees(current, 17))
        # A second detached patch in the interior isn't part of that mask.
        changed = current.title.copy()
        changed[:, 215:222] = 0
        changed[1:13, 215:218] = 140
        other = replace(current, title=changed)
        self.assertEqual(before.phase_motion(other), 17)
        self.assertFalse(before.phase_interior_agrees(other, 17))

    def test_boundary_gain_and_loss_not_a_mask(self):
        raw = generated.strip(7157, 600)
        source, shifted = (replace(self.fixture.base, title=raw[:, i:i+402].copy())
                           for i in (23, 37))
        # Both gain and loss touch the same overlapping boundary and both
        # views contain ink there. This cannot be mere attenuation.
        changed = shifted.title.copy()
        changed[:, :7] = np.where(changed[:, :7] > 20, 0, 140)
        other = replace(shifted, title=changed)
        self.assertEqual(source.phase_motion(other), 14)
        self.assertFalse(source.phase_interior_agrees(other, 14))

    def test_first_word_not_exempt_merely_because_it_is_leftmost(self):
        before, _, last = self.pair(-1)
        changed = last.title.copy()
        start = np.flatnonzero((changed > 20).any(axis=0))[0]
        changed[:, start:start+9] = 0
        changed[1:12, start:start+2] = 140
        other = replace(last, title=changed)
        self.assertEqual(before.phase_motion(other), -26)
        self.assertFalse(before.phase_interior_agrees(other, -26))

    def test_route_keeps_first_conflict_after_coherent_history(self):
        fixture = self.fixture
        before, mid, last = self.pair(1)
        changed = last.title.copy()
        changed[:, 192:208] = 0
        changed[1:12, 197:201] = 140
        bad = replace(last, title=changed)
        self.assertEqual(mid.phase_motion(bad), 13)
        for passive in (True, False):
            with self.subTest(passive=passive):
                source = fixture.source(before)
                route = fixture.route(source)
                def feed(seq, row):
                    return route.prepare_down_arrival(
                        fixture.destination(row), generation=1, sequence=seq,
                        at=1+seq*.06, after=1.01, passive=passive)
                self.assertEqual(feed(2, before), "destination")
                self.assertEqual(feed(3, mid), "destination")
                self.assertEqual(feed(4, bad), "contradiction")
                self.assertEqual(route._arrow_witness.conflict, 4)
                feed(5, last)
                self.assertEqual(route._arrow_witness.conflict, 4)


if __name__ == "__main__":
    unittest.main()
