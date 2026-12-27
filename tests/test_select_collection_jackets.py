"""Generated tests for same-publication right-list displacement evidence."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

import numpy as np

from tools.select_collection_capture import RowEvidence
from tools.select_collection_jackets import assess_jackets, compare_jackets, evaluate_rows


def row(seed):
    rng = np.random.default_rng(seed)
    thumb = rng.integers(0, 256, (16,24,3), dtype=np.int16)
    title = np.zeros((14, 378), dtype=np.int16)
    for x in rng.choice(np.arange(45, 300, 4), 14, replace=False):
        title[3:10, x:x+3] = 140
    return RowEvidence(title, thumb)


def layout(*rows):
    return dict(zip(("above", "selected", "below", "two_below"), rows))


class DisplacementEvidence(TestCase):
    def setUp(self):
        self.u, self.a, self.b, self.c, self.d = [row(i) for i in range(5)]
        self.source = layout(self.u, self.a, self.b, self.c)

    def evaluate(self, *rows):
        return evaluate_rows(self.source, layout(*rows))

    def test_zero_and_one(self):
        self.assertEqual(self.evaluate(self.u,self.a,self.b,self.c).outcome, "source_echo")
        evidence = self.evaluate(self.a,self.b,self.c,self.d)
        self.assertEqual(evidence.outcome, "one_row")
        self.assertEqual(evidence.hypotheses["zero"]["state"], "rejected")
        self.assertEqual(evidence.hypotheses["two"]["state"], "rejected")
        self.assertTrue(evidence.distinct)
        json.dumps(evidence.as_dict(), allow_nan=False)

    def test_skip_detected_with_unknown_new_lower(self):
        evidence = self.evaluate(self.b,self.c,None,None)
        self.assertEqual(evidence.outcome, "skip_or_competing")
        self.assertEqual(evidence.hypotheses["two"]["state"], "matched")

    def test_partial_skip_never_composes(self):
        self.assertNotEqual(self.evaluate(self.b,None,self.d,None).outcome, "skip_or_competing")
        self.assertNotEqual(self.evaluate(None,self.c,self.d,None).outcome, "skip_or_competing")
        self.assertEqual(self.evaluate(self.b,self.c,self.d,None).outcome, "skip_or_competing")

    def test_incomplete_one_does_not_get_accepted(self):
        self.assertNotEqual(self.evaluate(self.a,self.b,None,self.d).outcome, "one_row")
        self.assertNotEqual(self.evaluate(None,self.b,self.c,self.d).outcome, "one_row")
        self.assertEqual(self.evaluate(self.a,self.b,self.d,self.c).outcome, "unknown")

    def test_optional_rows_zero_and_conflict(self):
        self.assertEqual(self.evaluate(None,self.a,self.b,None).outcome, "source_echo")
        self.assertEqual(self.evaluate(self.d,self.a,self.b,self.c).outcome, "unknown")
        self.assertEqual(self.evaluate(self.u,self.a,self.b,self.d).outcome, "unknown")
        self.assertNotEqual(self.evaluate(self.u,self.a,None,self.c).outcome, "source_echo")

    def test_duplicate_or_near_source_falls_back(self):
        for a,b,c in ((self.a,self.a,self.c), (self.a,self.b,self.b), (self.a,self.b,self.a),
                      (self.a,self.a,self.a), (self.a,self.b,replace(self.b,thumbnail=np.clip(
                          self.b.thumbnail+10,0,255)))):
            with self.subTest():
                e = evaluate_rows(layout(self.u,a,b,c), layout(a,b,c,self.d))
                self.assertFalse(e.distinct)
                self.assertEqual(e.outcome, "fallback")

    def test_duplicate_source_but_definite_competing_skip(self):
        # A and B share a jacket; C's distinct artwork rejects both zero
        # and one despite that duplicate, and the two-pair skip matches.
        e = evaluate_rows(layout(self.u,self.a,self.a,self.c),
                          layout(self.a,self.c,self.d,None))
        self.assertEqual(e.outcome, "skip_or_competing")

    def test_low_signal_and_structure_missing(self):
        flat = replace(self.c, thumbnail=np.full((16,24,3),150,dtype=np.int16))
        for c in (None, flat):
            e = evaluate_rows(layout(self.u,self.a,self.b,c), layout(self.a,self.b,c,self.d))
            self.assertEqual(e.outcome, "fallback")
            self.assertEqual(e.pairs["below"]["art_state"], "missing")
            self.assertIsNone(e.pairs["below"]["art"])
            self.assertIsNone(e.pairs["below"]["mae"])

    def test_ambiguous_not_distinct(self):
        brighter = replace(self.a, thumbnail=np.clip(self.a.thumbnail+12,0,255))
        e = compare_jackets(self.a, brighter)
        self.assertFalse(e["art"])
        self.assertEqual(e["art_state"], "ambiguous")
        self.assertGreater(e["mae"], 8)
        self.assertGreaterEqual(e["correlation"], .94)

    def test_art_displacement_and_text_evidence_independent(self):
        changed = replace(self.b, title=self.d.title)
        e = self.evaluate(self.a,changed,self.c,self.d)
        self.assertEqual(e.outcome, "one_row")
        self.assertEqual(e.pairs["expected"]["text"], "contradiction")
        self.assertTrue(e.pairs["expected"]["art"])
        # Missing title ink is not a text contradiction; actual production
        # detector withholds rows lacking title ink before calling us.
        unreadable = replace(self.b, title=np.zeros_like(self.b.title))
        e = self.evaluate(self.a,unreadable,self.c,self.d)
        self.assertEqual(e.outcome, "one_row")
        self.assertEqual(e.pairs["expected"]["text"], "unverified")

    def test_observation_adapter(self):
        def ob(u,a,b,c):
            return SimpleNamespace(sig=SimpleNamespace(row=a), adjacent_above=u,
                                   adjacent_below=b, adjacent_two_below=c)
        self.assertEqual(assess_jackets(ob(self.u,self.a,self.b,self.c),
                                       ob(self.a,self.b,self.c,self.d)).outcome, "one_row")
