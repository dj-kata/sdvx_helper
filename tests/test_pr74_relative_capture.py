"""PR 5 / #74. Generated captures and isolated registration with relative paths.

Place this file in tests/ and run from the repository root:
    python -B -m unittest discover -s tests -p test_pr74_relative_capture.py -v
"""
import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import demo_select_propose as demo
from tools import select_propose as proposal
from tools import select_register as register
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs


class RelativeRootLedger(unittest.TestCase):
    def check_roundtrip(self, *, relative, jacket):
        # Keep all artifacts outside the project, on the same drive as the
        # checkout so that the relative-path variant is also possible on Windows.
        base = Path(self.enterContext(TemporaryDirectory(dir=Path.cwd().parent)))
        actual = base / "captures"
        actual.mkdir()
        root = Path(os.path.relpath(actual)) if relative else actual
        self.assertTrue(root.samefile(actual))
        demo.calibration(base)
        master, charts, _ = proposal.load_master()
        key = next(k for k, c in charts.items() if c["slot"] == "nov"
                   and tuple(master["titles"][c["song"]][3:7]) == demo.LEVELS)
        demo.capture(actual, "chart_ok", demo.jacket(9182), "nov", title_seed=100)
        skip = demo.capture(actual, "chart_skip", demo.jacket(900), "nov",
                            title_seed=999, meta={"transition": True})
        if jacket == "missing":
            (skip / "jacket.png").unlink()
        elif jacket == "corrupt":
            (skip / "jacket.png").write_bytes(b"not a PNG")

        report = base / "report"
        cal = base / "calibration.json"
        proposal.run(root, report, cal)
        s = ReviewSession(load_inputs(root, report / "proposals.json", cal), base / "work")
        self.assertTrue(s.rows["chart_skip"]["invalid"])
        s.decide("chart_skip", None, "rejected", manual=True, reason="invalid fixture")
        s.decide("chart_ok", key, "approved", manual=True, stable_normal=True,
                 reason="artificial test fixture")
        s.save()
        dest = base / "export"
        exported = s.export(dest)
        self.assertEqual(set(exported), {"chart_ok"})
        with redirect_stdout(StringIO()):
            register.run(root, dest)
        self.assertEqual(register.read(dest / "addon.json")["normal"],
                         {key: s.rows["chart_ok"]["hash16"]})
        verdict = next(row for row in register.read(dest / "review.json")["captures"]
                       if row["source"] == "chart_skip")
        self.assertNotIn("hash", verdict)
        self.assertTrue(verdict.get("error"))
        if jacket != "ok":
            self.assertNotEqual(verdict["error"], "transition")

        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["normal_approved"], 1)
        missing = register.read(dest / "missing.json")
        self.assertEqual(set(ledger["registration_missing_keys"]), set(missing))
        target = next(iter(missing))
        result = s.write_assignment(base / "share", export_path=dest / "export.json",
                                    registration=dest, selected=[target])
        self.assertEqual(result, [target])
        self.assertEqual(register.read(base / "share" / "assignment.json"),
                         {target: missing[target]})

    def test_absolute_missing(self):
        self.check_roundtrip(relative=False, jacket="missing")

    def test_absolute_corrupt(self):
        self.check_roundtrip(relative=False, jacket="corrupt")

    def test_relative_transition_only(self):
        self.check_roundtrip(relative=True, jacket="ok")

    def test_relative_missing(self):
        self.check_roundtrip(relative=True, jacket="missing")

    def test_relative_corrupt(self):
        self.check_roundtrip(relative=True, jacket="corrupt")


if __name__ == "__main__":
    unittest.main()
