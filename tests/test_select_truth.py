"""Generated title panels, synthetic decisions only. No game or real registration."""
import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from src.select_addon import catalog
from tools import demo_select_propose as demo, select_truth as t, select_truth_ui as ui
from tools import select_independent as ev
from tests import test_independent_cli as fixture


class TextEvidence(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        demo.calibration(root)
        self.cal = ev.load_calibration(root/"calibration.json")
        master = {"titles":{s:[s,"artist","",*demo.LEVELS] for s in "ABCDE"}}
        charts = catalog(master["titles"])
        self.refs = t.References(master, charts)
        for i,(key,chart) in enumerate(charts.items()):
            chart["registered"] = True
            self.refs.add(str(i), dict(key=key, status="approved", digest="test"),
                          self.parts(chart["song"], chart["slot"]))
        self.refs.freeze()

    def parts(self, song="A", slot="nov"):
        title, right = demo.title_images(30+ord(song))
        return dict(title=title, title_right=right, levels=demo.levels_image(demo.LEVELS,slot),
                    difficulty=demo.difficulty_image(slot,demo.LEVELS[demo.SLOTS.index(slot)]))

    def test_independent_of_tabs_and_jacket(self):
        a = self.parts()
        b = self.parts(slot="adv")
        b["difficulty"] = a["difficulty"]
        b.update(observed_slot="APPEND", jacket=demo.jacket(234))
        e = self.refs.measure(a,self.cal)
        self.assertEqual(e,self.refs.measure(b,self.cal))
        self.assertEqual(ui.strip(a),ui.strip(b))
        self.assertEqual(t.decide(e)[0], demo.chart_key("A","nov"))
        self.assertEqual(3,len({x["song"] for x in e["top"]}))

    def test_not_exact_requires_calibration(self):
        a = self.parts()
        a["title"].putpixel((5,5),(200,200,200))
        e = self.refs.measure(a,self.cal)
        self.assertFalse(e["exact"])
        self.assertIsNone(t.decide(e)[0])
        self.assertEqual(demo.chart_key("A","nov"), t.decide(e,(.97,.01))[0])
        for score, gap, ok in ((.98,.02,True),(.979,.02,False),(.98,.019,False)):
            e["top"][0]["cosine"], e["gap"] = score, gap
            self.assertEqual(bool(t.decide(e,(.98,.02))[0]),ok)

    def test_right_mismatch_blank_and_physical_three(self):
        parts = self.parts()
        parts["levels"] = demo.levels_image((3,8,14,None),"nov")
        e = self.refs.measure(parts,self.cal)
        self.assertEqual(t.decide(e)[0],demo.chart_key("A","nov"))
        self.assertIsNone(e["old"])
        parts["levels"] = demo.levels_image((4,8,14,None),"nov")
        self.assertIn("level_conflict", self.refs.measure(parts,self.cal)["reasons"])
        parts["difficulty"] = Image.new("RGB",(84,72))
        self.assertIn("right_unverified",self.refs.measure(parts,self.cal)["reasons"])
        parts = self.parts()
        with patch.object(t, "levels_measure", return_value=(
                [3,8,14,None],[{}, {}, {}, {"status":"uncertain"}], ["level_uncertain"])):
            self.assertIsNone(t.decide(self.refs.measure(parts,self.cal))[0])

    def test_alias_homonym_and_no_runner(self):
        parts = self.parts()
        self.refs.aliases.add(demo.chart_key("A","nov"))
        self.assertIsNone(t.decide(self.refs.measure(parts,self.cal))[0])
        self.refs.aliases.clear()
        self.refs.names["a"] = 2
        self.assertIn("alias_or_ambiguous",self.refs.measure(parts,self.cal)["reasons"])
        self.refs.names["a"] = 1
        self.refs.matrix = self.refs.matrix[:4]
        self.assertIn("no_distinct_runner_or_tie",self.refs.measure(parts,self.cal)["reasons"])

    def test_order_never_labels_a_jump_or_crosses_runs(self):
        rows = {}
        for i,s in enumerate("ACD"):
            rows[f"T1/{i//2}/chart_{i}"] = dict(stamp=f"2027-01-01T00:00:0{i}+09:00",
                auto=s,test="T1",evidence=dict(top=[dict(song=s)]))
        t.check_order(rows,list("ABCD"))
        self.assertEqual([r["auto"] for r in rows.values()],[None,None,"D"])

    def test_calibration_refuses_wrong_winner(self):
        e = self.refs.measure(self.parts(),self.cal)
        rows, answers, charts = {},{},{}
        for i in range(200):
            s = str(i)
            charts[s] = dict(slot=demo.SLOTS[i%4])
            rows[s] = dict(stamp=s,seal=s,test="T1",evidence=dict(e,candidate=s))
            answers[s] = dict(method="manual",key=s,seal=s)
        self.assertIsNotNone(t.calibrate(rows,answers,charts))
        answers["0"]["key"] = "1"
        self.assertIsNone(t.calibrate(rows,answers,charts))
        answers["0"]["method"] = "auto"
        with self.assertRaises(ValueError):
            t.calibrate(rows,answers,charts)


class Draft(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Independent()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.prepare()
        self.base = self.f.base
        self.plan = ev.load(self.base/"plan/plan.json")
        self.sha = ev.digest(ev.packed(self.plan))
        self.answer = ev.load(self.base/"plan/truth.json")
        self.charts = ev.load(self.base/"plan/charts.json")

    def test_wrong_plan_source_key_method(self):
        for action in ("plan","seal","key","extra","missing","auto"):
            with self.subTest(action=action),self.assertRaises(ValueError):
                answer = deepcopy(self.answer)
                row = answer["rows"]["T2/chart_2"]
                if action=="plan":
                    answer["plan"]="0"*64
                if action=="seal":
                    row["seal"]="0"*64
                if action=="key":
                    row.update(method="manual",key="0"*64)
                if action=="extra":
                    answer["rows"]["T2/chart_extra"]=row
                if action=="missing":
                    answer["rows"].pop("T1/chart_1")
                if action=="auto":
                    row.update(method="auto",key=self.f.normal)
                t.validate(self.plan,self.sha,answer,self.charts)
        with self.assertRaises(ValueError):
            ev.parse(b'{"rows":{"s":{}, "s":{}}}')

    def test_review_resume_and_correction(self):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from PySide6.QtWidgets import QApplication,QListWidget,QPushButton,QWidget,QLineEdit
        app = QApplication.instance() or QApplication([])
        def exercise(window):
            sources, options = window.findChildren(QListWidget)
            buttons = {b.text():b for b in window.findChildren(QPushButton)}
            accept = next(b for t,b in buttons.items() if "目視確定" in t)
            self.assertFalse(accept.isEnabled())
            window.findChild(QLineEdit).setText("With It This Heaven? nov")
            self.assertEqual(options.count(),1)
            options.setCurrentRow(0)
            self.assertTrue(accept.isEnabled())
            accept.click()
            window.deleteLater()
        opts = dict(root=self.base/"new",history=self.base/"history",plan=self.base/"plan/plan.json",
                    plan_sha=self.sha,truth=self.base/"plan/truth.json")
        with patch.object(QWidget,"show",exercise),patch.object(QApplication,"exec",return_value=0):
            self.assertEqual(self.f.call("review","checked",**opts),0)
        path=self.base/"checked/truth.json"
        saved=ev.load(path)
        self.assertEqual(t.validate(self.plan,self.sha,saved,self.charts)["T1/chart_1"],self.f.normal)
        self.assertEqual(saved["rows"]["T2/chart_2"]["method"],"hold")
        opts.update(truth=path)
        with patch.object(QWidget,"show",lambda w:w.deleteLater()),patch.object(QApplication,"exec",return_value=0):
            self.assertEqual(self.f.call("review","again",**opts),0)
        self.assertEqual(saved,ev.load(self.base/"again/truth.json"))

    def test_practice_is_never_formal_and_unconfirmed_never_fits(self):
        pilot = self.base/"practice"
        self.f.make(pilot/"T1", 7)
        argv = ["prepare","--root",str(pilot),"--history",str(self.base/"history"),
                "--calibration",str(self.base/"cal"),"--decisions",str(self.base/"decisions"),
                "--addon",str(self.f.addon),"--out",str(self.base/"pilot"),"--practice"]
        self.assertEqual(ev.main(argv),0)
        folder = self.base/"pilot"
        args = dict(plan=folder/"plan.json",truth=folder/"truth.json",
                    plan_sha=ev.digest((folder/"plan.json").read_bytes()))
        with self.assertRaisesRegex(ValueError, "manual truth"):
            self.f.call("calibrate","fit",**args)
        with self.assertRaisesRegex(ValueError, "Practice"):
            self.f.call("run","formal",root=pilot,**args)
        self.assertFalse((self.base/"fit/rules.json").exists())
