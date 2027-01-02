"""Changes made after preview must not become verified decisions."""
from hashlib import sha256
import unittest
from unittest.mock import patch

from tests import test_select_b as fixtures
from tools import select_candidates, select_review, select_review_inputs as io


class SessionGuard(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.SheetTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.session, self.data = fixture.session, fixture.data

    def test_sheet_replaced_between_preview_and_apply_then_after_import(self):
        s = self.session
        table = self.session.work.parent / "sheet.json"
        fixtures.demo.write_json(table, self.data)
        raw = table.read_bytes()
        expected = sha256(raw).hexdigest()
        preview = select_candidates.preview(s, self.data)
        table.write_bytes(raw+b" ")
        with self.assertRaisesRegex(ValueError, "候補表"):
            s.apply_candidates(self.data, preview, path=table, expected_digest=expected)
        self.assertFalse(s.decisions)
        table.write_bytes(raw)
        s.apply_candidates(self.data, preview, path=table, expected_digest=expected)
        table.write_bytes(raw+b" ")
        with self.assertRaises(ValueError):
            s.approve_batch(["chart_C_nov"], imported=True)
        s.save()
        self.assertTrue(s.state["unverified"])
        table.write_bytes(raw)
        with self.assertRaises(ValueError):
            s.export(table.parent / "must-not-publish")
        s.revalidate()
        s.save()
        self.assertFalse(s.unverified)
        self.assertEqual(s.export(table.parent / "verified")["chart_C_nov"]["status"], "pending")

    def test_noop_failure_and_edit_during_save(self):
        s = self.session
        s.save()
        self.assertEqual(s.state["revision"], 0)
        s.set_alias("chart_A_nov", "first")
        with patch.object(io.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            s.save()
        self.assertTrue(s.dirty())
        def during(*args, **kwargs):
            saved = io.save_state(*args, **kwargs)
            s.set_alias("chart_A_nov", "second")
            return saved
        with patch.object(select_review, "save_state", during):
            s.save()
        self.assertTrue(s.dirty())
        self.assertEqual(s.state["aliases"]["chart_A_nov"], "second")
        self.assertEqual(io.load_state(s.inputs, s.work)["aliases"]["chart_A_nov"], "first")
        s.save()
        self.assertFalse(s.dirty())

    def test_reopen_does_not_adopt_extra_input(self):
        s = self.session
        i = s.inputs
        (i.root / "extra.txt").write_bytes(b"added")
        fresh = io.load_inputs(i.root, i.report, i.calibration, synthetic_master=i.synthetic_master)
        with self.assertRaises(ValueError):
            select_review.ReviewSession(fresh, s.work, resume=True)
