"""Synthetic row-phase counterexamples, independent of game captures."""
from dataclasses import replace
import unittest

import numpy as np

from tests import test_select_collection_r40 as generated
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Point, Route


def strip(seed, width):
    rng = np.random.default_rng(seed)
    result = np.zeros((15, width), dtype=np.int16)
    x = 4
    while x < width - 10:
        w, y, h = (int(rng.integers(2, 6)), int(rng.integers(1, 5)),
                   int(rng.integers(5, 11)))
        result[y:y+h, x:x+w] = int(rng.integers(110, 240))
        result[y:y+2, x:x+w+3] = 200
        x += int(rng.integers(7, 15))
    return result


def phase(mask, x, *, margin=False):
    row = mask[:, x:x+402].copy()
    if margin:
        row[:, :8] = 0
        row[:, -28:] = 0
    return row


class RowPhases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generated.RowTransitions.setUpClass()

    def setUp(self):
        self.scene = generated.RowTransitions()
        a, b, c = self.scene.cases()
        rng = np.random.default_rng(773)
        def distinct(row):
            return replace(row, thumbnail=rng.integers(0, 256, row.thumbnail.shape,
                                                         dtype=np.int16))
        selected, next_row, third = (distinct(a.sig.row), distinct(a.adjacent_below),
                                     distinct(a.adjacent_two_below))
        self.a = replace(a, sig=replace(a.sig, row=selected),
                         adjacent_below=next_row, adjacent_two_below=third)
        self.b = replace(b, sig=replace(b.sig, row=next_row), adjacent_above=selected)
        self.c = replace(c, sig=replace(c.sig, row=third), adjacent_above=next_row)
        self.base = selected
        self.strip = strip(2027, 1300)
        self.first = replace(self.base, title=phase(self.strip, 0, margin=True))
        self.other = replace(self.base, title=phase(self.strip, 120, margin=True))

    def route(self, source):
        route = Route("down", 2)
        route.last = replace(Point.from_observation(source), row_stable=True)
        route.waiting = "DOWN"
        route.before_arrow("DOWN", source, generation=1, sequence=1, at=1.)
        return route

    def row_at(self, x, *, margin=False):
        return replace(self.base, title=phase(self.strip, x, margin=margin))

    def source(self, row):
        return replace(self.a, sig=replace(self.a.sig, row=row))

    def destination(self, row):
        return replace(self.b, adjacent_above=row, adjacent_below=self.a.adjacent_two_below)

    @staticmethod
    def feed(route, ob, seq, at):
        return route.prepare_down_arrival(ob, generation=1, sequence=seq,
                                          at=at, after=1.01, passive=True)

    def test_apparently_complete_shift_is_ambiguous_not_match(self):
        self.assertFalse(cap._may_scroll(self.first.title))
        self.assertFalse(cap._may_scroll(self.other.title))
        self.assertTrue(cap._different_text(self.first.title, self.other.title))
        # A pair-only diagnostic may flag a candidate phase. Ordinary
        # untracked comparisons must not discard a fixed-text contradiction
        # in the absence of an actual same-row movement history.
        self.assertEqual(self.first.compare_row(self.other), "contradiction")
        self.assertEqual(self.first.compare_row(self.other, tracked=True), "unverified")
        self.assertFalse(self.first.same_position(self.other))

    def test_clear_fixed_different_title_same_art_remains_conflict(self):
        other = replace(self.first, title=phase(strip(444, 800), 0, margin=True))
        self.assertEqual(self.first.compare_row(other), "contradiction")
        self.assertEqual(self.base.compare_row(replace(self.base,
            title=self.b.sig.row.title)), "contradiction")

    def test_different_art_does_not_gain_phase_proof(self):
        other = replace(self.other, thumbnail=self.b.sig.row.thumbnail)
        self.assertEqual(self.first.compare_row(other), "contradiction")

    def test_passive_one_row_movement_without_title_identity(self):
        route = self.route(self.source(self.first))
        for seq, row in enumerate((self.row_at(80), self.row_at(100), self.other), 2):
            self.assertEqual(self.feed(route, self.destination(row), seq, 1+seq*.12), "destination")
            self.assertIsNone(route._arrow_witness.conflict)
        w = route._arrow_witness
        self.assertEqual(w.jackets.outcome, "one_row")
        self.assertEqual(w.jackets.pairs["above"]["text"], "unverified")
        self.assertIsNone(w.first)
        self.assertIsNone(w.identity)
        self.assertIsNone(route._arrival_link(Point.from_observation(self.destination(self.other))))

    def long_chain(self):
        # Three observations of one generated text strip. Its naturally
        # blank gaps at the pane edge are part of the strip, not a change
        # to the title or a separate per-frame masking operation.
        raw = strip(2027, 1300)
        raw[:, :8] = 0
        raw[:, 374:402] = 0
        raw[:, 754:782] = 0
        first, middle, last = (replace(self.base, title=phase(raw, x))
                               for x in (0, 300, 380))
        self.assertEqual(first.compare_row(last), "contradiction")
        self.assertTrue(cap._shared_title_extent(first.title, middle.title))
        self.assertFalse(cap._shared_title_extent(first.title, last.title))
        from tools.select_collection_start import _position_shift
        self.assertEqual(_position_shift(middle.title, last.title), "unique")
        return first, middle, last

    def test_recent_shift_can_extend_ambiguity_not_identity(self):
        first, middle, last = self.long_chain()
        route = self.route(self.source(first))
        final = self.destination(last)
        self.assertEqual(self.feed(route, self.destination(middle), 2, 1.2), "destination")
        self.assertEqual(self.feed(route, final, 3, 1.3), "destination")
        w = route._arrow_witness
        self.assertIsNone(w.conflict)
        self.assertEqual(w.jackets.pairs["above"]["text"], "unverified")
        self.assertTrue(w.jackets.pairs["above"]["phase_ambiguity"])
        self.assertIsNone(w.first)
        point = replace(Point.from_observation(final), row_stable=True)
        route._assess_down_transition(point)
        self.assertEqual(route.adjacency_detail["above"], "unverified")
        self.assertNotEqual(route.adjacency_outcome, "verified_one_row")
        # A subsequent clear fixed-title conflict cannot be forgiven by
        # previous motion ambiguity, even though all three arts match.
        fixed = replace(last, title=self.b.sig.row.title)
        self.assertEqual(self.feed(route, self.destination(fixed), 4, 1.4), "contradiction")
        self.assertEqual(w.conflict, 4)

    def test_ambiguity_history_needs_fresh_same_row_layout(self):
        first, middle, last = self.long_chain()
        for mode in ("none", "gap", "missing"):
            with self.subTest(mode=mode):
                route = self.route(self.source(first))
                if mode != "none":
                    self.assertEqual(self.feed(route, self.destination(middle), 2, 1.2),
                                     "destination")
                if mode == "missing":
                    self.feed(route, replace(self.destination(middle), adjacent_below=None),
                              3, 1.3)
                self.assertEqual(self.feed(route, self.destination(last), 4,
                                           1.6 if mode == "gap" else 1.4), "contradiction")
                self.assertEqual(route._arrow_witness.conflict, 4)

    def test_phase_ambiguity_does_not_authorize_art_only_save(self):
        source = self.source(self.first)
        for row, allowed in ((self.first, True), (self.other, False)):
            route = self.route(source)
            dest = self.destination(row)
            if not allowed:
                # Supply actual consecutive scrolling samples in the same
                # mapped upper row; a one-frame candidate is now a veto.
                for sequence, x in ((2, 80), (3, 100)):
                    route.prepare_down_arrival(self.destination(self.row_at(x)),
                        generation=1, sequence=sequence, at=1+sequence*.1, after=1.01)
            self.assertEqual(route.prepare_down_arrival(
                dest, generation=1, sequence=4, at=1.4, after=1.01),
                "destination")
            # Model the remaining independent candidate/stability fields;
            # the only difference is the positive vs uncertain upper title.
            w = route._arrow_witness
            point = replace(Point.from_observation(dest), row_stable=True)
            w.first = point
            w.identity = 19
            w.jacket_continuous = True
            w.jacket_first_sequence = 2
            self.assertEqual(route._art_arrival_ready(point, 19, True), allowed)

    @staticmethod
    def common_word_pair(row):
        # Independent generated glyph strips. The only shared component is
        # one edge word; both whole masks are fixed and have empty margins.
        word = strip(4981, 90)
        a = np.zeros_like(row.title)
        b = np.zeros_like(row.title)
        a[:, 8:268] = strip(4448, 260)
        a[:, 278:368] = word
        b[:, 8:98] = word
        b[:, 108:368] = strip(9959, 260)
        return replace(row, title=a), replace(row, title=b)

    def fixed_overlap_case(self, role):
        original = {
            "above": self.a.sig.row, "expected": self.a.adjacent_below,
            "below": self.a.adjacent_two_below}[role]
        before, after = self.common_word_pair(original)
        self.assertFalse(cap._may_scroll(before.title))
        self.assertFalse(cap._may_scroll(after.title))
        self.assertTrue(cap._different_text(before.title, after.title))
        # Independently prove the setup is the risky common-edge overlap,
        # not simply two unrelated masks with no overlap at all.
        self.assertEqual(before.compare_row(after, tracked=True), "unverified")
        if role == "above":
            source = self.source(before)
            destination = self.destination(after)
            good = self.destination(before)
        elif role == "expected":
            source = replace(self.a, adjacent_below=before)
            destination = replace(self.destination(self.a.sig.row),
                                  sig=replace(self.b.sig, row=after))
            good = replace(destination, sig=replace(destination.sig, row=before))
        else:
            source = replace(self.a, adjacent_two_below=before)
            destination = replace(self.destination(self.a.sig.row), adjacent_below=after)
            good = replace(destination, adjacent_below=before)
        return source, destination, good

    def test_single_fixed_overlap_latches_in_all_mapped_rows(self):
        for role in ("expected", "above", "below"):
            for passive in (False, True):
                with self.subTest(role=role, passive=passive):
                    source, bad, good = self.fixed_overlap_case(role)
                    route = self.route(source)
                    w = route._arrow_witness
                    self.assertEqual(route.prepare_down_arrival(
                        bad, generation=1, sequence=2, at=1.2, after=1.01,
                        passive=passive), "contradiction")
                    self.assertEqual(w.conflict, 2)
                    self.assertFalse(w.arrived)
                    self.assertIsNone(w.first)
                    route.prepare_down_arrival(good, generation=1, sequence=3,
                        at=1.3, after=1.01, passive=passive)
                    self.assertEqual(w.conflict, 2)

    def test_stationary_source_echo_cannot_supply_phase_motion(self):
        source, bad, _ = self.fixed_overlap_case("below")
        route = self.route(source)
        # An arbitrary amount of old-layout time supplies no motion in the
        # new mapped lower row. It must not authorize a partial word match.
        for i in range(2, 6):
            route.prepare_down_arrival(source, generation=1, sequence=i,
                at=1+i*.04, after=1.01)
        self.assertEqual(route.prepare_down_arrival(bad, generation=1,
            sequence=6, at=1.3, after=1.01), "contradiction")
        self.assertEqual(route._arrow_witness.conflict, 6)

    def test_horizontal_difficulty_change_cannot_ignore_common_word(self):
        before, after = self.common_word_pair(self.a.adjacent_below)
        source = replace(self.a, adjacent_below=before)
        dest = replace(source, slot=(source.slot+1)%4, adjacent_below=after)
        route = Route("all", 2)
        route.last = replace(Point.from_observation(source), row_stable=True)
        route.waiting = "RIGHT"
        route.before_arrow("RIGHT", source, generation=1, sequence=1, at=1.)
        with self.assertRaisesRegex(Halt, "neighboring row contradiction"):
            route.observe_arrival(dest, generation=1, sequence=2, at=1.2, after=1.01)
        self.assertFalse(route._arrow_witness.valid)

    def test_wrong_lower_and_skip_remain_vetoes(self):
        source = self.source(self.first)
        route = self.route(source)
        wrong = replace(self.destination(self.other), adjacent_below=replace(
            source.adjacent_two_below, title=self.a.sig.row.title))
        self.assertEqual(self.feed(route, wrong, 2, 1.2), "contradiction")
        self.assertEqual(route._arrow_witness.conflict, 2)
        route = self.route(source)
        self.assertEqual(self.feed(route, self.c, 2, 1.2), "skip")
        self.assertIsNotNone(route._arrow_witness.skip)


if __name__ == "__main__":
    unittest.main()
