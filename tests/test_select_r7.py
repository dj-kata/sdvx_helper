"""Synthetic one-original-root batch approval, with distinct jacket hashes."""
from math import inf, nan, nextafter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import demo_select_propose as demo, select_propose as proposal
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs
from tools.select_review_single import single_root_failure

ROOT, ADV, EXH, FOURTH = ("chart_A_" + s for s in ("nov", "adv", "exh", "APPEND"))


class SingleRootTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "synthetic"
        root = demo.generate(self.base)
        calibration = self.base / "calibration.json"
        master = self.base / "master.json"
        out = self.base / "report"
        proposal.run(root, out, calibration, synthetic_master=master)
        inputs = load_inputs(root, out / "proposals.json", calibration, synthetic_master=master)
        self.s = ReviewSession(inputs, self.base / "work")
        self.item = self.s.rows[ADV]["evidence"][0]

    def failure(self):
        return single_root_failure(self.s, ADV, {ROOT})

    def test_three_independent_unrounded_thresholds(self):
        for i in range(3):
            for value in (0.999, nextafter(0.999, 0), None, nan, inf, -inf, True):
                with self.subTest(region=i, score=value):
                    self.item["similarities"] = [1.0] * 3
                    self.item["similarities"][i] = value
                    self.assertEqual(self.failure() is None, value == 0.999 and value is not True)
        for values in (None, [], [1, 1], [1] * 4):
            self.item["similarities"] = values
            self.assertTrue(self.failure())

    def test_no_substitute_evidence_or_reduced_two_roots(self):
        for field, value in (("digest", "0" * 64), ("source", EXH),
                             ("source", "chart_B_nov"), ("key", demo.chart_key("B", "nov"))):
            old = self.item[field]
            self.item[field] = value
            self.assertTrue(self.failure())
            self.item[field] = old
        self.s.rows[ADV]["evidence_count"] = 2
        self.assertTrue(self.s._batch_eligibility_reasons(ADV, {ROOT}))

    def test_global_separation_and_same_name_other_song(self):
        first, second = self.s.rows[ROOT]["global_candidates"][:2]
        for a, b, accepted in ((5, 9, True), (9, 13, True), (9, 12, False),
                               (10, 14, False), (0, 0, False)):
            first["distance"], second["distance"] = a, b
            self.assertEqual(self.failure() is None, accepted)
        first.update(song="other", title=self.s.rows[ADV]["proposal_title"], distance=0)
        second["distance"] = 9
        self.assertTrue(self.failure())

    def test_group_requires_normal_unique_complete_proposals(self):
        row = self.s.rows[EXH]
        for field, value in (("status", "pending"), ("proposal_key", None),
                             ("slot", "adv"), ("right_check", {"status": "unchecked"}),
                             ("exception_matches", ["x"]), ("duplicate_of", ROOT),
                             ("levels", [3, 8, 14, 16]), ("reasons", ["warning"])):
            old = row.get(field)
            row[field] = value
            self.assertTrue(self.failure(), field)
            row[field] = old
        for flag in ("individual", "imports", "aliases"):
            self.s.state[flag][EXH] = "flag"
            self.assertTrue(self.failure())
            self.s.state[flag].pop(EXH)
        self.assertIsNone(self.failure())

    def test_three_physical_slots_even_when_master_has_four(self):
        self.s._proposal_groups["A"].remove(FOURTH)
        self.assertTrue(self.failure())
        root = self.base / "captures"
        (root / FOURTH).rename(self.base / "unobserved")
        for source in (ROOT, ADV, EXH):
            slot = self.s.rows[source]["slot"]
            demo.levels_image((3, 8, 14, None), slot).save(root / source / "levels.png")
        out = self.base / "three_report"
        calibration = self.base / "calibration.json"
        master = self.base / "master.json"
        proposal.run(root, out, calibration, synthetic_master=master)
        inputs = load_inputs(root, out / "proposals.json", calibration, synthetic_master=master)
        session = ReviewSession(inputs, self.base / "three")
        self.assertEqual(session.batch_preview([ADV, ROOT])["eligible"], [ROOT, ADV])

    def test_selection_undo_and_approved_root(self):
        s = self.s
        self.assertIn(ADV, s.batch_preview([ADV])["excluded"])
        preview = s.batch_preview([ADV, ROOT])
        self.assertEqual(preview["eligible"], [ROOT, ADV])
        self.assertEqual(preview["changes"][1]["single_root"], ROOT)
        self.assertNotEqual(s.rows[ROOT]["hash16"], s.rows[ADV]["hash16"])
        s.approve_batch([ADV, ROOT])
        self.assertEqual(s.rows[ADV]["status"], "inferred")
        s.undo_batch()
        self.assertFalse(s.decisions)
        s.approve_batch([ROOT])
        s.approve_batch([ADV])
        s.undo_batch()
        self.assertEqual(set(s.decisions), {ROOT})
        s.decide(ROOT, s.effective_key(ROOT), "pending")
        self.assertIn(ADV, s.batch_preview([ROOT, ADV])["excluded"])

    def test_approved_dependencies_survive_resume_but_not_correction(self):
        s = self.s
        s.approve_batch([ROOT, ADV, EXH])
        s.save()
        resumed = ReviewSession(s.inputs, s.work, resume=True)
        self.assertEqual(resumed.export(self.base / "first")[ADV]["status"], "approved")
        resumed.decide(ROOT, demo.chart_key("B", "nov"), "pending", manual=True, reason="wrong song")
        resumed.save()
        second = ReviewSession(s.inputs, s.work, resume=True)
        exported = second.export(self.base / "second")
        for dep in (ADV, EXH):
            self.assertTrue(second.decisions[dep]["recheck"])
            self.assertEqual(exported[dep]["status"], "pending")

    def test_missing_approval_not_equivalent_to_unchanged_approval(self):
        s = self.s
        s.approve_batch([ROOT, ADV])
        del s.decisions[ROOT]
        with self.assertRaises(ValueError):
            s.save()
        with self.assertRaises(ValueError):
            s._export_decisions()

    def test_unselected_sibling_alias_cannot_invalidate_approval(self):
        s = self.s
        s.approve_batch([ROOT, ADV])
        with self.assertRaises(ValueError):
            s.set_alias(EXH, "alias")
        self.assertNotIn(EXH, s.state["aliases"])
        self.assertEqual(s.decisions[ADV]["status"], "approved")
        s.set_alias(ROOT, "alias")
        self.assertTrue(s.decisions[ADV]["recheck"])
        s.save()
