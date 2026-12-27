"""Generated checks for the retained third-row counterevidence."""
from dataclasses import replace
from unittest import TestCase

import numpy as np

from tests import test_select_collection_r40 as generated
from tools.select_collection_route import Halt, Point, Route


class LowerRowEvidence(TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowTransitions.setUpClass()

    def setUp(self):
        self.scene = generated.RowTransitions()
        self.source, dst, _ = self.scene.cases()
        self.third = self.source.adjacent_two_below
        self.assertIsNotNone(self.third)
        self.good = replace(dst, adjacent_below=self.third)
        # Use another independently generated row's text, preserving C's art.
        self.bad_title = replace(self.good, adjacent_below=replace(
            self.third, title=self.source.sig.row.title))
        self.bad_both = replace(self.good, adjacent_below=self.source.sig.row)
        self.assertEqual(self.third.compare_row(self.bad_title.adjacent_below), "contradiction")
        self.assertEqual(self.third.compare_row(self.bad_both.adjacent_below), "contradiction")

    def walk(self, *frames, source=None):
        return self.scene.run_walk(source or self.source, frames)

    def test_wrong_lower_title_even_with_matching_art(self):
        keys, stored, walk = self.walk(self.bad_title)
        self.assertEqual((keys, stored), (["DOWN"], [self.source]))
        self.assertEqual(walk.route.adjacency_outcome, "contradiction")

    def test_wrong_lower_both_with_old_text_fallback(self):
        keys, stored, walk = self.walk(self.bad_both)
        self.assertEqual((keys, stored), (["DOWN"], [self.source]))
        self.assertEqual(walk.route.adjacency_outcome, "contradiction")

    def test_temporary_valid_contradiction_cannot_be_healed(self):
        # The production driver classifies fresh arrivals before Walk.frame
        # can commit a stable destination. Observe all three publications.
        route = Route("down", 2)
        route.last = replace(Point.from_observation(self.source), row_stable=True)
        route.waiting = "DOWN"
        route.before_arrow("DOWN", self.source, generation=1, sequence=1, at=1.)
        for seq, ob in enumerate((self.good, self.bad_title, self.good), 2):
            route.observe_arrival(ob, generation=1, sequence=seq,
                                  at=1. + seq*.1, after=1.01)
            if seq == 3:
                self.assertEqual(route._arrow_witness.conflict, 3)
        self.assertEqual(route._arrow_witness.conflict, 3)
        with self.assertRaises(Halt):
            route.step(self.good)
        self.assertEqual(route.adjacency_outcome, "contradiction")

    def test_lack_of_third_row_is_not_contradiction(self):
        for source, dst in ((replace(self.source, adjacent_two_below=None), self.good),
                            (self.source, replace(self.good, adjacent_below=None))):
            with self.subTest():
                keys, stored, walk = self.walk(dst, source=source)
                self.assertEqual((keys, stored), (["DOWN"], [source, dst]))
                self.assertIsNone(walk.route._arrow_witness)

    def test_clipped_lower_title_keeps_unknown_distinct_from_conflict(self):
        title = np.roll(self.third.title, 70, axis=1)
        title[2:7, 0] = 140  # visibly clipped, not a complete rival title
        partial = replace(self.good, adjacent_below=replace(self.third, title=title))
        self.assertEqual(self.third.compare_row(partial.adjacent_below), "unverified")
        keys, stored, walk = self.walk(partial)
        self.assertEqual((keys, stored), (["DOWN"], [self.source, partial]))

    def test_source_echo_mismatch_to_hypothetical_destination_not_veto(self):
        keys, stored, walk = self.walk(self.source, self.source, self.good)
        self.assertEqual((keys, stored), (["DOWN"], [self.source, self.good]))
        self.assertEqual(walk.route.adjacency_outcome, "verified_one_row")

    def test_passive_latches_first_contradiction_no_link(self):
        route = Route("down", 2)
        route.last = replace(Point.from_observation(self.source), row_stable=True)
        route.waiting = "DOWN"
        route.before_arrow("DOWN", self.source, generation=1, sequence=1, at=1.)
        for seq, ob in enumerate((self.source, self.bad_title, self.good), 2):
            route.observe_passive_down(ob, generation=1, sequence=seq,
                                       at=float(seq), after=1.01)
            if seq == 2:
                self.assertIsNone(route._arrow_witness.conflict)
            if seq == 3:
                self.assertEqual(route._arrow_witness.passive_state, "contradiction")
            self.assertIsNone(route._arrival_link(Point.from_observation(ob)))
        self.assertEqual(route._arrow_witness.conflict, 3)
        self.assertIsNone(route._arrow_witness.first)
        self.assertIsNone(route._arrow_witness.identity)

    def test_partial_art_departure_with_both_title_pairs_unknown_vetoes(self):
        route = Route("down", 2)
        rng = np.random.default_rng(331)
        def distinct_art(row):
            return replace(row, thumbnail=rng.integers(0, 256, row.thumbnail.shape,
                                                         dtype=np.int16))
        source = replace(self.source,
                         adjacent_below=distinct_art(self.source.adjacent_below),
                         adjacent_two_below=distinct_art(self.source.adjacent_two_below))
        route.last = replace(Point.from_observation(source), row_stable=True)
        route.waiting = "DOWN"
        route.before_arrow("DOWN", source, generation=1, sequence=1, at=1.)
        def clipped(mask):
            out = mask.copy()
            out[2:7, 0] = 140
            return out
        a = source.sig.row
        b = source.adjacent_below
        # Preserve old pane semantics to avoid using a different-song cue.
        # Both right-row titles are clipped and not independently known;
        # their artwork places B in the selected row and A above it.
        ob = replace(source, sig=replace(source.sig,
            row=replace(b, title=clipped(a.title))),
            adjacent_above=replace(a, title=clipped(b.title)),
            adjacent_below=source.sig.row)
        self.assertEqual((b.compare_row(ob.sig.row, tracked=True),
                          a.compare_row(ob.adjacent_above, tracked=True),
                          source.adjacent_two_below.compare_row(ob.adjacent_below)),
                         ("unverified", "unverified", "contradiction"))
        self.assertEqual(a.compare_row(ob.sig.row, tracked=True), "unverified")
        incomplete = replace(ob, adjacent_below=None)
        status = route.prepare_down_arrival(incomplete, generation=1, sequence=2,
                                            at=1.2, after=1.01)
        self.assertEqual(status, "unverified")
        self.assertIsNone(route._arrow_witness.conflict)
        status = route.prepare_down_arrival(ob, generation=1, sequence=3,
                                            at=1.3, after=1.01)
        self.assertEqual(route._arrow_witness.jackets.outcome, "unknown")
        self.assertEqual(status, "contradiction")
        self.assertEqual(route._arrow_witness.conflict, 3)
        self.assertFalse(route._arrow_witness.arrived)

    def test_final_only_fallback_retains_counterevidence(self):
        route = Route("down", 2)
        route.last = replace(Point.from_observation(self.source), row_stable=True)
        point = replace(Point.from_observation(self.bad_both), row_stable=True)
        route._assess_down_transition(point)
        self.assertEqual(route.adjacency_outcome, "contradiction")
        self.assertEqual(route.adjacency_detail["below"], "contradiction")
