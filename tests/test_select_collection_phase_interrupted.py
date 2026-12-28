"""An interrupted source locator cannot excuse uncorroborated edge growth."""
from dataclasses import replace
import unittest

import numpy as np

from tests import test_select_collection_phase_history as history
from tests import test_select_collection_row_phase as generated


class InterruptedPhase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowPhases.setUpClass()

    def setUp(self):
        self.fixture = generated.RowPhases()
        self.fixture.setUp()

    setup_route = history.PhaseHistory.setup_route
    feed = staticmethod(history.PhaseHistory.feed)

    def phases(self, role, mirror):
        base = {"above": self.fixture.a.sig.row,
                "expected": self.fixture.a.adjacent_below,
                "below": self.fixture.a.adjacent_two_below}[role]
        # Independently generated, non-font ink strips. Three different
        # local shifts sum to 124, beyond the direct search range. Make a
        # small glyph intersect the actual pane boundary at each crop.
        raw = generated.strip(5500, 900)
        positions = (7, 50, 90, 131)
        for x in (positions[0], positions[-1]):
            raw[:, x+376:x+404] = 0
        for x in positions[1:]:
            raw[:, x:x+19] = 0
            raw[4:9, x:x+9] = 160
            raw[4:6, x:x+9] = 210
        masks = []
        for x in positions:
            title = raw[:, x:x+402].copy()
            title[:, :5] = 0
            masks.append(title)
        bad = masks[-1].copy()
        bad[:, 5:9] = 0
        clipped = bad.copy()
        clipped[4:9, -4:] = 180
        changed = masks[1].copy()
        y, x = np.argwhere(changed[:, 50:200] > 20)[0]
        changed[y, x+50] -= 1

        def wrap(mask):
            return replace(base, title=mask[:, ::-1].copy() if mirror else mask)
        rows = [wrap(m) for m in masks]
        bad, changed, clipped = map(wrap, (bad, changed, clipped))
        sign, side = (-1, "right") if mirror else (1, "left")
        self.assertTrue(rows[1].same_position(changed))
        self.assertEqual(int(np.abs(rows[1].title-changed.title).sum()), 1)
        self.assertIsNone(rows[0].phase_motion(bad))
        self.assertIsNone(rows[0].phase_motion(rows[-1]))
        self.assertEqual(rows[0].compare_row(bad), "contradiction")
        self.assertEqual(rows[0].compare_row(clipped), "unverified")
        for a, b, step, extent in zip(rows, [*rows[1:-1], bad],
                                        (43, 40, 41), (5, 5, 9)):
            self.assertEqual(a.phase_motion(b), sign*step)
            self.assertEqual(a.phase_alignment(b, sign*step), (True, ({}, {side: extent})))
        return rows, bad, changed, clipped, side, sign

    def interrupted(self, rows, changed, mode):
        seq = [(rows[1], 1.05)]
        if mode == "micro":
            seq += [(changed, 1.09), (rows[1], 1.13)]
        elif mode == "missing":
            seq += [(None, 1.09), (rows[1], 1.13)]
        elif mode == "reverse":
            seq += [(rows[0], 1.09), (rows[1], 1.13)]
        elif mode == "late":
            seq += [(rows[1], 1.41)]
        elif mode == "unmeasurable":
            blank = replace(rows[1], title=np.zeros_like(rows[1].title))
            self.assertIsNone(rows[1].phase_motion(blank))
            self.assertFalse(rows[1].same_position(blank))
            seq += [(blank, 1.09), (rows[1], 1.13)]
        else:
            raise AssertionError(mode)
        seq += [(rows[2], seq[-1][1]+.05)]
        return seq

    def route_before_end(self, role, passive, rows, changed, mode, sign):
        route, ob = self.setup_route(role, rows[0])
        w = route._arrow_witness
        seq = self.interrupted(rows, changed, mode)
        for n, (row, at) in enumerate(seq, 2):
            status = self.feed(route, ob(row), n, at, passive)
            if row is None:
                # A missing mapped row need not be classified as a
                # destination. It cannot supply positive identity.
                self.assertIn(status, ("candidate", "destination"))
            else:
                self.assertEqual(status, "destination")
            self.assertIsNone(w.conflict)
            if n == 2:
                self.assertEqual(w.down_phase_travel[role], (sign*43, at))
            else:
                self.assertNotIn(role, w.down_phase_travel or {})
        return route, ob, w, len(seq)+2, seq[-1][1]+.05

    def check_interruption(self, mode):
        for role in ("above", "expected", "below"):
            for mirror in (False, True):
                for passive in (False, True):
                    with self.subTest(role=role, mirror=mirror, passive=passive):
                        rows, bad, changed, _, side, sign = self.phases(role, mirror)
                        route, ob, w, n, at = self.route_before_end(
                            role, passive, rows, changed, mode, sign)
                        self.assertEqual(self.feed(route, ob(bad), n, at, passive),
                                         "contradiction")
                        self.assertEqual(w.conflict, n)
                        pair = w.jackets.pairs[role]
                        self.assertTrue(pair["phase_travel_unresolved"])
                        self.assertNotIn("phase_history_break", pair)
                        self.assertNotIn(role, w.down_phase_breaks)
                        self.assertNotIn(role, w.down_phase_travel or {})
                        # Only five columns have independent support.
                        samples = w.down_phase_edges[role][4][side]
                        self.assertEqual(sorted(extent for _, extent in samples), [5, 9])
                        self.feed(route, ob(rows[-1]), n+1, at+.04, passive)
                        self.assertEqual(w.conflict, n)
                        # Intact counterpart: no new positive text match
                        # is created, and corroborated width stays narrow.
                        route, ob, w, n, at = self.route_before_end(
                            role, passive, rows, changed, mode, sign)
                        self.assertEqual(self.feed(route, ob(rows[-1]), n, at, passive),
                                         "destination")
                        self.assertIsNone(w.conflict)
                        self.assertEqual(w.jackets.pairs[role]["text"], "unverified")
                        samples = w.down_phase_edges[role][4][side]
                        self.assertEqual(sorted(extent for _, extent in samples), [5, 5])

    def test_microdifference(self):
        self.check_interruption("micro")

    def test_missing(self):
        self.check_interruption("missing")

    def test_reversal(self):
        self.check_interruption("reverse")

    def test_expired(self):
        self.check_interruption("late")

    def test_unmeasurable(self):
        self.check_interruption("unmeasurable")

    def test_widening_alone_does_not_create_a_contradiction(self):
        for role in ("above", "expected", "below"):
            for mirror in (False, True):
                with self.subTest(role=role, mirror=mirror):
                    rows, _, changed, clipped, side, sign = self.phases(role, mirror)
                    route, ob, w, n, at = self.route_before_end(
                        role, True, rows, changed, "micro", sign)
                    self.assertEqual(self.feed(route, ob(clipped), n, at, True), "destination")
                    samples = w.down_phase_edges[role][4][side]
                    self.assertEqual(sorted(extent for _, extent in samples), [5, 9])
                    self.assertEqual(w.jackets.pairs[role]["text"], "unverified")
                    self.assertNotIn("phase_travel_unresolved", w.jackets.pairs[role])
                    self.assertIsNone(w.conflict)


if __name__ == "__main__":
    unittest.main()
