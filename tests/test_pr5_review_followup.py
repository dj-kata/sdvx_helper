"""PR 5 follow-up. Generated fixtures only, isolated work/registration directories.

Run from sdvx_helper root with PYTHONPATH including this file's directory:
    python -B -m unittest -v test_pr5_review_followup
"""
import bz2
import json
import pickle
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import demo_select_propose as demo
from tools import select_propose as pr4
from tools import select_register as pr1
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs


class ReviewFollowup(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.cal = self.base / "calibration.json"
        self.report = self.base / "report" / "proposals.json"
        self.work = self.base / "review"
        self.dest = self.base / "registration"

    def partial_calibration(self, isolated=False):
        root = demo.generate(self.base)
        master = self.base / "master.json"
        data = json.loads(master.read_text(encoding="utf-8"))
        from PIL import Image
        with Image.open(root / "chart_A_exh" / "jacket.png") as img:
            data["jacket"]["exh"]["A"] = demo.old_hash(img)
        demo.write_json(master, data)
        if isolated:
            # Exercise the normal PR1 file format using a temporary in-test
            # catalogue exclusively. Never write to the repository master.
            catalogue = self.base / "fixture.sdvxh"
            catalogue.write_bytes(bz2.compress(pickle.dumps(json.loads(
                master.read_text(encoding="utf-8")))))
            self.enterContext(patch.object(pr4, "MASTER", catalogue))
            self.enterContext(patch.object(pr1, "MASTER", catalogue))
            master = None
        config = json.loads(self.cal.read_text(encoding="utf-8"))
        config["right"] = [r for r in config["right"] if r["slot"] != "nov"]
        demo.write_json(self.cal, config)
        pr4.run(root, self.report.parent, self.cal, synthetic_master=master)
        self.inputs = load_inputs(root, self.report, self.cal, synthetic_master=master)
        session = ReviewSession(self.inputs, self.work)
        direct, dependent = "chart_A_nov", "chart_A_adv"
        self.assertEqual(session.rows[direct]["status"], "direct")
        self.assertTrue(session.rows[direct]["right_check"]["visual_review_required"])
        self.assertEqual(session.rows[dependent]["status"], "inferred")
        self.assertEqual(session.rows[dependent]["right_check"]["status"], "match")
        self.assertIn(dependent, session.batch_preview([dependent])["excluded"])
        session.decide(direct, session.effective_key(direct), "approved",
                       stable_normal=True, manual=True, reason="Synthetic fixture")
        session.approve_batch(["chart_A_exh", dependent])
        session.save()
        return session, direct, dependent

    def test_control_reopen_and_hold(self):
        _, direct, dependent = self.partial_calibration()
        session = ReviewSession(self.inputs, self.work, resume=True)
        self.assertEqual(session.decisions[dependent]["status"], "approved")
        session.decide(direct, session.effective_key(direct), "pending", manual=True, reason="hold")
        self.assertEqual(session.decisions[dependent]["status"], "pending")
        self.assertTrue(session.decisions[dependent]["recheck"])
        session.save()
        self.assertNotEqual(session.export(self.dest)[dependent]["status"], "approved")

    def test_unverified_root_confirmation_missing_on_resume(self):
        """R13. Drop only the required manual decision, keep inferred batch approval."""
        self.assert_missing_root_rejected(isolated=False)

    def test_missing_root_isolated_pr1_output(self):
        """R13. Same issue on the PR1 output path with an in-test master."""
        self.assert_missing_root_rejected(isolated=True)

    def assert_missing_root_rejected(self, isolated):
        _, direct, dependent = self.partial_calibration(isolated)
        path = self.work / "review_state.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["decisions"][direct]
        demo.write_json(path, data)
        try:
            session = ReviewSession(self.inputs, self.work, resume=True)
            result = session.export(self.dest)
        except ValueError:
            return  # Refusing a stale session is also safe.
        if isolated and result.get(dependent, {}).get("status") == "approved":
            self.assertEqual(pr1.read(self.dest / "decisions.json"), result)
            pr1.run(self.inputs.root, self.dest)
            self.assertIn(result[dependent]["key"], pr1.read(self.dest / "addon.json")["normal"])
        self.assertNotEqual(result.get(dependent, {}).get("status"), "approved",
                            "The sole unverified root no longer has its required confirmation")

    def registration(self, transition=None):
        """Same public catalogue as the project test, generated PNGs only."""
        root = self.base / "captures"
        root.mkdir()
        demo.calibration(self.base)
        master, charts, _ = pr4.load_master()
        key = next(k for k, c in charts.items() if c["slot"] == "nov" and
                   tuple(master["titles"][c["song"]][3:7]) == demo.LEVELS)
        demo.capture(root, "chart_valid", demo.jacket(9182), "nov",
                     levels=demo.LEVELS, title_seed=100)
        if transition:
            demo.capture(root, "chart_transition", demo.jacket(900), "nov",
                         title_seed=999, meta=transition)
        pr4.run(root, self.report.parent, self.cal)
        inputs = load_inputs(root, self.report, self.cal)
        s = ReviewSession(inputs, self.work)
        s.decide("chart_valid", key, "approved", stable_normal=True, manual=True,
                 reason="Generated test, isolated registration")
        if transition:
            self.assertEqual(s.rows["chart_transition"]["status"], "invalid")
            s.decide("chart_transition", None, "rejected", manual=True, reason="transition")
        s.save()
        out = s.export(self.dest)
        self.assertEqual(set(out), {"chart_valid"})
        pr1.run(root, self.dest)
        self.assertEqual(pr1.read(self.dest / "addon.json")["normal"],
                         {key: s.rows["chart_valid"]["hash16"]})
        ledger = s.ledger(exported=out, registration=self.dest)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["normal_approved"], 1)
        self.assertEqual(set(ledger["registration_missing_keys"]),
                         set(pr1.read(self.dest / "missing.json")))
        self.assertNotIn(key, ledger["registration_missing_keys"])

    def test_control_normal(self):
        self.registration()

    def test_excluded_transition_does_not_break_ledger(self):
        """R14. PR1 drops the hash for transition captures; PR4 retains it."""
        self.registration({"transition": True})

    def test_excluded_unstable_does_not_break_ledger(self):
        self.registration({"stable": False})


if __name__ == "__main__":
    unittest.main()
