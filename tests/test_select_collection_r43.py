"""Synthetic local diagnostics; never actual game input or approval files."""
from dataclasses import replace
import json
from pathlib import Path
import unittest

import numpy as np

from tools import select_collection_capture as cap
from tools.select_collection_variants import VariantPolicy, _Reference
from tools.select_propose_image import DIGIT_X
import test_select_collection_r33 as r33


class VariantDiagnostics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r33.StaticVariant.setUpClass()
        cls.first = r33.StaticVariant.first
        cls.ref = cls.first[3]
        cls.policy = r33.StaticVariant.policy

    def diagnose(self, ob):
        before = [p.tobytes() for ref in self.policy.references for p in ref.parts.values()]
        actual = self.policy.assess(ob)
        result = self.policy.diagnose(ob)
        self.assertEqual((result["approved"], result["reason"], result["trackable"]),
                         (actual.approved, actual.reason, actual.trackable))
        self.assertEqual(before, [p.tobytes() for ref in self.policy.references for p in ref.parts.values()])
        data = json.dumps(result, allow_nan=False)
        self.assertNotIn(str(self.policy.root), data)
        self.assertNotIn(self.ref.sig.exact_key.hex(), data)
        return result

    def test_anchor_result_logged_at_each_applicable_frame(self):
        for index in (0, 2, 3):
            with self.subTest(slot=index):
                result = self.diagnose(self.first[index])
                self.assertTrue(result["approved"])
                self.assertEqual(result["reason"], "exact reference")
                self.assertTrue(result["geometry_equal"])
                self.assertTrue(result["levels_equal"])
                self.assertEqual(result["regions"]["jacket_center"]["changed"], 0)
                self.assertEqual(result["regions"]["difficulty"]["changed"], 0)
        adv = self.diagnose(self.first[1])
        self.assertFalse(adv["applicable"])
        self.assertFalse(adv["approved"])
        self.assertNotIn("regions", adv)

    def test_independent_semantic_level_geometry_and_pixel_mismatches(self):
        result = self.diagnose(replace(self.ref, levels=(self.ref.levels[0]+1, *self.ref.levels[1:])))
        self.assertFalse(result["levels_equal"])
        self.assertTrue(result["geometry_equal"])
        self.assertFalse(result["approved"])
        self.assertEqual(result["regions"]["levels"]["changed"], 0)
        size, bounds, flip, rotation = self.ref.geometry
        result = self.diagnose(replace(self.ref, geometry=(size, bounds, not flip, rotation)))
        self.assertFalse(result["geometry_equal"])
        self.assertTrue(result["levels_equal"])
        self.assertFalse(result["approved"])
        self.assertEqual(result["regions"]["levels"]["changed"], 0)

    def test_same_number_does_not_hide_changed_digit_value_or_binary(self):
        # The normalized digit is clamped to [0,1]; pick synthetic observed
        # ink with sufficient certainty, then change its RGB without changing
        # the observation's independently measured semantic level tuple.
        a = np.asarray(self.ref.parts["levels"])
        x, y = DIGIT_X[0]+27, 20
        digit = a[y:y+50,x:x+27,:].min(axis=2)
        yy, xx = np.argwhere(digit >= 240)[0]
        current = r33.paint(self.ref, "levels", (x+xx,y+yy,x+xx,y+yy),(230,230,230))
        result = self.diagnose(current)
        changed = result["regions"]["digits"]["nov"]["ones"]
        self.assertTrue(result["levels_equal"])
        self.assertFalse(result["approved"])
        self.assertGreater(changed["rgb"]["max_rgb"],6)
        self.assertEqual(changed["value_changed"],1)
        self.assertEqual(changed["binary_shape_changed"],0)
        current = r33.paint(self.ref, "levels", (x+xx,y+yy,x+xx,y+yy),(190,190,190))
        changed = self.diagnose(current)["regions"]["digits"]["nov"]["ones"]
        self.assertEqual(changed["value_changed"],1)
        self.assertEqual(changed["binary_shape_changed"],1)

    def test_level_background_and_digits_are_reported_separately(self):
        current = r33.paint(self.ref, "levels", (0,0,0,0),(255,0,255))
        report = self.diagnose(current)
        self.assertFalse(report["approved"])
        regions = report["regions"]
        self.assertEqual(regions["level_background"]["changed"],1)
        self.assertEqual(sum(v["value_changed"] for d in regions["digits"].values() for v in d.values()),0)

    def test_pane_metrics_separate_rgb_glyph_and_background(self):
        weak = r33.weak(self.ref)
        result = self.diagnose(weak)
        self.assertTrue(result["approved"])
        for stats in result["regions"]["panes"].values():
            self.assertGreater(stats["background"]["changed"],0)
            self.assertEqual(stats["glyph_changed"],0)
        moved = r33.shifted(self.ref, 7)
        result = self.diagnose(moved)
        self.assertFalse(result["approved"])
        self.assertGreater(result["regions"]["panes"]["left title"]["glyph_changed"],0)
        self.assertEqual(result["regions"]["panes"]["artist"]["glyph_changed"],0)
        self.assertGreater(result["regions"]["panes"]["right title"]["glyph_changed"],0)

    def test_center_badge_cause_independently_counted_even_with_missing_geometry(self):
        current = r33.paint(self.ref,"jacket",(190,340,190,340),"red")
        current = r33.paint(current,"difficulty",(0,0,0,0),"blue")
        current = replace(current, geometry=None)
        result = self.diagnose(current)
        self.assertFalse(result["approved"])
        self.assertIsNone(result["observed_geometry"])
        self.assertEqual(result["regions"]["jacket_center"]["changed"],1)
        self.assertEqual(result["regions"]["difficulty"]["changed"],1)

    def test_metrics_unavailable_for_missing_reference_not_fabricated(self):
        current = r33.paint(self.ref, "title", (0,0,0,0),"blue")
        policy = VariantPolicy(Path("/synthetic"), self.policy.references[:2] + (
            _Reference(self.ref.sig.exact_key, self.ref.geometry, self.ref.levels, None),))
        r = policy.diagnose(current)
        self.assertFalse(r["approved"])
        self.assertTrue(r["metrics_unavailable"])
        self.assertNotIn("regions",r)

    def test_signature_mismatch_cannot_be_reported_as_an_approved_comparison(self):
        other = r33.changed(self.ref, self.first[0].parts)
        result = self.diagnose(replace(other, sig=self.ref.sig))
        self.assertFalse(result["approved"])
        self.assertTrue(result["metrics_unavailable"])
        self.assertNotIn("regions", result)
