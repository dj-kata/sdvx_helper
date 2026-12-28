"""Independent generated right-list masks: phase attenuation must cover each column."""
from dataclasses import replace
import unittest

import numpy as np

from tests import test_select_collection_phase_history as history
from tests import test_select_collection_row_phase as generated
from tools import select_collection_capture as cap


class EdgeExtent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowPhases.setUpClass()

    def setUp(self):
        self.fixture = generated.RowPhases()
        self.fixture.setUp()

    setup_route = history.PhaseHistory.setup_route
    feed = staticmethod(history.PhaseHistory.feed)

    def phases(self, role, mirror):
        # Independently generated ink regions, not title/font fixtures.
        # A fixed attenuated left margin and natural blank regions make
        # source/final apparently complete; the two intermediate crops
        # genuinely scroll. The first complete visible ink component in
        # the final crop touches the attenuated margin.
        base = {"above": self.fixture.a.sig.row,
                "expected": self.fixture.a.adjacent_below,
                "below": self.fixture.a.adjacent_two_below}[role]
        raw = generated.strip(2072, 850)
        raw[:, 380:406] = raw[:, 440:466] = 0
        masks = []
        for i in range(4):
            title = raw[:, 1 + 20*i:403 + 20*i].copy()
            title[:, :5] = 0
            masks.append(title)
        bad = masks[-1].copy()
        ink = np.flatnonzero((bad > 20).any(axis=0))
        first = np.split(ink, np.where(np.diff(ink) > 1)[0] + 1)[0]
        self.assertEqual(first[0], 5)
        self.assertGreater(len(first), 1)
        bad[:, first] = 0
        def wrap(mask):
            return replace(base, title=mask[:, ::-1].copy() if mirror else mask)
        rows = [wrap(mask) for mask in masks]
        bad = wrap(bad)
        self.assertEqual([cap._may_scroll(r.title) for r in rows], [False, True, True, False])
        self.assertEqual(rows[0].compare_row(bad), "contradiction")
        side, i = ("right", 1) if mirror else ("left", 1)
        step = -20 if mirror else 20
        extents = []
        for left, right in zip(rows, [*rows[1:3], bad]):
            self.assertEqual(left.phase_motion(right), step)
            agrees, endpoints = left.phase_alignment(right, step)
            self.assertTrue(agrees)
            extents.append(endpoints[i][side])
        self.assertEqual(extents, [2, 5, 8])
        return rows, bad, side

    def test_widened_single_endpoint_cannot_excuse_complete_component(self):
        for role in ("above", "expected", "below"):
            for mirror in (False, True):
                for passive in (False, True):
                    with self.subTest(role=role, mirror=mirror, passive=passive):
                        rows, bad, side = self.phases(role, mirror)
                        route, ob = self.setup_route(role, rows[0])
                        for seq, row in enumerate(rows[1:3], 2):
                            self.assertEqual(self.feed(route, ob(row), seq, 1+.08*seq, passive),
                                             "destination")
                        w = route._arrow_witness
                        self.assertEqual(self.feed(route, ob(bad), 4, 1.32, passive),
                                         "contradiction")
                        self.assertEqual(w.conflict, 4)
                        self.assertEqual(w.down_phase_breaks[role]["sequence"], 4)
                        self.feed(route, ob(rows[-1]), 5, 1.4, passive)
                        self.assertEqual(w.conflict, 4)
                        self.assertEqual(w.down_phase_breaks[role]["sequence"], 4)

    def test_normal_mask_and_stationary_repeat_do_not_inflate_width(self):
        for mirror in (False, True):
            rows, _, side = self.phases("above", mirror)
            route, ob = self.setup_route("above", rows[0])
            for seq, row in enumerate((rows[1], rows[2], rows[2], rows[3]), 2):
                self.assertEqual(self.feed(route, ob(row), seq, 1+.08*seq, True),
                                 "destination")
                w = route._arrow_witness
                self.assertIsNone(w.conflict)
                if seq == 3:
                    samples = w.down_phase_edges["above"][4][side]
                    self.assertEqual(sorted(extent for _, extent in samples), [2, 5])
                elif seq == 4:
                    self.assertEqual(w.down_phase_edges["above"][4][side], samples)
            # True endpoint evidence need not have equal widths; only
            # excused columns must have corroboration.
            self.assertEqual(len(w.down_phase_edges["above"][4][side]), 2)

    def test_missing_role_discards_extent_but_not_recorded_conflict(self):
        for mirror in (False, True):
            rows, bad, side = self.phases("below", mirror)
            route, ob = self.setup_route("below", rows[0])
            for seq, row in enumerate(rows[1:3], 2):
                self.feed(route, ob(row), seq, 1+.08*seq, True)
            w = route._arrow_witness
            self.assertIn(side, w.down_phase_edges["below"][4])
            self.feed(route, ob(None), 4, 1.32, True)
            self.assertNotIn("below", w.down_phase_edges or {})
            self.assertEqual(self.feed(route, ob(bad), 5, 1.4, True), "contradiction")
            self.assertEqual(w.conflict, 5)
            route.before_arrow("DOWN", replace(self.fixture.a, adjacent_two_below=rows[0]),
                               generation=1, sequence=9, at=2.)
            self.assertIsNone(route._arrow_witness.down_phase_edges)
            self.assertFalse(route._arrow_witness.down_phase_breaks)

    def test_shared_frame_is_not_a_second_side_witness(self):
        rows, _, side = self.phases("above", False)
        route, ob = self.setup_route("above", rows[0])
        for seq, row in enumerate((rows[1], rows[2]), 2):
            self.feed(route, ob(row), seq, 1+.08*seq, False)
        w = route._arrow_witness
        stamps = [at for at, _ in w.down_phase_edges["above"][4][side]]
        self.assertEqual(set(stamps), {1.16, 1.24})
        # Reverse motion shares the last endpoint with the preceding step;
        # direction discontinuity must not reuse the old extent samples.
        self.feed(route, ob(rows[1]), 4, 1.32, False)
        self.assertNotIn("above", w.down_phase_edges)


    def test_exact_repeat_preserves_first_pose_for_following_basis_attenuation(self):
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                # Motion exposes a previously masked edge in the *basis*
                # acquisition. A wider intermediate mask is held once
                # exactly before scrolling onward. The repeat must not
                # create a second witness or change the first pose identity.
                raw = generated.strip(700, 850)
                rows = []
                for i in range(4):
                    title = raw[:, 1+20*i:403+20*i].copy()
                    title[:, -(2 if i == 2 else 1):] = 0
                    if mirror:
                        title = title[:, ::-1].copy()
                    rows.append(replace(self.fixture.base, title=title))
                side, shift = ("left", -20) if mirror else ("right", 20)
                self.assertEqual(rows[2].phase_alignment(rows[3], shift),
                                 (True, ({side: 2}, {})))
                route, ob = self.setup_route("above", rows[0])
                w = route._arrow_witness
                for seq, row in enumerate((rows[1], rows[2], rows[2], rows[3]), 2):
                    self.assertEqual(self.feed(route, ob(row), seq, 1+.08*seq, True),
                                     "destination")
                    self.assertIsNone(w.conflict)
                samples = w.down_phase_edges["above"][4][side]
                self.assertEqual(samples, ((1.24, 2), (1.0, 1)))


if __name__ == "__main__":
    unittest.main()
