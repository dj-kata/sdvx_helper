"""Generated marquee-edge evidence; no private captures or OS input."""
from dataclasses import replace
import unittest

import numpy as np

from tests import test_select_collection_row_phase as generated
from tools import select_collection_capture as cap


class PhaseEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowPhases.setUpClass()

    def setUp(self):
        self.fixture = generated.RowPhases()
        self.fixture.setUp()

    def phases(self, mirror=False):
        # Synthetic glyphs with natural wide gaps at the right edge of
        # both complete-looking endpoints. Fixed mask on the opposite
        # boundary. Mirror the panes to test both physical sides.
        raw = generated.strip(2010, 850)
        raw[:, 380:406] = raw[:, 440:466] = 0
        rows = []
        for i in range(4):
            title = raw[:, 1+i*20:1+i*20+402].copy()
            title[:, :5] = 0
            if mirror:
                title = title[:, ::-1].copy()
            rows.append(replace(self.fixture.base, title=title))
        self.assertEqual([cap._may_scroll(row.title) for row in rows],
                         [False, True, True, False])
        self.assertEqual(rows[0].compare_row(rows[-1]), "contradiction")
        self.assertFalse(rows[0].phase_interior_agrees(rows[-1], -60 if mirror else 60))
        return rows

    def drive(self, rows, path):
        f = self.fixture
        route = f.route(f.source(rows[0]))
        statuses = []
        for i, row in enumerate(path, 2):
            statuses.append(f.feed(route, f.destination(row), i, 1+i*.08))
        return route, statuses

    def test_measured_edge_attenuation_and_exact_repeat_remain_ambiguous(self):
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                rows = self.phases(mirror)
                route, statuses = self.drive(rows, [*rows[1:], rows[-1], rows[-1]])
                self.assertEqual(statuses, ["destination"]*5)
                w = route._arrow_witness
                self.assertIsNone(w.conflict)
                self.assertEqual(w.jackets.pairs["above"]["text"], "unverified")
                self.assertIsNone(w.first)
                side = "right" if mirror else "left"
                self.assertGreater(w.down_phase_edges["above"][1][side], 0)

    def test_no_history_or_gap_cannot_reuse_mask(self):
        for mirror in (False, True):
            rows = self.phases(mirror)
            for path in ([rows[-1], rows[-1]], [rows[1], None, rows[2], rows[3]]):
                with self.subTest(mirror=mirror, gap=len(path) > 2):
                    route, statuses = self.drive(rows, path)
                    self.assertEqual(statuses[-1], "contradiction")
                    self.assertIsNotNone(route._arrow_witness.conflict)

    def test_edge_word_loss_and_mixed_gain_are_not_attenuation(self):
        for mirror in (False, True):
            rows = self.phases(mirror)
            for variant in ("first_ink", "mixed"):
                with self.subTest(mirror=mirror, variant=variant):
                    changed = rows[-1].title.copy()
                    if mirror:
                        changed = changed[:, ::-1].copy()
                    if variant == "first_ink":
                        cols = np.flatnonzero((changed > 20).any(axis=0))
                        components = np.split(cols, np.where(np.diff(cols) > 1)[0]+1)
                        first = components[1] if components[0][-1] < 6 else components[0]
                        changed[:, first[0]:first[-1]+1] = 0
                    else:
                        changed[1:13, 1:3] = 140
                    if mirror:
                        changed = changed[:, ::-1].copy()
                    bad = replace(rows[-1], title=changed)
                    route, statuses = self.drive(rows, [*rows[1:3], bad])
                    self.assertEqual(statuses[-1], "contradiction")
                    self.assertEqual(route._arrow_witness.conflict, 4)

    def test_disconnected_edge_requires_witness_and_partial_transition(self):
        raw = generated.strip(2040, 900)
        before, after = raw[:, :402].copy(), raw[:,17:419].copy()
        for mask in (before, after):
            mask[:, :4] = 0
            mask[:, 4] //= 2
        a, b = (replace(self.fixture.base, title=mask) for mask in (before, after))
        self.assertEqual(a.phase_motion(b), 17)
        self.assertFalse(a.phase_interior_agrees(b, 17))
        # Actual prior edge footprint of four columns is sufficient; a
        # blank prefix does not itself prove a new mask and may not license
        # a newly erased entire character beyond the witnessed footprint.
        self.assertFalse(a.phase_alignment(b, 17, known_edges={"left": 1})[0])
        self.assertEqual(a.phase_alignment(b, 17, known_edges={"left": 4}),
                         (True, ({}, {"left": 5})))
        changed = b.title.copy()
        changed[:, 4] = 0  # complete erasure outside prior footprint
        other = replace(b, title=changed)
        self.assertFalse(a.phase_alignment(other, 17, known_edges={"left": 4})[0])

    def test_mask_followed_by_detached_first_glyph_deletion_is_not_attested(self):
        raw = generated.strip(9753, 850)
        a, b = raw[:, :402].copy(), raw[:, 17:419].copy()
        a[:, :5] = b[:, :5] = 0
        # Erase the entire first visible glyph just beyond the previously
        # witnessed boundary mask. A gap separates it from the earlier
        # actual mask residual; it must not fall into a broader margin veto.
        cols = np.flatnonzero((b > 20).any(axis=0))
        first = np.split(cols, np.where(np.diff(cols) > 1)[0]+1)[0]
        self.assertGreaterEqual(first[0], 5)
        b[:, first[0]:first[-1]+1] = 0
        before, after = (replace(self.fixture.base, title=mask) for mask in (a, b))
        self.assertEqual(before.phase_motion(after), 17)
        self.assertFalse(before.phase_alignment(after, 17, known_edges={"left": 5})[0])

    def test_new_attenuation_only_on_last_frame_is_not_corroborated(self):
        raw = generated.strip(2010, 850)
        raw[:, 380:406] = raw[:, 440:466] = 0
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                rows = []
                for i in range(4):
                    title = raw[:, 1+i*20:1+i*20+402].copy()
                    if i == 3:
                        title[:, :5] = 0
                    if mirror:
                        title = title[:, ::-1].copy()
                    rows.append(replace(self.fixture.base, title=title))
                route, statuses = self.drive(rows, rows[1:])
                self.assertEqual(statuses[-1], "contradiction")
                self.assertEqual(route._arrow_witness.conflict, 4)
                self.assertIn("above", route._arrow_witness.down_phase_breaks)

    def test_masks_are_role_and_operation_scoped(self):
        rows = self.phases()
        route, _ = self.drive(rows, rows[1:3])
        self.assertTrue(route._arrow_witness.down_phase_edges["above"][1])
        for role in ("expected", "below"):
            self.assertFalse(route._arrow_witness.down_phase_edges[role][1])
        source = self.fixture.source(rows[0])
        route.before_arrow("DOWN", source, generation=1, sequence=9, at=2.)
        self.assertIsNone(route._arrow_witness.down_phase_edges)
        self.assertEqual(route.prepare_down_arrival(
            self.fixture.destination(rows[-1]), generation=1, sequence=10,
            at=2.1, after=2.01), "contradiction")


if __name__ == "__main__":
    unittest.main()
