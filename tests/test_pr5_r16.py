"""R16 for sdvx_helper PR 5. Generated images only, isolated temporary output.

Place in tests/ and run from the repository root:
    python -B -m unittest discover -s tests -p test_pr5_r16.py -v
"""
from contextlib import redirect_stdout
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import demo_select_propose as demo
from tools import select_propose as pr4
from tools import select_register as pr1
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs


class ExclusionIntegrity(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.base / "captures"
        self.root.mkdir()
        self.cal = self.base / "calibration.json"
        demo.calibration(self.base)
        master, charts, _ = pr4.load_master()
        self.key = next(k for k, c in charts.items()
                        if c["slot"] == "nov" and
                        tuple(master["titles"][c["song"]][3:7]) == demo.LEVELS)
        demo.capture(self.root, "chart_valid", demo.jacket(9182), "nov", title_seed=100)
        self.skip = demo.capture(self.root, "chart_skip", demo.jacket(900),
                                 "nov", title_seed=999)
        (self.skip / "title_right.png").unlink()

    def round_trip(self, name, transition):
        demo.write_json(self.skip / "meta.json", {"transition": transition})
        report = self.base / ("report_" + name)
        pr4.run(self.root, report, self.cal)
        inputs = load_inputs(self.root, report / "proposals.json", self.cal)
        s = ReviewSession(inputs, self.base / ("work_" + name))
        row = s.rows["chart_skip"]
        self.assertTrue(row["invalid"])
        self.assertIn("missing_title_right", row["reasons"])
        self.assertEqual("transition" in row["reasons"], transition)
        s.decide("chart_valid", self.key, "approved", manual=True,
                 stable_normal=True, reason="Artificial test fixture")
        s.decide("chart_skip", None, "rejected", manual=True, reason="Incomplete")
        s.save()
        dest = self.base / ("registration_" + name)
        exported = s.export(dest)
        self.assertEqual(set(exported), {"chart_valid"})
        with redirect_stdout(io.StringIO()):
            pr1.run(self.root, dest)
        self.assertEqual(pr1.read(dest / "addon.json")["normal"],
                         {self.key: s.rows["chart_valid"]["hash16"]})
        return s, exported, dest

    @staticmethod
    def skip_info(dest):
        report = pr1.read(dest / "review.json")
        return report, next(r for r in report["captures"] if r["source"] == "chart_skip")

    def test_current_exclusion_and_assignment_still_work(self):
        s, exported, dest = self.round_trip("current", True)
        _, skipped = self.skip_info(dest)
        self.assertNotIn("hash", skipped)
        self.assertEqual(skipped["error"], "transition")
        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["normal_approved"], 1)
        key = next(iter(pr1.read(dest / "missing.json")))
        self.assertEqual(s.write_assignment(self.base / "assignment",
                          export_path=dest / "export.json", registration=dest,
                          selected=[key]), [key])

    def test_incomplete_without_transition_can_have_a_pr1_hash(self):
        s, exported, dest = self.round_trip("stable", False)
        _, skipped = self.skip_info(dest)
        self.assertIn("hash", skipped)
        self.assertNotIn("error", skipped)
        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])

    def test_wrong_exclusion_error_rejected(self):
        s, exported, dest = self.round_trip("bad_reason", True)
        report, skipped = self.skip_info(dest)
        skipped["error"] = "not a transition"
        demo.write_json(dest / "review.json", report)
        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "registration_failed")
        self.assertIsNone(ledger["registration_missing_keys"])

    def test_hash_reintroduced_on_excluded_capture_rejected(self):
        s, exported, dest = self.round_trip("bad_hash", True)
        report, skipped = self.skip_info(dest)
        skipped["hash"] = "e" * 64
        demo.write_json(dest / "review.json", report)
        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "registration_failed")
        self.assertIsNone(ledger["registration_missing_keys"])

    def test_previous_untouched_registration_cannot_authorize_assignment(self):
        # Nothing in either report or registration folder is hand-edited.
        # The metadata alone changes, so the PNG digest and decisions are equal.
        old, prev, older = self.round_trip("before", False)
        current, now, newer = self.round_trip("after", True)
        self.assertEqual(prev, now)
        self.assertEqual(old.rows["chart_skip"]["digest"], current.rows["chart_skip"]["digest"])
        self.assertNotEqual(old.rows["chart_skip"]["meta_sha256"],
                            current.rows["chart_skip"]["meta_sha256"])
        self.assertIn("hash", self.skip_info(older)[1])
        self.assertEqual(self.skip_info(newer)[1]["error"], "transition")
        key = next(iter(pr1.read(older / "missing.json")))
        target = self.base / "incorrect_assignment"
        with self.assertRaises(ValueError):
            current.write_assignment(target, export_path=newer / "export.json",
                                     registration=older, selected=[key])
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
