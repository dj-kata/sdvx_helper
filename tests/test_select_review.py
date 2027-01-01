"""End-to-end synthetic operator workflow and approval boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import unittest
from PIL import Image

from tools import demo_select_propose as demo, select_propose as proposal, select_register as register
from tools.select_review_inputs import load_inputs
from tools.select_review import ReviewSession


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "fixtures"
        self.root = demo.generate(self.base)
        self.cal = self.base / "calibration.json"
        self.master = self.base / "master.json"
        self.report = self.base / "report" / "proposals.json"

    def session(self, *, work="work"):
        if not self.report.exists():
            proposal.run(self.root, self.report.parent, self.cal, synthetic_master=self.master)
        inputs = load_inputs(self.root, self.report, self.cal, synthetic_master=self.master)
        return ReviewSession(inputs, self.base / work)

    def approve(self, session, source, key):
        session.decide(source, key, "approved", stable_normal=True, manual=True,
                       reason="synthetic explicit operator confirmation")

    def test_priority_union_and_explicit_batch(self):
        s = self.session()
        priority = {r["source"] for rows in s.groups(priority=True).values() for r in rows}
        self.assertEqual(priority, {"chart_C_adv", "chart_C_nov", "chart_transition", "chart_missing"})
        with self.assertRaises(ValueError):
            s.approve_batch(["chart_A_nov", "chart_C_nov"])
        self.assertFalse(s.decisions)
        # Filtering does not imply checkbox selection; only explicit sources.
        s.approve_batch(["chart_A_nov", "chart_B_nov"])
        self.assertEqual(set(s.decisions), {"chart_A_nov", "chart_B_nov"})
        with self.assertRaises(ValueError):
            s.export(self.base/"unsaved")
        s.save()
        result = s.export(self.base/"out")
        self.assertEqual(set(result), {"chart_A_nov", "chart_B_nov"})
        self.assertFalse((self.base/"out/decisions.json").exists())
        self.assertTrue((self.base/"out/demo-decisions.json").is_file())
        self.assertTrue((self.base/"out/DEMO").exists())

    def test_partial_right_direct_and_inferred_excluded(self):
        cal = json.loads(self.cal.read_text())
        cal["right"] = [r for r in cal["right"] if r["slot"] not in ("nov", "adv")]
        demo.write_json(self.cal, cal)
        s = self.session()
        priority = [r["source"] for rows in s.groups(priority=True).values() for r in rows]
        self.assertEqual(len(priority), len(set(priority)))
        for source in ("chart_A_nov", "chart_A_adv"):
            self.assertIn(source, priority)
            self.assertTrue(s.rows[source]["right_check"]["visual_review_required"])
            self.assertIn(source, s.batch_preview([source])["excluded"])
            with self.assertRaises(ValueError):
                s.approve_batch([source])
        self.approve(s, "chart_A_nov", demo.chart_key("A","nov"))
        self.assertEqual(s.decisions["chart_A_nov"]["status"], "approved")
        self.assertNotIn("chart_A_adv", s.decisions)

    def test_root_correction_demotes_and_requires_review(self):
        s = self.session()
        with self.assertRaises(ValueError):
            s.approve_batch(["chart_A_nov", "chart_A_adv", "chart_A_exh"])
        s.approve_batch(["chart_A_nov"])
        for dep in ("chart_A_adv", "chart_A_exh"):
            self.approve(s, dep, s.effective_key(dep))
        s.decide("chart_A_nov", demo.chart_key("B","nov"), "pending", manual=True, reason="wrong song")
        for source in ("chart_A_adv", "chart_A_exh"):
            self.assertEqual(s.decisions[source]["status"], "pending")
            self.assertTrue(s.decisions[source]["recheck"])
            self.assertEqual(s.effective_key(source), s.rows[source]["proposal_key"])
            self.assertIn(source, s.batch_preview([source])["excluded"])
        s.save()
        resumed = ReviewSession(load_inputs(self.root,self.report,self.cal,synthetic_master=self.master),
                                self.base/"work",resume=True)
        self.assertEqual(resumed.decisions,s.decisions)
        self.assertFalse(any(x["status"]=="approved" for x in resumed.export(self.base/"out").values()))

    def test_individual_correction_split_and_example(self):
        s = self.session()
        self.approve(s, "chart_C_nov", demo.chart_key("C","nov"))
        s.decide("chart_C_adv",demo.chart_key("D","adv"),"example",manual=True,reason="synthetic")
        self.assertIn("C", s.groups())
        self.assertIn("D", s.groups())
        self.assertNotEqual(s.effective_key("chart_C_adv"),s.effective_key("chart_C_nov"))
        s.save()
        result=s.export(self.base/"out")
        self.assertEqual(result["chart_C_adv"]["status"],"example")
        self.assertNotIn("stable_normal",result["chart_C_adv"])
        self.assertEqual(result["chart_C_nov"]["digest"],s.rows["chart_C_nov"]["digest"])

    def test_invalid_known_exception_and_conflicting_right(self):
        s=self.session()
        for source in ("chart_transition","chart_missing"):
            with self.assertRaises(ValueError):
                self.approve(s,source,demo.chart_key("A","nov"))
        with self.assertRaises(ValueError):
            self.approve(s,"chart_A_nov",demo.chart_key("A","adv"))
        with self.assertRaises(ValueError):
            self.approve(s,"chart_A_nov","fake")
        self.assertEqual(s.decisions,{})

    def test_duplicate_representative_and_existing_normal(self):
        shutil.copytree(self.root/"chart_A_nov", self.root/"chart_duplicate")
        s=self.session()
        self.assertIn("chart_duplicate",s.batch_preview(["chart_duplicate"])["excluded"])
        both=s.batch_preview(["chart_A_nov","chart_duplicate"])
        self.assertEqual(set(both["excluded"]),{"chart_A_nov","chart_duplicate"})
        self.assertFalse(both["eligible"])
        self.approve(s,"chart_duplicate",demo.chart_key("A","nov"))
        with self.assertRaises(ValueError):
            self.approve(s,"chart_A_nov",demo.chart_key("A","nov"))
        s.decide("chart_A_nov",demo.chart_key("A","nov"),"example",manual=True,reason="second sample")
        self.assertEqual(sum(d["status"]=="approved" for d in s.decisions.values()),1)
        s.save()
        out=s.export(self.base/"out")
        self.assertEqual(sum(d["status"]=="approved" for d in out.values()),1)

    def test_manual_reassignment_unresolved_shared_or_near(self):
        # Both captures belong to the same song at first. One different
        # near hash may hold PR4's proposal, but the operator can choose a
        # representative. Reassignment to an unrelated song must invalidate
        # the former approval instead of allowing a shared-value export.
        original = self.root / "chart_A_nov" / "jacket.png"
        with Image.open(original) as im:
            modified = im.convert("RGB")
            original_hash = demo.new_hash(im)
        modified.paste("white", (59, 36, 78, 55))
        if demo.new_hash(modified) == original_hash:
            modified.paste("black", (59, 36, 78, 55))
        demo.capture(self.root,"chart_near",modified,"nov",title_seed=27)
        s=self.session()
        a,b="chart_A_nov","chart_near"
        distance=(int(s.rows[a]["hash16"],16)^int(s.rows[b]["hash16"],16)).bit_count()
        self.assertLessEqual(distance,16)
        self.assertGreater(distance,0)
        self.approve(s,a,demo.chart_key("A","nov"))
        s.decide(b,demo.chart_key("B","nov"),"pending",manual=True,reason="manual split")
        self.assertEqual(s.decisions[a]["status"],"pending")
        self.assertTrue(s.decisions[a]["recheck"])
        for source,key in ((a,demo.chart_key("A","nov")),(b,demo.chart_key("B","nov"))):
            with self.assertRaises(ValueError):
                self.approve(s,source,key)
        s.save()
        result=s.export(self.base/"out")
        self.assertFalse(any(d["status"]=="approved" for d in result.values()))

    def test_manual_inference_basis_recheck_and_concurrent_state(self):
        s=self.session()
        self.approve(s,"chart_A_adv",demo.chart_key("A","adv"))
        s.save()
        stale=ReviewSession(load_inputs(self.root,self.report,self.cal,synthetic_master=self.master),
                            self.base/"work",resume=True)
        s.decide("chart_A_nov",demo.chart_key("A","nov"),"pending",manual=True,reason="hold")
        self.assertTrue(s.decisions["chart_A_adv"]["recheck"])
        self.approve(s,"chart_A_adv",demo.chart_key("A","adv"))
        s.save()
        with self.assertRaises(ValueError):
            stale.save()
        s.decide("chart_A_nov",demo.chart_key("A","nov"),"approved",stable_normal=True,
                 manual=True,reason="confirmed now")
        self.assertEqual(s.decisions["chart_A_adv"]["status"],"pending")
        self.assertTrue(s.decisions["chart_A_adv"]["recheck"])

    def test_tampered_state_normal_eligibility(self):
        s=self.session()
        # A hand-modified state is not accepted as an ordinary batch approval.
        s.decisions["chart_C_nov"]=s._entry(demo.chart_key("C","nov"),"approved",True,False,"",False)
        with self.assertRaises(ValueError):
            s.save()
        s.decisions.clear()
        s.decisions["chart_missing"]=s._entry(demo.chart_key("C","nov"),"approved",True,True,"test",False)
        with self.assertRaises(ValueError):
            s.save()

    def test_source_change_before_export(self):
        s=self.session()
        s.approve_batch(["chart_A_nov"])
        s.save()
        demo.write_json(self.root/"chart_A_nov"/"meta.json",{"stable":False})
        with self.assertRaises(ValueError):
            s.export(self.base/"out")
        self.assertFalse((self.base/"out").exists())
        with self.assertRaises(ValueError):
            load_inputs(self.root,self.report,self.cal,synthetic_master=self.master)


class PublicMasterIntegration(unittest.TestCase):
    def test_artificial_captures_with_real_key_isolated_registration(self):
        # Separate from synthetic-master demo: public master + artificial
        # images, local temp only. Never invoke production registration.
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            root=base/"captures";root.mkdir()
            demo.calibration(base)
            master, charts, header=proposal.load_master()
            key, chart=next((k,c) for k,c in charts.items() if c["slot"]=="nov" and c["level"]==3
                             and tuple(master["titles"][c["song"]][3:7])==demo.LEVELS)
            demo.capture(root,"chart_artificial",demo.jacket(9182),"nov",
                         levels=demo.LEVELS,title_seed=100)
            proposal.run(root,base/"report",base/"calibration.json")
            inputs=load_inputs(root,base/"report/proposals.json",base/"calibration.json")
            session=ReviewSession(inputs,base/"review")
            session.decide("chart_artificial",key,"approved",stable_normal=True,manual=True,
                           reason="Artificial fixture; test only")
            session.save()
            decisions=session.export(base/"registration")
            register.run(root,base/"registration")
            addon=register.read(base/"registration/addon.json")
            self.assertEqual(addon["normal"],{key:inputs.rows[0]["hash16"]})
            result=session.ledger(exported=decisions,registration=base/"registration")
            self.assertEqual(result["registration_state"],"verified_registration",result.get("registration_error"))
            self.assertEqual(result["counts"]["total"]["normal_approved"],1)
            self.assertEqual(result["counts"]["total"]["total"],len(charts))
            missing=register.read(base/"registration/missing.json")
            self.assertEqual(set(result["registration_missing_keys"]),set(missing))
            self.assertNotIn(key,missing)
            selected=next(iter(missing))
            assigned=session.write_assignment(base/"assignment",export_path=base/"registration/export.json",
                                              registration=base/"registration",selected=[selected])
            self.assertEqual(assigned,[selected])
            self.assertEqual(register.read(base/"assignment/assignment.json"), {selected: missing[selected]})
            with self.assertRaises(ValueError):
                session.write_assignment(base/"invalid-assignment",export_path=base/"registration/export.json",
                                         registration=base/"registration",selected=[key])
            self.assertFalse((base/"invalid-assignment").exists())
            # Edited/mismatched original export cannot count as current.
            manifest=base/"registration/export.json"
            altered=json.loads(manifest.read_text())
            altered["decisions"]["chart_artificial"]["stable_normal"]=1
            demo.write_json(manifest,altered)
            with self.assertRaises(ValueError):
                session.read_export(manifest)


if __name__ == "__main__":
    unittest.main()
