"""Operation-scoped row continuity from independently generated masks."""
from dataclasses import replace
import unittest

import numpy as np

from tests import test_select_collection_row_phase as generated


class PhaseHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowPhases.setUpClass()

    def setUp(self):
        self.fixture = generated.RowPhases()
        self.fixture.setUp()

    def phases(self, role, direction):
        selected = {
            "above": self.fixture.a.sig.row,
            "expected": self.fixture.a.adjacent_below,
            "below": self.fixture.a.adjacent_two_below,
        }[role]
        mask = np.zeros_like(selected.title)
        mask[:, 28:344] = generated.strip(9753, 316)
        modified = mask.copy()
        patch = modified[4:10, 112:114]
        patch[:] = np.where(patch > 20, 0, 140)
        ref = replace(selected, title=mask)
        good = [replace(ref, title=np.roll(mask, -direction*n, axis=1))
                for n in (1, 2)]
        bad = [replace(ref, title=np.roll(modified, -direction*n, axis=1))
               for n in (1, 2)]
        # A small internal substitution is not yet a direct contradiction,
        # while the next frame crosses the existing direct comparison.
        self.assertEqual(ref.compare_row(bad[0]), "unverified")
        self.assertEqual(ref.compare_row(bad[1]), "contradiction")
        self.assertEqual(ref.phase_motion(bad[0]), direction)
        self.assertFalse(ref.phase_interior_agrees(bad[0], direction))
        self.assertTrue(ref.phase_overlap(bad[0]))
        self.assertTrue(bad[0].phase_step(bad[1]))
        return ref, good, bad

    def setup_route(self, role, ref):
        a = self.fixture.a
        if role == "above":
            a = replace(a, sig=replace(a.sig, row=ref))
        elif role == "expected":
            a = replace(a, adjacent_below=ref)
        else:
            a = replace(a, adjacent_two_below=ref)
        b = replace(self.fixture.b, sig=replace(self.fixture.b.sig, row=a.adjacent_below),
                    adjacent_above=a.sig.row, adjacent_below=a.adjacent_two_below)
        route = self.fixture.route(a)

        def observation(row):
            if role == "above":
                return replace(b, adjacent_above=row)
            if role == "expected":
                return replace(b, sig=replace(b.sig, row=row))
            return replace(b, adjacent_below=row)

        return route, observation

    @staticmethod
    def feed(route, observation, seq, at, passive):
        return route.prepare_down_arrival(observation, generation=1,
            sequence=seq, at=at, after=1.01, passive=passive)

    def test_hidden_substitution_cannot_be_rehabilitated_by_clean_translation(self):
        for role in ("expected", "above", "below"):
            for passive in (False, True):
                for direction in (-1, 1):
                    with self.subTest(role=role, passive=passive, direction=direction):
                        ref, _, bad = self.phases(role, direction)
                        route, ob = self.setup_route(role, ref)
                        w = route._arrow_witness
                        self.assertEqual(self.feed(route, ob(ref), 2, 1.05, passive), "destination")
                        self.feed(route, ob(bad[0]), 3, 1.10, passive)
                        # Do not turn the first unclear source comparison into
                        # a hard stop: preserve the negative interval instead.
                        self.assertIsNone(w.conflict)
                        outcome = self.feed(route, ob(bad[1]), 4, 1.15, passive)
                        self.assertEqual(outcome, "contradiction")
                        self.assertEqual(w.conflict, 4)
                        self.feed(route, ob(ref), 5, 1.20, passive)
                        self.assertEqual(w.conflict, 4)
                        self.assertEqual(w.down_phase_breaks[role]["sequence"], 3)
                        self.assertEqual(set(w.down_phase_breaks), {role})

    def test_pinned_repeat_and_gap_cannot_erase_negative_evidence(self):
        for repeated in (True, False):
            with self.subTest(repeated=repeated):
                ref, _, bad = self.phases("below", 1)
                route, ob = self.setup_route("below", ref)
                w = route._arrow_witness
                self.feed(route, ob(ref), 2, 1.05, False)
                self.feed(route, ob(bad[0]), 3, 1.10, False)
                if repeated:
                    self.feed(route, ob(bad[0]), 4, 1.15, False)
                else:
                    # A genuinely missing role clears positive phase evidence.
                    self.feed(route, ob(None), 4, 1.50, False)
                    self.feed(route, ob(bad[0]), 5, 1.55, False)
                outcome = self.feed(route, ob(bad[1]), 6, 1.60, False)
                self.assertEqual(outcome, "contradiction")
                self.assertEqual(w.conflict, 6)
                self.assertEqual(w.down_phase_breaks["below"]["sequence"], 3)

    def test_initial_uncertain_observation_uses_source_for_negative_evidence(self):
        ref, _, bad = self.phases("above", 1)
        route, ob = self.setup_route("above", ref)
        w = route._arrow_witness
        self.feed(route, ob(bad[0]), 2, 1.05, True)
        self.assertIsNone(w.conflict)
        self.assertEqual(self.feed(route, ob(bad[1]), 3, 1.10, True), "contradiction")
        self.assertEqual(w.down_phase_breaks["above"]["sequence"], 2)

    def test_same_phase_change_after_clean_motion_is_not_new_anchor(self):
        for direction in (-1, 1):
            for passive in (False, True):
                with self.subTest(direction=direction, passive=passive):
                    ref, good, bad = self.phases("below", direction)
                    route, ob = self.setup_route("below", ref)
                    w = route._arrow_witness
                    self.assertIsNone(good[0].phase_motion(bad[0]))
                    self.assertFalse(good[0].same_position(bad[0]))
                    self.assertEqual(ref.phase_motion(bad[0]), direction)
                    for seq, row in enumerate((ref, good[0], bad[0]), 2):
                        self.feed(route, ob(row), seq, 1+seq*.05, passive)
                    self.assertIsNone(w.conflict)
                    self.assertEqual(self.feed(route, ob(bad[1]), 5, 1.25, passive),
                                     "contradiction")
                    self.assertEqual(w.conflict, 5)
                    self.assertEqual(w.down_phase_breaks["below"]["sequence"], 4)

    def test_valid_small_motion_and_new_operation_are_not_blocked(self):
        ref, good, bad = self.phases("below", -1)
        route, ob = self.setup_route("below", ref)
        self.feed(route, ob(ref), 2, 1.05, False)
        self.feed(route, ob(bad[0]), 3, 1.10, False)
        self.assertTrue(route._arrow_witness.down_phase_breaks)
        # New operation builds its own witness, with no carryover.
        source = replace(self.fixture.a, adjacent_two_below=ref)
        route.before_arrow("DOWN", source, generation=1, sequence=7, at=2.0)
        self.assertFalse(route._arrow_witness.down_phase_breaks)
        # Use a fresh operation for valid positive movement, independently.
        route, ob = self.setup_route("below", ref)
        w = route._arrow_witness
        for seq, row in enumerate((ref, *good), 2):
            self.assertEqual(self.feed(route, ob(row), seq, 1+seq*.05, False), "destination")
        self.assertIsNone(w.conflict)
        self.assertFalse(w.down_phase_breaks)


if __name__ == "__main__":
    unittest.main()
