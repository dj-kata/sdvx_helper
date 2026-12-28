"""Independent generated row phases beyond one translation search interval."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np

from tests import test_select_collection_phase_history as history
from tests import test_select_collection_row_phase as generated
from tools import select_collection_capture as cap
from tools.select_collection_marquee import travel_overlap_supported, translation_limit


class PhaseTravel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowPhases.setUpClass()

    def setUp(self):
        self.fixture = generated.RowPhases()
        self.fixture.setUp()

    setup_route = history.PhaseHistory.setup_route
    feed = staticmethod(history.PhaseHistory.feed)

    def phases(self, role, mirror=False, *, seed=1008):
        base = {"above": self.fixture.a.sig.row,
                "expected": self.fixture.a.adjacent_below,
                "below": self.fixture.a.adjacent_two_below}[role]
        # All glyph regions are independently generated from a seeded strip.
        # Natural blank intervals at the source and final right boundary
        # make both observations appear complete. Only the last pane loses
        # its first complete visible component outside the fixed left mask.
        raw = generated.strip(seed, 950)
        positions = (1, 43, 81, 121)
        raw[:, positions[0]+376:positions[0]+404] = 0
        raw[:, positions[-1]+376:positions[-1]+404] = 0
        masks = []
        for x in positions:
            title = raw[:, x:x+402].copy()
            title[:, :5] = 0
            masks.append(title)
        bad = masks[-1].copy()
        ink = np.flatnonzero((bad > 20).any(axis=0))
        first = np.split(ink, np.where(np.diff(ink) > 1)[0]+1)[0]
        self.assertEqual(first[0], 5)
        self.assertGreater(len(first), 1)
        bad[:, first] = 0
        def wrap(mask):
            return replace(base, title=mask[:, ::-1].copy() if mirror else mask)
        rows = [wrap(m) for m in masks]
        bad = wrap(bad)
        sign = -1 if mirror else 1
        self.assertEqual([cap._may_scroll(r.title) for r in rows],
                         [False, True, True, False])
        self.assertIsNone(rows[0].phase_motion(bad))
        self.assertEqual(rows[0].compare_row(bad), "contradiction")
        self.assertGreater(120, translation_limit(rows[0].title.shape[1]))
        for a, b, step in zip(rows, [*rows[1:3], bad], (42, 38, 40)):
            self.assertEqual(a.phase_motion(b), sign*step)
            self.assertTrue(a.phase_alignment(b, sign*step)[0])
        self.assertTrue(travel_overlap_supported(rows[0].title, bad.title, sign*120))
        return rows, bad, sign

    def test_known_long_travel_stops_erasure_and_keeps_normal_phase(self):
        self.check_long_travel(seed=1008)

    def test_cumulative_residual_stops_erasure_missed_by_previous_route(self):
        # This different independent strip reaches a complete final glyph
        # loss even though each local alignment is accepted. The old route
        # therefore passed both the erased and the intact control.
        self.check_long_travel(seed=1032)

    def check_long_travel(self, *, seed):
        for role in ("above", "expected", "below"):
            for mirror in (False, True):
                for passive in (False, True):
                    with self.subTest(role=role, mirror=mirror, passive=passive, seed=seed):
                        rows, bad, sign = self.phases(role, mirror, seed=seed)
                        route, ob = self.setup_route(role, rows[0])
                        w = route._arrow_witness
                        for seq, row in enumerate(rows[1:3], 2):
                            self.assertEqual(self.feed(route, ob(row), seq, 1+seq*.08, passive),
                                             "destination")
                        self.assertEqual(self.feed(route, ob(bad), 4, 1.32, passive),
                                         "contradiction")
                        self.assertEqual(w.conflict, 4)
                        self.assertEqual(w.down_phase_breaks[role]["sequence"], 4)
                        self.assertNotIn(role, w.down_phase_travel or {})
                        self.feed(route, ob(rows[-1]), 5, 1.4, passive)
                        self.assertEqual(w.conflict, 4)
                        self.assertEqual(w.down_phase_breaks[role]["sequence"], 4)
                        # Independent normal control: no positive row match
                        # can be manufactured by the cumulative position.
                        route, ob = self.setup_route(role, rows[0])
                        w = route._arrow_witness
                        for seq, row in enumerate(rows[1:], 2):
                            self.assertEqual(self.feed(route, ob(row), seq, 1+seq*.08, passive),
                                             "destination")
                        self.assertEqual(w.down_phase_travel[role], (sign*120, 1.32))
                        self.assertIsNone(w.conflict)
                        self.assertEqual(w.jackets.pairs[role]["text"], "unverified")

    def test_initial_missing_anchors_only_with_direct_source_evidence(self):
        rows, _, sign = self.phases("below")
        route, ob = self.setup_route("below", rows[0])
        w = route._arrow_witness
        self.feed(route, ob(None), 2, 1.05, True)
        self.assertNotIn("below", w.down_phase_seen)
        self.feed(route, ob(rows[1]), 3, 1.13, True)
        self.assertEqual(w.down_phase_travel["below"], (sign*42, 1.13))
        self.feed(route, ob(rows[2]), 4, 1.21, True)
        self.assertEqual(w.down_phase_travel["below"], (sign*80, 1.21))
        # No source displacement is directly measurable in the first
        # observation of a separate operation; later local movement is not
        # itself an anchor to the source.
        route, ob = self.setup_route("below", rows[0])
        self.feed(route, ob(rows[-1]), 2, 1.05, True)
        w = route._arrow_witness
        self.assertNotIn("below", w.down_phase_travel or {})

    def test_drop_history_on_missing_reversal_and_stale_source(self):
        for loss in ("missing", "reverse", "late"):
            with self.subTest(loss=loss):
                rows, _, _ = self.phases("above")
                route, ob = self.setup_route("above", rows[0])
                w = route._arrow_witness
                if loss == "late":
                    self.feed(route, ob(rows[1]), 2, 1.36, True)
                    self.assertNotIn("above", w.down_phase_travel or {})
                else:
                    self.feed(route, ob(rows[1]), 2, 1.05, True)
                    self.feed(route, ob(rows[2]), 3, 1.13, True)
                    self.assertEqual(w.down_phase_travel["above"][0], 80)
                    self.feed(route, ob(None if loss=="missing" else rows[1]),
                              4, 1.21, True)
                    self.assertNotIn("above", w.down_phase_travel or {})
                # Even within the original freshness window, an already
                # invalidated role cannot assume a new source origin.
                self.feed(route, ob(rows[1]), 5, 1.29 if loss != "late" else 1.44, True)
                self.feed(route, ob(rows[2]), 6, 1.34 if loss != "late" else 1.52, True)
                self.assertNotIn("above", w.down_phase_travel or {})

    def test_elapsed_gap_unmeasurable_motion_and_first_signed_reversal(self):
        rows, _, _ = self.phases("below")
        for loss in ("elapsed", "unmeasurable", "first_reverse"):
            with self.subTest(loss=loss):
                route, ob = self.setup_route("below", rows[0])
                w = route._arrow_witness
                self.feed(route, ob(rows[1]), 2, 1.05, True)
                self.assertEqual(w.down_phase_travel["below"][0], 42)
                if loss == "first_reverse":
                    # The initial source interval is not a linked post-key
                    # pair, but its established sign still matters.
                    self.feed(route, ob(rows[0]), 3, 1.13, True)
                else:
                    self.feed(route, ob(rows[2]), 3, 1.13, True)
                    if loss == "elapsed":
                        self.feed(route, ob(rows[-1]), 4, 1.49, True)
                    else:
                        changed = replace(rows[2], title=rows[2].title.copy())
                        changed.title[4:10, 100:105] = np.where(
                            changed.title[4:10, 100:105]>20, 0, 180)
                        self.assertFalse(rows[2].same_position(changed))
                        self.assertIsNone(rows[2].phase_motion(changed))
                        self.feed(route, ob(changed), 4, 1.21, True)
                self.assertNotIn("below", w.down_phase_travel or {})

    def test_exact_repeat_and_duplicate_do_not_renew_motion_freshness(self):
        rows, _, _ = self.phases("below")
        route, ob = self.setup_route("below", rows[0])
        w = route._arrow_witness
        self.feed(route, ob(rows[1]), 2, 1.05, True)
        self.feed(route, ob(rows[1]), 2, 1.05, True)
        self.assertEqual(w.down_phase_travel["below"], (42, 1.05))
        for seq, at in ((3, 1.2), (4, 1.38)):
            self.feed(route, ob(rows[1]), seq, at, True)
            self.assertEqual(w.down_phase_travel["below"], (42, 1.05))
        # Latest frame is fresh, but actual observed move is not.
        self.feed(route, ob(rows[2]), 5, 1.46, True)
        self.assertNotIn("below", w.down_phase_travel or {})

    def test_measured_disagreement_or_too_little_ink_never_excuses_conflict(self):
        rows, _, _ = self.phases("above")
        for mode in ("disagreement", "unsupported"):
            with self.subTest(mode=mode):
                route, ob = self.setup_route("above", rows[0])
                w = route._arrow_witness
                for seq, row in enumerate(rows[1:3], 2):
                    self.feed(route, ob(row), seq, 1+seq*.08, True)
                if mode == "disagreement":
                    motion = cap.RowEvidence.phase_motion
                    def conflict(a, b):
                        # Simulate a separate direct estimator disagreeing
                        # with the real anchored interval measurements.
                        if a is rows[0] and b is rows[-1]:
                            return 32
                        return motion(a,b)
                    guard = patch.object(cap.RowEvidence, "phase_motion", conflict)
                else:
                    # The real shared ink helper is independently tested
                    # below; force its uncertain result at the use site.
                    guard = patch("tools.select_collection_marquee.travel_overlap_supported",
                                  return_value=False)
                with guard:
                    self.assertEqual(self.feed(route, ob(rows[-1]), 4, 1.32, True),
                                     "contradiction")
                self.assertEqual(w.conflict, 4)
                self.assertTrue(w.jackets.pairs["above"]["phase_travel_unresolved"])
                self.assertNotIn("above", w.down_phase_travel or {})

    def test_clipped_partial_edge_attenuation_is_not_promoted_to_identity_or_conflict(self):
        raw = generated.strip(1000, 950)
        positions = (1, 43, 81, 121, 161)
        raw[:, positions[0]+376:positions[0]+404] = 0
        raw[:, positions[-1]+376:positions[-1]+404] = 0
        rows = []
        for x in positions:
            title = raw[:, x:x+402].copy()
            title[:, :5] = 0
            rows.append(replace(self.fixture.base, title=title))
        # A clipped intermediate edge may contain a partially attenuated
        # stroke. This is not a confirmed complete glyph disappearance;
        # do not widen the existing row contradiction classification.
        clipped = replace(rows[3], title=rows[3].title.copy())
        clipped.title[:, 5] //= 2
        self.assertTrue(cap._may_scroll(clipped.title))
        self.assertEqual(rows[0].compare_row(clipped), "unverified")
        route, ob = self.setup_route("above", rows[0])
        w = route._arrow_witness
        for seq, row in enumerate((rows[1], rows[2], clipped), 2):
            self.assertEqual(self.feed(route, ob(row), seq, 1+seq*.08, True),
                             "destination")
        self.assertEqual(w.down_phase_travel["above"][0], 120)
        self.assertEqual(w.jackets.pairs["above"]["text"], "unverified")
        self.assertIsNone(w.conflict)
        self.assertFalse(w.down_phase_breaks)

    def test_cumulative_overlap_requires_distributed_shared_ink_and_width(self):
        raw = generated.strip(1717, 900)
        a, b = raw[:, :402], raw[:, 120:522]
        self.assertTrue(travel_overlap_supported(a,b,120))
        self.assertTrue(travel_overlap_supported(a[:, ::-1],b[:, ::-1],-120))
        self.assertFalse(travel_overlap_supported(a,b,340))
        weak = np.zeros_like(b)
        weak[:, :15] = b[:, :15]
        self.assertFalse(travel_overlap_supported(a,weak,120))
        self.assertFalse(travel_overlap_supported(a,weak,0))

    def test_role_and_operation_scope(self):
        rows, _, _ = self.phases("below")
        route, ob = self.setup_route("below", rows[0])
        w = route._arrow_witness
        self.feed(route, ob(rows[1]), 2, 1.08, True)
        self.assertEqual(w.down_phase_travel["below"][0], 42)
        for other in ("above", "expected"):
            self.assertEqual(w.down_phase_travel[other][0], 0)
        route.before_arrow("DOWN", replace(self.fixture.a, adjacent_two_below=rows[0]),
                           generation=1, sequence=9, at=2.)
        self.assertIsNone(route._arrow_witness.down_phase_travel)
        self.assertFalse(route._arrow_witness.down_phase_seen)


if __name__ == "__main__":
    unittest.main()
