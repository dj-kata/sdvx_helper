"""PR D R2: song membership is not a decision for all chart slots."""
import unittest
from collections import Counter

from src.select_hybrid import evaluate
from tools import select_independent as ev
from tests import test_independent_cli as fixture
from tests import test_select_hybrid as hybrid


class Scope(unittest.TestCase):
    def setUp(self):
        case = fixture.Independent()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        self.data = ev.load(case.addon)
        self.data["normal"][case.exception] = "1"*64
        case.addon.write_bytes(ev.packed(self.data))
        _, self.index = ev.model(case.addon)
        self.charts = ev.targets(self.index)
        self.other = next(k for k,v in self.charts.items()
                          if v["song"] == "Starlight Express" and v["slot"] != "nov")

    def test_scope_distinguishes_registered_and_unconfirmed(self):
        self.assertTrue(self.charts[self.case.exception]["registered"])
        self.assertEqual(self.charts[self.case.exception]["test"], "")
        self.assertIsNone(self.charts[self.case.exception]["group"])
        self.assertEqual(self.charts[self.other]["exception_scope"], "candidate")
        self.assertEqual(self.charts[self.other]["test"], "T3")
        for forbidden in (self.case.exception, self.case.normal):
            with self.assertRaises(ValueError):
                ev.validate_exception_scope(self.charts, {forbidden:"exception"})
        scope = ev.validate_exception_scope(self.charts, {self.other:"not_physical"})
        self.assertFalse(ev.valid_truth_category("T3", self.other, self.charts, scope))

    def test_distance_and_exception_report_separate(self):
        value = int("1"*64, 16)
        self.assertEqual(evaluate(self.index, value, "nov", 90000)["selected_key"],
                         self.case.exception)
        row = dict(truth=self.other, test="T3", outcome="expected_hold", ms=1,
                   change="", reason="no_close_match", selected_key=None, exception=None)
        scope = {self.other:"exception"}
        a = ev.summarize([row], self.charts, Counter(), exception_scope=scope)
        self.assertEqual(a["exception_detections"], {"other":1})
        self.assertIn("exception_sample_not_detected", a["blockers"])
        row.update(reason="title_required", exception="none")
        b = ev.summarize([row], self.charts, Counter(), exception_scope=scope)
        self.assertEqual(b["exception_detections"], {"sample_detected":1})
        self.assertNotIn("exception_sample_not_detected", b["blockers"])
        c = ev.summarize([row], self.charts, Counter(), exception_scope={self.other:"unregistered"})
        self.assertEqual(c["exception_detections"], {"unregistered":1})
        self.assertIn("unconfirmed_exception_scope", c["blockers"])

    def test_radius_conditions_and_live_offline_decision(self):
        c = hybrid.HybridTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        for n in (0,1,15,16,17):
            c.set_refs({c.a: 40, c.b:80, c.other:100} if n==0 else {c.a:0,c.b:80,c.other:100})
            c.group("no_image", ["A"], condition="jp", distance=n, incomplete=True)
            c.reload()
            result=evaluate(c.index,c.c.value,"nov",90000)
            c.check("A" if n>16 else None, result["reason"], n<=16)
            self.assertEqual(result["reason"], "adopt" if n>16 else "title_required")
        c.group("no_image", ["A"], condition="us", distance=17)
        c.reload()
        c.check("A", "adopt")
        self.assertEqual(evaluate(c.index, c.c.value, "nov", 9999)["reason"], "uncertain_slot")
        c.index.slots["adv"] = {}
        self.assertEqual(evaluate(c.index,c.c.value,"adv",90000)["reason"], "no_candidate")

    def test_registered_exact_chart_conflict_even_with_different_capture_hash(self):
        from tests import test_select_register as fixture
        from tools import select_register as reg
        c = fixture.RegisterTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        normal = reg.read(c.output)["normal"]
        key = next(iter(normal))
        work = c.base/"fresh_exception"
        work.mkdir()
        (work/"DEMO").touch()
        reg.run(c.base/"b", work)
        row = reg.read(work/"review.json")["captures"][0]
        self.assertNotEqual(row["hash"], normal[key])
        reg.write(work/"decisions.json", {
            row["source"]: dict(key=key,digest=row["digest"],status="example")})
        reg.write(work/"exceptions.json", {"none":dict(
            kind="no_image",condition="all",songs=["A"],incomplete=True,
            approved_sources={row["source"]:row["digest"]})})
        with self.assertRaises(ValueError):
            reg.run(c.base/"b", work, [c.output])
        self.assertIn(key, reg.read(work/"review.json")["conflicts"])
