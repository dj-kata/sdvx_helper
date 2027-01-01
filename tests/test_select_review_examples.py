"""R5: local additional samples are explicit evidence, not normal approvals."""
import bz2
import json
import os
from pathlib import Path
import pickle
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo, select_propose as proposal
from tools import select_register as register, select_review_ui as ui
from tools.select_review import EXAMPLE_HINT, ReviewSession
from tools.select_review_inputs import STATE_NAME, load_inputs


SRC = "chart_C_adv"
KEY = demo.chart_key("C", "adv")


class SampleCases(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "見本 test"
        self.root = demo.generate(self.base)
        self.cal = self.base / "calibration.json"
        self.master = self.base / "master.json"
        self.out = self.base / "isolated"
        self.report = self.base / "report" / "proposals.json"

    def session(self, *, isolated=False):
        if isolated:
            # No production DB and no conversion of a demo export. Bind both
            # readers to the same temporary catalogue *before* proposing.
            master = self.base / "fixture.sdvxh"
            master.write_bytes(bz2.compress(pickle.dumps(register.read(self.master))))
            for module in (proposal, register):
                mock = patch.object(module, "MASTER", master)
                mock.start()
                self.addCleanup(mock.stop)
        kwargs = {} if isolated else {"synthetic_master": self.master}
        proposal.run(self.root, self.report.parent, self.cal, **kwargs)
        return ReviewSession(load_inputs(self.root, self.report, self.cal, **kwargs),
                             self.base / "work")

    def test_unlinked_gui_model_and_cancel(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QInputDialog, QWidget
        app = QApplication.instance() or QApplication([])
        s = self.session()
        self.assertIsNone(s.effective_key(SRC))
        for status in ("pending", "rejected", "reshoot"):
            s.decide(SRC, None, status, manual=True)
        with self.assertRaisesRegex(ValueError, EXAMPLE_HINT):
            s.decide(SRC, None, "example", manual=True, reason="sample")
        self.assertEqual(s.decisions[SRC]["status"], "reshoot")

        def exercise(widget):
            widget.row = s.rows[SRC]
            with patch.object(QInputDialog, "getText", return_value=("cancel", False)) as prompt:
                widget.mark("example")
                prompt.assert_not_called()
                self.assertIn(EXAMPLE_HINT, widget.status.text())
                s.decide(SRC, KEY, "pending", manual=True, reason="corrected")
                prior = dict(s.decisions)
                widget.mark("example")
                prompt.assert_called_once()
                self.assertEqual(s.decisions, prior)
            widget.deleteLater()

        with patch.object(QWidget, "show", exercise), patch.object(app, "exec", return_value=0):
            ui.run_ui(s)

    def test_legacy_sample_is_repairable_and_not_dropped(self):
        s = self.session()
        s.approve_batch(["chart_A_nov"])
        s.save()
        state = s.work / STATE_NAME
        old = register.read(state)
        old["decisions"][SRC] = s._entry(None, "example", False, True, "old reason", False)
        register.write(state, old)
        before = state.read_bytes()
        s = ReviewSession(s.inputs, s.work, resume=True)
        self.assertIn(SRC, s.example_warning())
        with self.assertRaisesRegex(ValueError, SRC + ".*曲・枠を訂正"):
            s.export(self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(state.read_bytes(), before)
        s.decide(SRC, KEY, "pending", manual=True)
        s.decide(SRC, KEY, "example", manual=True, reason="additional")
        s.save()
        restored = ReviewSession(s.inputs, s.work, resume=True)
        self.assertFalse(restored.example_warning())
        self.assertEqual(restored.decisions["chart_A_nov"], old["decisions"]["chart_A_nov"])
        self.assertEqual(restored.export(self.out)[SRC]["key"], KEY)
        self.assertFalse((self.out / "decisions.json").exists())
        with self.assertRaises(ValueError):
            register.run(self.root, self.out)

    def test_hard_limits_and_evidence_separation(self):
        s = self.session()
        row = s.rows[SRC]
        for source, key, manual, reason in (
            (SRC, KEY, False, "sample"), (SRC, KEY, True, " "),
            (SRC, "unknown", True, "sample"), (SRC, demo.chart_key("C", "nov"), True, "sample"),
            ("chart_transition", demo.chart_key("A", "nov"), True, "sample"),
        ):
            with self.assertRaises(ValueError):
                s.decide(source, key, "example", manual=manual, reason=reason)
        for change in (dict(digest=None), dict(hash16=None), dict(capture_only=True),
                       dict(levels=[3, 8, 14, None]), dict(levels=[4, 8, 14, 17]),
                       dict(right_check={"status": "conflict"})):
            with patch.dict(row, change), self.assertRaises(ValueError):
                s.decide(SRC, KEY, "example", manual=True, reason="sample")
        self.assertFalse(s.decisions)
        with patch.dict(row, levels=[3, 8, 14, None],
                        level_details=[{}, {}, {}, {"status": "blank"}],
                        reasons=["known_exception", "batch_near_other_song"],
                        exception_matches=[{"name": "shared"}]):
            self.assertTrue(s._hard(SRC, KEY))
            # Inject the synthetic fixture at the analysis boundary, not as
            # an undetected edit to an already verified proposal.
            with self.assertRaisesRegex(ValueError, "解析結果"):
                s.decide(SRC, KEY, "example", manual=True, reason="verified shared")
            with patch.object(s.inputs, "_memory", s.inputs._memory_hash()):
                s.decide(SRC, KEY, "example", manual=True, reason="verified shared")
            self.assertTrue(s._manifest(s._export_decisions())["observations"][SRC]["blank_fourth"])
        s.decide("chart_A_nov", demo.chart_key("A", "nov"), "example", manual=True, reason="sample")
        self.assertNotIn("chart_A_nov", s.evidence("chart_A_adv"))
        self.assertFalse(s.batch_preview(["chart_A_nov", "chart_A_adv"])["eligible"])
        s.set_alias(SRC, "changed")
        self.assertEqual(s.decisions[SRC]["status"], "pending")

    def test_registration_shared_no_image_and_sample(self):
        s = self.session(isolated=True)
        self.assertIsNone(s.effective_key(SRC))
        for src, song, slot, kind in ((SRC, "C", "adv", "shared"),
                                      ("chart_C_nov", "C", "nov", "no_image"),
                                      ("chart_B_nov", "B", "nov", "additional")):
            key = demo.chart_key(song, slot)
            s.decide(src, key, "pending", manual=True, reason="corrected")
            s.set_alias(src, "別名 " + slot)
            s.decide(src, key, "example", manual=True, reason=kind + " checked")
        s.save()
        s = ReviewSession(s.inputs, s.work, resume=True)
        exported = s.export(self.out)
        self.assertEqual(exported, register.read(self.out / "decisions.json"))
        self.assertEqual(len(exported), 3)
        for src, d in exported.items():
            self.assertNotIn("stable_normal", d)
            self.assertEqual(d["digest"], s.rows[src]["digest"])
            self.assertEqual(d["alias"], s.state["aliases"][src])
            self.assertEqual(d["reason"], s.decisions[src]["reason"])
        self.assertEqual(exported, s.read_export(self.out / "export.json"))
        group = dict(condition="all", incomplete=False, kind="shared", songs=["A", "B"],
                     approved_sources={SRC: exported[SRC]["digest"]})
        path = self.out / "exceptions.json"
        register.write(path, {"pair": group})
        with self.assertRaisesRegex(ValueError, "individually reviewed"):
            register.run(self.root, self.out)
        group["songs"] = ["C", "D"]
        register.write(path, {"pair": group, "blank": dict(
            group, kind="no_image", songs=[],
            approved_sources={"chart_C_nov": exported["chart_C_nov"]["digest"]})})
        register.run(self.root, self.out)
        data = register.read(self.out / "addon.json")
        self.assertFalse(data["normal"])
        self.assertEqual(set(data["exceptions"]), {"pair", "blank"})
        self.assertNotIn("別名", json.dumps(data, ensure_ascii=False))
        ledger = s.ledger(exported=exported, registration=self.out)
        self.assertEqual(ledger["registration_state"], "verified_registration", ledger.get("registration_error"))
        self.assertEqual(ledger["counts"]["total"]["verified_exception"], 1)
        self.assertEqual(ledger["charts"][KEY]["coverage"], "verified_exception")
        for song in ("B", "C"):
            self.assertEqual(ledger["charts"][demo.chart_key(song, "nov")]["coverage"], "unhandled")
        with patch.object(register, "MASTER", self.base / "wrong-master"):
            register.MASTER.write_bytes(bz2.compress(pickle.dumps({"titles": {}})))
            with self.assertRaises(ValueError):
                register.run(self.root, self.out)
        shutil.copyfile(self.root / "chart_B_nov/jacket.png", self.root / SRC / "jacket.png")
        with self.assertRaises(ValueError):
            register.run(self.root, self.out)

    def test_registration_rejects_normal_exception_collision(self):
        shutil.copytree(self.root / SRC, self.root / "chart_duplicate")
        s = self.session(isolated=True)
        s.decide(SRC, KEY, "example", manual=True, reason="shared")
        s.decide("chart_duplicate", KEY, "approved", manual=True, stable_normal=True, reason="regular")
        s.save()
        exported = s.export(self.out)
        register.write(self.out / "exceptions.json", {"pair": dict(
            condition="all", incomplete=False, kind="shared", songs=["C", "D"],
            approved_sources={SRC: exported[SRC]["digest"]})})
        with self.assertRaisesRegex(ValueError, "競合"):
            register.run(self.root, self.out)
        self.assertFalse((self.out / "addon.json").exists())
