"""No owner approval or capture is used: runtime contract and scoring fixtures."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import select_hybrid as h, musiclist_v4 as v
from src.select_shadow import Shadow
from tools import select_independent as ev


class Limited(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bundle = v.verify((ev.io.REPO/"resources/musiclistv4.sdvxh").read_bytes())
        cls.index = Shadow(v.digest(bundle.v3), bundle.master["titles"], bundle.addon, "jp")
        cls.charts = ev.targets(cls.index)
        cls.shared = h.limited_keys(cls.index)
        cls.scope = {k:("not_owned" if k in cls.shared else "exception")
                     for k,c in cls.charts.items() if c["test"]=="T3"}

    def test_exact_scope(self):
        self.assertEqual(Counter(self.scope.values()), {"not_owned":24, "exception":34})
        ev.validate_exception_scope(self.charts, self.scope)
        a, b = self.shared[0], next(k for k,v in self.scope.items() if v=="exception")
        for k, val in [(a,None),(a,"exception"),(b,"not_owned"),(b,"not_physical"),(b,"unregistered")]:
            bad = self.scope.copy()
            bad[k] = val
            if not val:
                del bad[k]
            with self.assertRaises(ValueError):
                ev.validate_exception_scope(self.charts, bad)
        self.assertFalse(ev.valid_truth_category("T3", a, self.charts, self.scope))
        self.assertFalse(ev.valid_truth_category("T1", a, self.charts, self.scope))
        with self.assertRaises(ValueError):
            ev.coverage(self.index, self.scope, None)
        with self.assertRaises(ValueError):
            ev.coverage(self.index, {}, Path("foreign"))
        with patch("tools.select_supplement.verify", return_value={"rows":[]}) as verify:
            record, _ = ev.coverage(self.index, self.scope, Path("example"))
            verify.assert_called_once()
            self.assertEqual(record["not_owned_keys"], self.shared)
        self.assertEqual(ev.coverage(self.index, {}, None)[0]["physical"], 58)

    def test_t1_t2_t3_and_t4_independent(self):
        def row(k, test):
            group = self.charts[k]["group"]
            return dict(test=test, truth=k, selected_key=None if group else k, ms=1, change="",
                        reason="title_required" if group else "ok", exception=group,
                        outcome="expected_hold" if group else "correct", excluded_key=None)
        def score():
            return ev.summarize(rows, self.charts, Counter(), exception_scope=scope)["blockers"]
        scope = self.scope.copy()
        rows = [row(k,"T1") for values in self.index.slots.values() for k in list(values)[:50]]
        rows.extend(row(k,"T2") for k,c in self.charts.items() if c["test"]=="T2" and c["registered"])
        self.assertEqual(len(rows), 240)
        rows.extend(row(k,"T3") for k,r in scope.items() if r=="exception")
        self.assertEqual(score(), [])
        rows[-1]["reason"]="no_close_match"
        self.assertIn("exception_sample_not_detected",score())
        rows.pop()
        self.assertIn("incomplete_T3",score())
        rows = rows[:240]+[row(k,"T3") for k in scope]
        self.assertIn("captured_excluded_chart",score())
        scope = dict.fromkeys(scope, "exception")
        self.assertEqual(score(), [])
        rows[0]["excluded_key"]="wrong"
        self.assertTrue(score())
        rows[0]=rows[1]
        self.assertTrue(score())

    def test_embedded_scope_and_report_binding(self):
        counts = {slot:dict(tested=50, distinct=50, correct=50, held=0, wrong=0,
                            unknown_wrong=0, exception_wrong=0) for slot in h.SLOTS}
        for limited in (False,True):
            candidate = h.candidate(self.index,"1"*64,counts,limited=limited)
            self.assertFalse(h.Hybrid(self.index,None,approval=candidate).limits)
            config = dict(candidate,state="approved")
            self.assertEqual(h.validate_approval(self.index,config).keys(),h.SLOTS.keys())
            for field in ("coverage","binding","report_sha256","addon_sha256"):
                bad=deepcopy(config)
                if field=="coverage":
                    bad[field]["unseen"]+=1
                else:
                    bad[field]="0"*64
                with self.assertRaises(ValueError):
                    h.validate_approval(self.index,bad)
            stripped = dict(config,approval_version=1)
            del stripped["coverage"], stripped["binding"]
            with self.assertRaises(ValueError):
                h.validate_approval(self.index,stripped)
            changed=deepcopy(config)
            changed["coverage"]["not_owned_keys"]=["0"*64]*24
            changed["binding"]=h._binding(changed)
            with self.assertRaises(ValueError):
                h.validate_approval(self.index,changed)

    def test_swapped_reference_and_stale_approval(self):
        with patch.object(ev,"model",return_value=(None,self.index)):
            with self.assertRaises(ValueError):
                ev.split_reference(SimpleNamespace(reference_addon="new"),self.index)
        other=deepcopy(self.index)
        other.header["addon_sha256"]=h.OLD_ADDON
        with self.assertRaises(ValueError):
            h.limited_keys(other)
        with self.assertRaises(ValueError):
            h.candidate(other,"0"*64,{},limited=True)
        with self.assertRaises(ValueError):
            ev.verify_originals(SimpleNamespace(),{},self.index)
