"""Independent evaluation CLI uses the real master, only synthetic photos and addon."""
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from PIL import Image

from tools import select_independent as ev


class Independent(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.base = Path(workspace.name)
        _, self.charts, header = ev.io.load_master()
        self.normal = self.key("With It This Heaven?")
        self.exception = self.key("Starlight Express")
        self.addon = self.base/"addon.json"
        ev.write(self.addon, dict(header, normal={self.normal:"a"*64}, exceptions={
            "none":dict(kind="no_image", samples=["b"*64], condition="all",
                        songs=["Starlight Express"], incomplete=True)}))

    def key(self, name):
        return next(k for k, c in self.charts.items() if c["song"] == name and c["slot"] == "nov")

    def make(self, path, i):
        folder = path/("chart_"+str(i))
        folder.mkdir(parents=True)
        for name, (x,y,r,b) in ev.BOXES.items():
            image = Image.new("RGB", (r-x, b-y))
            image.paste("white", (12, 2, 56, image.height-2))
            image.save(folder/(name+".png"))
        ev.write(folder/"meta.json", dict(source=dict(method="spout"), boxes_ltrb=ev.BOXES,
                                          stable=True, captured_at=f"2027-01-01T00:00:0{i}+09:00"))
        return ev.capture_digest((p.name,p.read_bytes()) for p in sorted(folder.glob("*.png")))

    def call(self, op, out, **args):
        argv = [op, "--addon", str(self.addon), "--out", str(self.base/out)]
        for k,v in args.items():
            argv.extend(["--"+k.replace("_","-"), str(v)])
        return ev.main(argv)

    def prepare(self):
        data = self.make(self.base/"history", 0)
        ev.write(self.base/"decisions", {"chart_0":dict(status="approved", stable_normal=True, key=self.normal, digest=data)})
        ev.write(self.base/"cal", dict(digits={}))
        for i in range(1,4):
            self.make(self.base/"new"/("T"+str(i)), i)
        self.assertEqual(self.call("prepare", "plan", root=self.base/"new",
                                   history=self.base/"history", decisions=self.base/"decisions",
                                   calibration=self.base/"cal"), 0)

    def test_new_captures_even_when_png_equal_and_no_incomplete_candidate(self):
        self.prepare()
        plan = self.base/"plan/plan.json"
        truth = self.base/"plan/truth.json"
        answer = ev.load(truth)
        self.assertEqual([r["key"] for r in answer["rows"].values()], [None]*3)
        for source, key in (("T2/chart_2", self.normal), ("T3/chart_3", self.exception)):
            answer["rows"][source].update(method="manual", reason="visual", key=key)
        answer["scope"][self.exception] = "exception"
        truth.write_bytes(ev.packed(answer))
        opts = dict(root=self.base/"new", plan=plan, truth=truth, plan_sha=ev.digest(plan.read_bytes()))
        self.assertEqual(self.call("run", "result", **opts), 1)
        report = self.base/"result"
        self.assertIn("unconfirmed", ev.load(report/"evaluation.json")["blockers"])
        with self.assertRaises(ValueError):
            self.call("candidate", "candidate", report=report, checks=report/"checks.json")
        self.assertFalse((self.base/"candidate/approval.candidate.json").exists())
        altered = ev.load(report/"evaluation.json")
        altered["blockers"] = []
        (report/"evaluation.json").write_bytes(ev.packed(altered))
        with self.assertRaisesRegex(ValueError, "Invalid capture"):
            self.call("candidate", "tampered", report=report, checks=report/"checks.json")
        self.assertFalse((self.base/"tampered/approval.candidate.json").exists())
        with self.assertRaises(ValueError):
            self.call("run", "result", **opts)
        (self.base/"new/T1/chart_1/title.png").write_bytes(b"bad")
        with self.assertRaises(Exception):
            self.call("run", "changed", **opts)

    def test_provenance_reuse_rejected(self):
        self.prepare()
        self.make(self.base/"new/T2", 1)
        with self.assertRaisesRegex(ValueError, "Repeated capture"):
            list(ev.capture_rows(self.base/"new"))

    def test_unregistered_or_exception_not_in_t1_denominator(self):
        index = ev.model(self.addon)[1]
        row = dict(truth=self.exception, test="T1", outcome="expected_hold", ms=1,
                   change="", reason="no_close_match", selected_key=None)
        summary = ev.summarize([row], ev.targets(index), Counter())
        self.assertEqual(summary["counts"]["nov"]["tested"], 0)
        self.assertTrue(summary["blockers"])

    def test_targets_and_leave_out(self):
        self.assertEqual(self.call("targets", "targets"), 0)
        self.assertEqual(ev.load(self.base/"targets/charts.json")[self.exception]["test"], "T3")
        self.assertEqual(self.call("leave-out", "t4"), 0)
        self.assertIn("no_candidate", (self.base/"t4/leave_out.csv").read_text(encoding="utf-8"))
