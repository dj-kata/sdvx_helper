"""PR5 immutable-source and transaction tests using only synthetic captures."""
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo
from tools import select_propose as proposal
from tools import select_review_inputs as review


class ReviewInputsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.fixture = Path(temporary.name) / "fixture"
        demo.generate(cls.fixture)
        proposal.run(cls.fixture / "captures", cls.fixture / "report",
                     cls.fixture / "calibration.json", synthetic_master=cls.fixture / "master.json")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "日本語 demo"
        shutil.copytree(self.fixture, self.path)
        self.root = self.path / "captures"
        self.cal = self.path / "calibration.json"
        self.master = self.path / "master.json"
        self.report = self.path / "report" / "proposals.json"
        self.work = self.path / "work"

    def inputs(self, **kwargs):
        return review.load_inputs(self.root, self.report, self.cal,
                                  **{"synthetic_master": self.master, **kwargs})

    def edit_report(self, change):
        data = json.loads(self.report.read_text(encoding="utf-8"))
        change(data)
        demo.write_json(self.report, data)

    def test_original_report_complete_and_state_revision(self):
        original = self.report.read_bytes()
        inputs = self.inputs()
        self.assertTrue(inputs.synthetic)
        self.assertEqual(len(inputs.rows), 9)
        self.assertEqual(inputs.revalidate().identity, inputs.identity)
        work = review.create_work(inputs, self.work)
        self.assertEqual(work["revision"], 0)
        self.assertEqual(review.load_state(inputs, self.work), work)
        # Save and resume with separate load_inputs, not a previously cached
        # in-process identity.
        work["decisions"] = {"chart_A_nov": {"status": "pending"}}
        saved = review.save_state(inputs, self.work, work, 0)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(review.load_state(self.inputs(), self.work), saved)
        self.assertEqual(self.report.read_bytes(), original)

    def test_tampered_candidate_unrecognized_field_missing_rows_duplicates(self):
        original = self.report.read_bytes()
        for mutate in (
            lambda d: d["rows"][0].update(proposal_key=demo.chart_key("B", "nov")),
            lambda d: d["rows"][0].update(hash16="f"*64),
            lambda d: d["rows"][0].update(new_unsupported_field=True),
            lambda d: d["rows"].pop(),
            lambda d: d["rows"].append(copy.deepcopy(d["rows"][0])),
            lambda d: d["rows"][0].update(source="../outside"),
            lambda d: d.update(labels={}),
            lambda d: d["counts"].update(total=True),
            lambda d: d["rows"][0].update(digest="f"*64),
        ):
            with self.subTest(mutation=mutate):
                self.report.write_bytes(original)
                self.edit_report(mutate)
                with self.assertRaises(ValueError):
                    self.inputs()

    def test_duplicate_json_key_and_evaluation_excluded(self):
        original = self.report.read_bytes()
        self.report.write_bytes(b'{"schema":"unused",' + original.lstrip()[1:])
        with self.assertRaises(ValueError):
            self.inputs()
        self.report.write_bytes(original)
        self.edit_report(lambda d: d["settings"].update(evaluation_excluded_songs=["A"]))
        with self.assertRaisesRegex(ValueError, "evaluation"):
            self.inputs()

    def test_png_metadata_added_capture_and_calibration_reference_changed(self):
        inputs = self.inputs()
        source = self.root / "chart_A_nov"
        path = source / "meta.json"
        path.write_text('{"stable":true}', encoding="utf-8")
        with self.assertRaises(ValueError):
            inputs.revalidate()
        path.unlink()
        assert inputs.revalidate().identity == inputs.identity
        spare = source / "extra.png"
        shutil.copyfile(source / "title.png", spare)
        with self.assertRaises(ValueError):
            inputs.revalidate()
        spare.unlink()
        shutil.copytree(source, self.root / "chart_duplicate")
        with self.assertRaises(ValueError):
            inputs.revalidate()
        shutil.rmtree(self.root / "chart_duplicate")
        reference = self.path / "reference" / "digit_1.png"
        # Bytes differ with the same pixels; a reference change still invalidates.
        reference.write_bytes(reference.read_bytes() + b"trailing")
        with self.assertRaises(ValueError):
            inputs.revalidate()

    def test_report_bytes_and_master_synthetic_boundary_on_resume(self):
        inputs = self.inputs()
        review.create_work(inputs, self.work)
        with self.assertRaises(ValueError):
            review.load_inputs(self.root, self.report, self.cal)
        self.report.write_bytes(self.report.read_bytes() + b"\n")
        fresh = self.inputs()
        self.assertNotEqual(fresh.identity, inputs.identity)
        with self.assertRaises(ValueError):
            review.load_state(fresh, self.work)

    def test_destination_is_new_and_protected(self):
        inputs = self.inputs()
        for target in (self.root, self.root / "out", self.report.parent / "out",
                       self.cal, self.path / "reference" / "digit_1.png",
                       self.path, proposal.REPO / "review-output"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                review.check_new_output(inputs, target)
        state = review.create_work(inputs, self.work)
        with self.assertRaises(ValueError):
            review.create_work(inputs, self.work)
        self.assertEqual(review.load_state(inputs, self.work), state)
        with self.assertRaises(ValueError):
            review.check_new_output(inputs, self.work / "nested", extra=(self.work,))
        # Old PR1 workspace not referenced as --addon remains protected.
        prior = self.path / "old-registration"
        prior.mkdir()
        (prior / "addon.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            review.check_new_output(inputs, prior / "nested")

    def test_linked_paths_forbidden_on_input_or_output(self):
        link = self.path / "linked"
        try:
            link.symlink_to(self.report.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink not permitted: {exc}")
        with self.assertRaises(ValueError):
            review.load_inputs(self.root, link / self.report.name, self.cal,
                               synthetic_master=self.master)
        inputs = self.inputs()
        with self.assertRaises(ValueError):
            review.create_work(inputs, link / "out")
        review.create_work(inputs, self.work)
        original = self.work / review.STATE_NAME
        target = self.path / "keep.json"
        original.replace(target)
        original.symlink_to(target)
        with self.assertRaises(ValueError):
            review.load_state(inputs, self.work)

    def test_concurrent_stale_revision_and_lock_released(self):
        inputs = self.inputs()
        old = review.create_work(inputs, self.work)
        with review.work_lock(inputs, self.work):
            with self.assertRaisesRegex(ValueError, "busy"):
                review.save_state(inputs, self.work, old, 0)
        saved = review.save_state(inputs, self.work, old, 0)
        with self.assertRaisesRegex(ValueError, "another process"):
            review.save_state(inputs, self.work, old, 0)
        self.assertEqual(review.load_state(inputs, self.work), saved)

    def test_replace_failure_preserves_state(self):
        inputs = self.inputs()
        state = review.create_work(inputs, self.work)
        before = (self.work / review.STATE_NAME).read_bytes()
        state["decisions"]["chart_A_nov"] = {"status": "rejected"}
        with patch.object(review.os, "replace", side_effect=OSError("simulated write failure")):
            with self.assertRaises(OSError):
                review.save_state(inputs, self.work, state, 0)
        self.assertEqual((self.work / review.STATE_NAME).read_bytes(), before)
        self.assertEqual({p.name for p in self.work.iterdir()},
                         {review.STATE_NAME, review.LOCK_NAME})
        self.assertEqual(review.save_state(inputs, self.work, state, 0)["revision"], 1)

    def test_export_failure_has_no_new_success_and_never_replaces(self):
        inputs = self.inputs()
        out = self.path / "export"
        files = {"DEMO": "", "ledger.json": {}, "demo-decisions.json": {}}
        with self.assertRaises(ValueError):
            review.save_new_output(inputs, out, {"decisions.json": {}}, success_marker="decisions.json")
        self.assertFalse(out.exists())
        with patch.object(review.os, "fsync", side_effect=OSError("simulated storage failure")):
            with self.assertRaises(OSError):
                review.save_new_output(inputs, out, files, success_marker="demo-decisions.json")
        self.assertFalse(out.exists())
        review.save_new_output(inputs, out, files, success_marker="demo-decisions.json")
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        self.assertNotIn("decisions.json", before)
        with self.assertRaises(ValueError):
            review.save_new_output(inputs, out, files, success_marker="demo-decisions.json")
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)

    def test_export_revalidates_changed_sources(self):
        inputs = self.inputs()
        out = self.path / "export"
        self.edit_report(lambda d: d["rows"][0].update(status="invalid"))
        with self.assertRaises(ValueError):
            review.save_new_output(inputs, out, {"DEMO": "", "demo-decisions.json": {}},
                                   success_marker="demo-decisions.json")
        self.assertFalse(out.exists())

    def test_in_memory_proposal_tamper_revalidation(self):
        inputs = self.inputs()
        inputs.rows[0]["hash16"] = "f" * 64
        with self.assertRaises(ValueError):
            inputs.revalidate()

    def test_exact_saved_fingerprint_prevents_same_revision_external_edit(self):
        inputs = self.inputs()
        state = review.create_work(inputs, self.work)
        original = review.state_fingerprint(state)
        unrelated = copy.deepcopy(state)
        unrelated["decisions"]["chart_A_nov"] = {"status": "rejected"}
        demo.write_json(self.work / review.STATE_NAME, unrelated)
        state["decisions"]["chart_B_nov"] = {"status": "pending"}
        with self.assertRaisesRegex(ValueError, "another process"):
            review.save_state(inputs, self.work, state, 0, expected_fingerprint=original)
        self.assertEqual(review.load_state(inputs, self.work), unrelated)

    def test_linked_capture_invalid_reviewable_but_export_refused(self):
        # Even an unrelated linked file would be unsafe for PR1 to scan
        # (the registration scanner reads the whole collection).
        link = self.root / "chart_A_nov" / "outside.txt"
        try:
            link.symlink_to(self.cal)
        except OSError as exc:
            self.skipTest(f"symlink not permitted: {exc}")
        inputs = self.inputs()
        review.create_work(inputs, self.work)
        target = self.path / "export"
        with self.assertRaisesRegex(ValueError, "linked/non-ordinary"):
            review.save_new_output(inputs, target,
                {"DEMO": "", "demo-decisions.json": {}}, success_marker="demo-decisions.json")
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
