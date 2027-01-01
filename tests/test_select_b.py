"""Isolated regression checks for the multi-song review path."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from tools import demo_select_propose as demo, select_candidates as sheet, select_propose as proposal
from tools.select_overview import overview, visible_sources
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs


class SheetTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = base = Path(tmp.name) / "日本語 fixtures"
        root = demo.generate(base)
        master = base / "master.json"
        data = json.loads(master.read_text(encoding="utf8"))
        with Image.open(root / "chart_A_adv" / "jacket.png") as img:
            data["jacket"]["adv"]["A"] = demo.old_hash(img)
        demo.write_json(master, data)
        for slot in ("nov", "adv"):
            demo.write_json(root / f"chart_C_{slot}" / "meta.json", {"stable": True})
        cal = base / "calibration.json"
        proposal.run(root, base / "report", cal, synthetic_master=master)
        inputs = load_inputs(root, base / "report/proposals.json", cal, synthetic_master=master)
        self.session = ReviewSession(inputs, base / "work")
        self.data = dict(schema=1, origin_master_sha256="1"*64, rows=[])
        for slot in ("nov", "adv"):
            row = self.session.rows[f"chart_C_{slot}"]
            fields = {k: row[k] for k in ("source", "slot", "digest", "meta_sha256", "levels")}
            self.data["rows"].append(dict(fields, song="C", individual=slot == "adv", all_no=5))

    def test_import_is_pending_and_separate(self):
        s = self.session
        p = sheet.preview(s, self.data)
        self.assertEqual([v for v, _ in p], ["新規", "個別確認"])
        self.assertFalse(s.decisions)
        s.apply_candidates(self.data, p)
        self.assertEqual({d["status"] for d in s.decisions.values()}, {"pending"})
        self.assertEqual({v for v, _ in sheet.preview(s, self.data)}, {"一致済み"})
        self.assertFalse(s.batch_preview(s.decisions)["eligible"])
        self.assertEqual(s.batch_preview(s.decisions, imported=True)["eligible"], ["chart_C_nov"])
        s.approve_batch(["chart_C_nov"], imported=True)
        s.set_alias("chart_C_adv", "Different physical title")
        s.save()
        restored = ReviewSession(s.inputs, s.work, resume=True)
        decisions = restored.export(self.base/"out")
        self.assertEqual(decisions["chart_C_nov"]["status"], "approved")
        self.assertEqual(decisions["chart_C_adv"]["status"], "pending")
        export = json.loads((self.base/"out/export.json").read_text(encoding="utf8"))
        self.assertEqual(export["observations"]["chart_C_adv"]["alias"], "Different physical title")
        self.assertNotIn("alias", decisions["chart_C_adv"])
        restored.set_alias("chart_C_nov", "New title")
        self.assertEqual(restored.decisions["chart_C_nov"]["status"], "pending")
        s.undo_batch()
        self.assertEqual(s.decisions["chart_C_nov"]["status"], "pending")

    def test_reject_mismatches_and_duplicates(self):
        s = self.session
        i = self.data["rows"][0]
        for k, v in (("digest", "a"*64), ("meta_sha256", "b"*64), ("song", "c"), ("slot", "adv"),
                     ("levels", [True, 8, 14, 17]), ("individual", 1), ("source", "../other")):
            p = sheet.preview(s, dict(self.data, rows=[dict(i, **{k: v})]))
            self.assertEqual(p[0][0], "無効", k)
        self.assertEqual(sheet.preview(s, dict(self.data, rows=[i, i]))[0][0], "競合")
        s.decide(i["source"], demo.chart_key("D", "nov"), "pending", manual=True, reason="other")
        self.assertEqual(sheet.preview(s, self.data)[0][0], "競合")

    def test_visible_selection_and_atomic_undo(self):
        s = self.session
        groups = list(overview(s))
        a = next(g for g in groups if g["name"] == "A")
        self.assertIn("推定2枠以上", a["tags"])
        checked = set(s.rows)
        self.assertEqual(set(visible_sources([a], checked)), set(a["sources"]))
        partial = set(a["sources"]) - {"chart_A_adv"}
        self.assertEqual(s.batch_preview(partial)["eligible"], ["chart_A_nov"])
        with self.assertRaises(ValueError):
            s.approve_batch(partial)
        self.assertFalse(s.decisions)
        s.approve_batch(a["sources"] + ["chart_B_nov"])
        s.decide("chart_C_adv", None, "reshoot")
        s.undo_batch()
        self.assertEqual(list(s.decisions), ["chart_C_adv"])
        s.approve_batch(a["sources"])
        s.decide("chart_A_nov", None, "pending")
        self.assertTrue(s.decisions["chart_A_exh"]["recheck"])

    def test_offscreen_table_selection_cancel_filter_and_undo(self):
        # Exercise the widgets without launching the application or entering
        # a desktop event loop. The full interactive check runs on Windows.
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QWidget, QTableView, QPushButton, QLineEdit
        from tools.select_overview import create_overview
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.refresh = lambda: None
        answers = iter((False, True))
        errors = []
        create_overview(parent, self.session, lambda *_: None,
                        lambda *a, **kw: next(answers), lambda _, exc: errors.append(exc))
        table = parent.findChild(QTableView)
        buttons = {b.text(): b for b in parent.findChildren(QPushButton)}
        search = parent.findChild(QLineEdit)
        search.setText("Synthetic A")
        self.assertEqual(table.model().rowCount(), 1)
        buttons["全選択"].click()
        buttons["一括承認…"].click()
        self.assertFalse(self.session.decisions)
        search.setText("Synthetic B")
        self.assertEqual(table.model().index(0, 0).data(), "0/1")
        buttons["全選択"].click()
        buttons["一括承認…"].click()
        self.assertEqual(list(self.session.decisions), ["chart_B_nov"])
        buttons["直前の一括を取消"].click()
        self.assertFalse(errors)
        self.assertFalse(self.session.decisions)
        parent.deleteLater()


class CatalogCases(unittest.TestCase):
    def test_keys_are_not_display_names(self):
        from tools.select_portal_text import portal_display
        master, charts, _ = proposal.load_master()
        keys = {(c["song"], c["slot"]): k for k, c in charts.items()}
        for first, second in (("Prayer", "Prayer2"), ("Life is Beautiful", "Life is beautiful"),
                              ("朱と碧のランページ", "朱と碧のランページ2"),
                              ("カジノファイヤーことみちゃん", "カジノファイヤーことみちゃん2"),
                              ("With It This Heaven?", "Khionos TiARA"),
                              ("B.B.K.K.B.K.K. (影虎。 & siqlo PsyRemix)", "B.B.K.K.B.K.K. (USAO Remix)")):
            self.assertNotEqual(keys[first, "nov"], keys[second, "nov"])
        self.assertEqual(portal_display(master["titles"]["cr&#234;pe suzette"][0]), "crêpe suzette")
        item = dict(source="chart_test", digest="a"*64, meta_sha256="b"*64, slot="nov",
                    song="Help me, ERINNNNNN!!（2004 ver.）", levels=[5, 10, 13, None], all_no=1507, individual=True)
        self.assertEqual(sheet.resolve(item, master["titles"], keys), keys[item["song"], "nov"])
        self.assertIsNone(sheet.resolve(dict(item, song="Help me, ERINNNNNN!!"), master["titles"], keys))
        self.assertIn(("Help me, ERINNNNNN!! - SH Style -", "APPEND"), keys)

    def test_shared_legacy_seed_and_close_alternative(self):
        import numpy as np
        from tools.select_propose_match import propose
        master, charts, _ = proposal.load_master()
        for song, value in (("Grand Chariot", "ffbfdf2f13380000"), ("sparky spark", "ffbfdf2f13380001")):
            r = dict(source="chart_test", digest="a"*64, levels=list(master["titles"][song][3:7]),
                     slot="nov", hash8=value, hash16="a"*64, features=(np.array([1, 0]),)*3)
            propose([r], master, charts)
            self.assertIsNone(r["proposal_key"])
