"""Session verification through ordinary generated and external PR5 inputs."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo
from tools import select_propose as proposal
from tools import select_review_inputs as inputs
from tools import select_progress as events
from tools.select_review import ReviewSession
from tools.select_review_ui import image_bytes


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())) / "demo"
        self.root = demo.generate(self.base)
        self.out = self.base / "report"
        self.master = self.base / "master.json"
        self.calibration = self.base / "calibration.json"
        self.image = self.root / "chart_A_nov" / "jacket.png"

    def generate(self):
        return inputs.generate_inputs(self.root, self.out, self.calibration, synthetic_master=self.master)

    def test_one_analysis_handoff_and_external_resume(self):
        with patch.object(proposal, "calculate", wraps=proposal.calculate) as calculate:
            original = self.image.read_bytes()
            verified = self.generate()
            session = ReviewSession(verified, self.base / "work")
            self.assertEqual(calculate.call_count, 1)
            with patch.object(proposal, "decode_png", side_effect=AssertionError("unexpected decoding")):
                session.approve_batch(["chart_A_nov"])
                session.undo_batch()
                session.approve_batch(["chart_A_nov"])
                session.save()
                verified.revalidate()
                session.export(self.base / "export")
            self.assertEqual(calculate.call_count, 1)
            external = inputs.load_inputs(self.root, verified.report, self.calibration,
                                          synthetic_master=self.master)
            resumed = ReviewSession(external, session.work, resume=True)
            self.assertEqual(resumed.decisions, session.decisions)
            self.assertEqual(calculate.call_count, 2)
            self.assertEqual(self.image.read_bytes(), original)

    def test_external_report_changed_during_handoff(self):
        run = proposal.run

        def replace_report(*args, **kwargs):
            result = run(*args, **kwargs)
            changed = dict(result, rows=[])
            demo.write_json(self.out / "proposals.json", changed)
            return result

        with patch.object(proposal, "run", replace_report), self.assertRaises(ValueError):
            self.generate()

    def test_same_size_mtime_and_restoration_requires_verification(self):
        verified = self.generate()
        row = next(row for row in verified.rows if row["source"] == "chart_A_nov")
        original = self.image.read_bytes()
        stamp = self.image.stat()
        self.image.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        os.utime(self.image, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "jacket.png"):
            image_bytes(verified, row, "jacket.png")
        with self.assertRaisesRegex(ValueError, "jacket.png"):
            verified.revalidate()
        self.image.write_bytes(original)
        verified.check_memory(draft=True)
        with self.assertRaises(ValueError):
            verified.check_memory()
        verified.revalidate()
        self.assertEqual(image_bytes(verified, row, "jacket.png"), original)
        verified.check_memory()

    def test_every_file_and_auxiliary_input(self):
        unselected = self.root / "chart_transition" / "note.txt"
        unselected.write_bytes(b"note")
        verified = self.generate()
        for path in (self.master, self.calibration, self.base / "reference/digit_1.png",
                     verified.report, unselected, self.root / "chart_transition" / "title.png"):
            with self.subTest(path=path):
                before = path.read_bytes()
                path.write_bytes(before + b" ")
                with self.assertRaisesRegex(ValueError, path.name):
                    verified.revalidate()
                path.write_bytes(before)
                verified.revalidate()
        unselected.unlink()
        with self.assertRaises(ValueError):
            verified.revalidate()

    def test_memory_evidence_tamper(self):
        verified = self.generate()
        inferred = next(row for row in verified.rows if row.get("evidence"))
        inferred["evidence"][0]["digest"] = "0" * 64
        with self.assertRaises(ValueError):
            verified.check_memory(draft=True)

    def test_verification_race_and_cancel_before_marker(self):
        verified = self.generate()
        report = verified.report
        original = report.read_bytes()

        def race(stage, done, total):
            if stage == "原本照合" and done == total:
                report.write_bytes(original + b" ")

        def cancel(stage, done, total):
            if stage == "確定中（中断不可）":
                raise events.Cancelled()

        for handler, error in ((race, ValueError), (cancel, events.Cancelled)):
            with self.subTest(handler=handler):
                report.write_bytes(original)
                verified.revalidate()
                with events.scope(handler), self.assertRaises(error):
                    inputs.save_new_output(verified, self.base / "out",
                                           {"DEMO": "", "demo-decisions.json": {}},
                                           success_marker="demo-decisions.json")
                self.assertFalse((self.base / "out").exists())
