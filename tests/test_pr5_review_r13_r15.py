"""R13–R15: additional generated-fixture regressions, no GUI startup."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
from tools import demo_select_propose as demo, select_propose as pr4, select_register as pr1
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs
from tools.select_review_ui import detail_decision_label, slot_comparison, visible_checked


class ReviewFixture(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.cal = self.base / "calibration.json"
        self.report = self.base / "report" / "proposals.json"
        self.work = self.base / "review"

    def create_demo(self, unverified=False, second_direct=False):
        root = demo.generate(self.base)
        master = self.base / "master.json"
        if unverified:
            config = json.loads(self.cal.read_text(encoding="utf-8"))
            config["right"] = [r for r in config["right"] if r["slot"] != "nov"]
            demo.write_json(self.cal, config)
        if second_direct:
            data = json.loads(master.read_text(encoding="utf-8"))
            with Image.open(root / "chart_A_adv" / "jacket.png") as img:
                data["jacket"]["adv"]["A"] = demo.old_hash(img)
            demo.write_json(master, data)
        pr4.run(root, self.report.parent, self.cal, synthetic_master=master)
        inputs = load_inputs(root, self.report, self.cal, synthetic_master=master)
        return ReviewSession(inputs, self.work)

    @staticmethod
    def approve_one(s, source, key=None):
        s.decide(source, key or s.effective_key(source), "approved",
                 stable_normal=True, manual=True, reason="Artificial fixture")

    def remove_root_decision(self, source):
        path = self.work / "review_state.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["decisions"][source]
        demo.write_json(path, data)

    def test_one_unchanged_root_needs_complete_group_and_verified_right(self):
        s = self.create_demo()
        root, dep = "chart_A_nov", "chart_A_adv"
        with self.assertRaises(ValueError):
            s.approve_batch([dep])
        self.approve_one(s, root)
        # R7: positive individual confirmation of the original direct key
        # does not make the inference direct, or waive dependency checks.
        s.approve_batch([dep])
        self.assertEqual(s.rows[dep]["status"], "inferred")
        s.undo_batch()
        s.set_alias("chart_A_exh", "needs individual review")
        with self.assertRaises(ValueError):
            s.approve_batch([dep])

    def test_single_root_unverified_right_still_insufficient(self):
        s = self.create_demo(unverified=True)
        self.approve_one(s, "chart_A_nov")
        with self.assertRaises(ValueError):
            s.approve_batch(["chart_A_adv"])

    def test_r13_independently_confirmed_inference_not_batch(self):
        s = self.create_demo(unverified=True)
        root, dep = "chart_A_nov", "chart_A_adv"
        self.approve_one(s, root)
        self.approve_one(s, dep)
        s.save()
        self.remove_root_decision(root)
        restored = ReviewSession(s.inputs, self.work, resume=True)
        self.assertEqual(restored.export(self.base / "out")[dep]["status"], "approved")
        self.assertTrue(restored.decisions[dep]["manual"])

    def test_r13_multiple_roots_and_required_confirmation_at_save(self):
        s = self.create_demo(unverified=True, second_direct=True)
        root, other, dep = "chart_A_nov", "chart_A_adv", "chart_A_exh"
        self.assertEqual(s.rows[other]["status"], "direct")
        self.assertEqual(s.rows[dep]["status"], "inferred")
        self.assertIn(dep, s.batch_preview([dep])["excluded"])
        self.approve_one(s, root)
        s.approve_batch([other, dep])
        s.save()
        confirmed = s.decisions.pop(root)
        with self.assertRaisesRegex(ValueError, "直接根拠"):
            s.save()
        with self.assertRaisesRegex(ValueError, "直接根拠"):
            s._export_decisions()
        s.decisions[root] = confirmed
        s.decide(root, s.effective_key(root), "rejected", manual=True, reason="rejected")
        self.assertEqual(s.decisions[dep]["status"], "pending")
        self.assertTrue(s.decisions[dep]["recheck"])
        s.save()

    def test_r15_filtered_slots_and_visible_selection(self):
        s = self.create_demo(unverified=True)
        full = s.groups()["A"]
        visible = s.groups(priority=True)["A"]
        result = slot_comparison(s, full, visible)
        self.assertEqual(result["nov"]["state"], "visible")
        for slot in ("adv", "exh", "APPEND"):
            self.assertEqual(result[slot]["state"], "filtered")
            self.assertEqual(result[slot]["total"], 1)
            self.assertEqual(result[slot]["visible"], [])
        self.assertEqual(visible_checked(visible, {"chart_A_nov","chart_A_adv"}), ["chart_A_nov"])
        # After searching for one source, all other actual observations remain.
        result = slot_comparison(s, full, s.groups(query="chart_A_adv")["A"])
        self.assertEqual(result["nov"]["state"], "filtered")
        self.assertEqual(result["adv"]["state"], "visible")

    def test_r15_reassignment_and_unprocessed_filter(self):
        s = self.create_demo()
        self.approve_one(s, "chart_A_nov")
        full = s.groups()["A"]
        result = slot_comparison(s, full, s.groups(filter_name="unprocessed")["A"])
        self.assertEqual(result["nov"]["state"], "filtered")
        # Reassign the original A NOV capture to D; the old group loses it,
        # and the destination has a capture for the assigned slot.
        s.decide("chart_A_nov", demo.chart_key("D","nov"), "pending", manual=True,
                 reason="fixture reassignment")
        all_groups = s.groups()
        self.assertEqual(slot_comparison(s, all_groups["A"], all_groups["A"])["nov"]["state"], "not_captured")
        self.assertEqual(slot_comparison(s, all_groups["D"], all_groups["D"])["nov"]["state"], "visible")

    def test_r15_no_append_and_unassigned_group(self):
        from types import SimpleNamespace
        charts = {"nov_key": {"song":"A", "slot":"nov"}, "adv_key":{"song":"A","slot":"adv"},
                  "exh_key":{"song":"A","slot":"exh"}}
        assigned = {"a":"nov_key", "u":None, "c":"adv_key"}
        s = SimpleNamespace(inputs=SimpleNamespace(charts=charts), effective_key=assigned.get)
        a = {"source":"a", "slot":"nov"}
        c = {"source":"c", "slot":"nov"}  # observed vs effective assignment differ
        result = slot_comparison(s,[a,c],[a])
        self.assertEqual(result["nov"]["state"],"visible")
        self.assertEqual(result["adv"]["state"],"filtered")
        self.assertEqual(result["exh"]["state"],"not_captured")
        self.assertEqual(result["APPEND"]["state"],"not_available")
        u = {"source":"u","slot":"adv"}
        unknown = slot_comparison(s,[u],[u])
        self.assertTrue(all(row["state"] == "unknown" for row in unknown.values()))
        self.assertEqual(unknown["adv"]["visible"],[u])
        self.assertEqual(unknown["APPEND"]["visible"],[])
        self.assertEqual(detail_decision_label({"status":"approved"}, []),"警告なし（承認済み）")
        self.assertEqual(detail_decision_label({"status":"pending","recheck":True}, ["根拠"]), "警告: 根拠（要再確認）")


class TransitionLedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "captures"
        self.root.mkdir()
        self.dest = self.base / "registration"
        self.cal = self.base / "calibration.json"
        demo.calibration(self.base)
        master, charts, _ = pr4.load_master()
        self.key = next(k for k, c in charts.items() if c["slot"] == "nov" and
                        tuple(master["titles"][c["song"]][3:7]) == demo.LEVELS)
        demo.capture(self.root,"chart_valid",demo.jacket(9182),"nov",title_seed=100)

    def integration(self, flags):
        demo.capture(self.root,"chart_transition",demo.jacket(900),"nov",
                     title_seed=999,meta=flags)
        pr4.run(self.root,self.base/"report",self.cal)
        inputs=load_inputs(self.root,self.base/"report/proposals.json",self.cal)
        s=ReviewSession(inputs,self.base/"review")
        s.decide("chart_valid",self.key,"approved",stable_normal=True,manual=True,reason="Artificial")
        s.decide("chart_transition",None,"rejected",manual=True,reason="Transition")
        s.save()
        exported=s.export(self.dest)
        pr1.run(self.root,self.dest)
        ledger=s.ledger(exported=exported,registration=self.dest)
        self.assertEqual(ledger["registration_state"],"verified_registration",ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["normal_approved"],1)
        missing=pr1.read(self.dest/"missing.json")
        self.assertEqual(set(ledger["registration_missing_keys"]),set(missing))
        selected=next(iter(missing))
        self.assertEqual(s.write_assignment(self.base/"assignment",export_path=self.dest/"export.json",
                                             registration=self.dest,selected=[selected]),[selected])
        self.assertEqual(pr1.read(self.base/"assignment/assignment.json"),{selected:missing[selected]})
        return s, exported

    def test_r14_switching_and_assignment(self):
        self.integration({"switching":True})

    def test_r14_in_transition_and_assignment(self):
        self.integration({"in_transition":True})

    def test_r14_unstable_and_assignment(self):
        self.integration({"stable":False})

    def test_r14_tampered_result_rejected(self):
        s, exported=self.integration({"transition":True})
        path=self.dest/"review.json"
        original=path.read_bytes()
        cases=("wrong_error","restored_hash","missing_excluded","wrong_digest",
               "missing_valid_hash","wrong_valid_hash","approved_transition")
        for case in cases:
            with self.subTest(case=case):
                data=json.loads(original)
                invalid=next(r for r in data["captures"] if r["source"]=="chart_transition")
                valid=next(r for r in data["captures"] if r["source"]=="chart_valid")
                if case=="wrong_error":
                    invalid["error"]="not transition"
                elif case=="restored_hash":
                    invalid["hash"]=s.rows["chart_transition"]["hash16"]
                elif case=="missing_excluded":
                    data["captures"].remove(invalid)
                elif case=="wrong_digest":
                    invalid["digest"]="0"*64
                elif case=="missing_valid_hash":
                    del valid["hash"]
                elif case=="wrong_valid_hash":
                    valid["hash"]="a"*64
                elif case=="approved_transition":
                    invalid["status"]="approved"
                demo.write_json(path,data)
                ledger=s.ledger(exported=exported,registration=self.dest)
                self.assertEqual(ledger["registration_state"],"registration_failed")
                self.assertIsNone(ledger["registration_missing_keys"])
                path.write_bytes(original)

if __name__ == "__main__":
    unittest.main()
