"""Manual-only capture -> fixed PR4/PR5 -> exact individual PR1 evidence.

Public synthetic image data only; no Qt application, Spout or Portal access.
"""
from pathlib import Path
import bz2
import pickle
from unittest.mock import patch
from tempfile import TemporaryDirectory
import json
import shutil
import unittest
from PIL import Image

from tools import demo_select_propose as demo, select_propose as proposal
from tools import select_collection_capture as cap, select_register as register
from tools import select_collection_manual as manual
from tools.select_capture import capture_digest
from tools.select_collection_review import review_round
from tools.select_review_inputs import load_inputs
from tools.select_review import ReviewSession
from tools.select_review_ui import approval_images, image_bytes, chart_search, manual_capture_order


class CaptureOnlyReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "fixture"
        self.root = demo.generate(self.base)
        self.cal = self.base / "calibration.json"
        self.master = self.base / "master.json"

    def material(self, source="chart_A_nov", *, order=1, blank=False, bad=None):
        folder = self.root / manual.MANUAL_DIR / f"capture_20260101_000000_{order:06d}_{order:010x}"
        folder.mkdir(parents=True, exist_ok=False)
        for name, dest in manual.MANUAL_NAMES.items():
            shutil.copyfile(self.root / source / name, folder / dest)
        if blank:
            for name in ("title.png", "title_right.png"):
                Image.new("RGB", proposal.SIZES[name], "black").save(folder / manual.MANUAL_NAMES[name])
        payloads = {name: (folder / dest).read_bytes() for name, dest in manual.MANUAL_NAMES.items()}
        slot = source.rsplit("_", 1)[-1]
        meta = dict(schema=manual.MANUAL_SCHEMA, captured_at="2026-01-01T00:00:00+00:00",
                    capture_id=folder.name, previous_capture=None, capture_order=order,
                    reference_size=cap.SIZE, boxes_ltrb=cap.BOXES,
                    source=dict(method="spout", geometry=[cap.SIZE, cap.centered(cap.SIZE,False),False,0],
                                capture_region=None, generation=["test",1], sequence=3,
                                at=1.3, first_at=1.0, stable_frames=3, stable_ms=300),
                    observed_slot=slot, observed_levels=demo.LEVELS, identity_ready=not blank,
                    reason="synthetic manual evidence", stable=True, transition=False,
                    png_digest=capture_digest(sorted(payloads.items())))
        if bad:
            meta.update(bad)
        demo.write_json(folder / manual.META_NAME, meta)
        return folder, folder.relative_to(self.root).as_posix()

    def review(self):
        return review_round(self.root, self.base / "rounds", self.cal,
                            synthetic_master=self.master, status=lambda *_: None)

    def approve(self, session, source, key):
        session.decide(source,key,"approved",manual=True,stable_normal=True,
                       reason="synthetic explicit stable chart confirmation")

    def test_fixed_set_round_individual_binding_reopen_and_export(self):
        # Manual material has a strong old hash but cannot replace the normal
        # seed for any other difficulty, even with complete title ink.
        folder, source = self.material()
        self.assertNotIn(folder, list(self.root.rglob("chart_*")))
        self.assertFalse((folder/"jacket.png").exists())
        shutil.rmtree(self.root / "chart_A_nov")
        s, path, resumed = self.review()
        self.assertFalse(resumed)
        r = s.rows[source]
        self.assertEqual(r["status"],"review")
        self.assertTrue(r["capture_only"])
        self.assertFalse(r["invalid"], r)
        self.assertIsNone(r["proposal_key"])
        self.assertEqual(r["evidence_count"],0)
        self.assertTrue(r["candidates"])
        self.assertTrue(all(s.rows[f"chart_A_{slot}"]["status"]!="inferred"
                            for slot in ("adv","exh","APPEND")))
        self.assertIn(source,s.batch_preview([source])["excluded"])
        self.assertEqual(len(approval_images(s.inputs,r)),5)
        self.assertEqual(image_bytes(s.inputs,r,"jacket.png"),(folder / manual.MANUAL_NAMES["jacket.png"]).read_bytes())
        key=demo.chart_key("A","nov")
        s.decide(source,key,"pending",manual=True,reason="tentative")
        self.assertEqual(s.ledger()["charts"][key]["capture_count"],0)
        self.assertEqual(s.ledger()["capture_only_counts"],{"pending":1})
        self.assertEqual(s.ledger()["charts"][key]["approved_count"],0)
        s.save()
        self.assertEqual(s.export(self.base / "pending"),{})
        restored, same, resumed = self.review()
        self.assertTrue(resumed)
        self.assertEqual(path,same)
        self.assertIn(source,restored.batch_preview([source])["excluded"])
        self.assertNotIn(source, restored._export_decisions())
        self.approve(restored,source,key)
        restored.save()
        again, _, resumed = self.review()
        self.assertTrue(resumed)
        out=again.export(self.base/"approved")
        self.assertEqual(out[source]["key"],key)
        self.assertTrue(out[source]["manual"] and out[source]["capture_only"])
        self.assertTrue(out[source]["stable_normal"])
        self.assertFalse((self.base/"approved"/"decisions.json").exists())
        self.assertEqual(again.ledger(exported=out)["charts"][key]["approved_count"],1)
        self.assertIn(source, again.batch_preview([source])["excluded"])
        # A manually edited decision cannot restore ordinary approval.
        prior=dict(again.decisions[source])
        again.decisions[source]["manual"]=False
        with self.assertRaises(ValueError):
            again.save()
        from tools.select_review_ledger import build_ledger
        self.assertEqual(build_ledger(again.inputs,again.decisions)["charts"][key]["approved_count"],0)
        again.decisions[source]=prior
        # PR1 validates manual source metadata and its own hash and level data.
        rows = register.scan(again.inputs.root,None)
        values=list(register.approved(rows,out,again.inputs.charts))
        self.assertEqual(values,[(key,r["hash16"])])
        bad={source:{k:v for k,v in out[source].items() if k!="manual"}}
        with self.assertRaises(ValueError):
            list(register.approved(register.scan(again.inputs.root,None),bad,again.inputs.charts))
        again.decide(source,None,"reshoot",manual=True,reason="recapture")
        again.save()
        self.assertEqual(again.export(self.base/"reshoot"),{})
        self.assertEqual(again.ledger()["capture_only_counts"],{"reshoot":1})
        with self.assertRaises(ValueError):
            again.read_export(self.base/"approved"/"export.json")

    def test_blank_title_no_candidate_entity_search_and_slot_rejection(self):
        folder, source = self.material("chart_C_nov",blank=True)
        shutil.rmtree(self.root/"chart_C_nov")
        master=json.loads(self.master.read_text())
        master["titles"]["D"][0]="&#8364;test melody"
        master["jacket"]["nov"]={}
        demo.write_json(self.master,master)
        s,_,_=self.review()
        r=s.rows[source]
        self.assertFalse(r["invalid"],r["reasons"])
        self.assertEqual(r["candidates"],[])
        key=demo.chart_key("D","nov")
        for query in ("€test","&#8364;test"):
            self.assertEqual(chart_search(s.inputs.charts,query,"nov",s.inputs.master),[key])
        for different in (demo.chart_key("D","adv"),"not-a-chart"):
            with self.assertRaises(ValueError):
                self.approve(s,source,different)
        self.approve(s,source,key)
        s.save()
        self.assertEqual(s.export(self.base/"out")[source]["key"],key)
        self.assertEqual(s.inputs.charts[key]["title"],"&#8364;test melody")

    def test_missing_tampered_unsupported_and_misplaced_rejected(self):
        missing, ms = self.material(order=1)
        (missing/manual.META_NAME).unlink()
        changed, cs = self.material(order=2)
        Image.new("RGB", proposal.SIZES["jacket.png"], "red").save(changed/manual.MANUAL_NAMES["jacket.png"])
        wrong, ws = self.material(order=3,bad={"schema":"unsupported"})
        extra, es = self.material(order=4)
        (extra/"unexpected.txt").write_text("synthetic")
        misplaced, _ = self.material(order=5)
        renamed=self.root/"chart_manual"
        misplaced.rename(renamed)
        s,_,_=self.review()
        for source in (ms,cs,ws,es,"chart_manual"):
            self.assertTrue(s.rows[source]["invalid"], s.rows[source])
            self.assertIsNone(s.rows[source]["proposal_key"])
            with self.assertRaises(ValueError):
                self.approve(s,source,demo.chart_key("A","nov"))
        self.assertFalse(s.groups(filter_name="manual_unlinked"))
        self.assertEqual(sum(len(rows) for rows in s.groups(filter_name="capture_only").values()),4)
        s.save()
        self.assertEqual(s.export(self.base/"out"),{})
        self.assertFalse(any(r.get("hash") for r in register.scan(s.inputs.root,None)
                             if r["source"] in (ms,cs,ws,es,"chart_manual")))

    def test_snapshot_metadata_change_and_normal_mixed_unchanged(self):
        baseline=proposal.calculate(self.root,self.cal,synthetic_master=self.master)
        a,src=self.material(order=3)
        b,src2=self.material(order=2)
        s,path,_=self.review()
        ordinary=[r for r in s.inputs.rows if not r.get("capture_only")]
        normalized=json.loads(json.dumps(baseline["rows"]))
        self.assertEqual(ordinary,normalized)
        self.assertEqual([r["source"] for r in manual_capture_order(s.inputs.rows)],[src2,src])
        for source in (src,src2):
            self.assertIn("previous_capture_unknown",s.rows[source]["manual_order_issue"])
            self.assertIn("manual_order_unverified",s.rows[source]["reasons"])
        self.assertIn(src,s.groups(filter_name="manual_unlinked")[s.rows[src]["group_id"]][0]["source"])
        key=demo.chart_key("A","nov")
        self.approve(s,src,key)
        s.save()
        # A post-review provenance-only change to the frozen source changes
        # the PR1 digest and blocks both dialog and export.
        record=s.inputs.root/src
        meta=json.loads((record/manual.META_NAME).read_text())
        meta["reason"]="edited"
        demo.write_json(record/manual.META_NAME,meta)
        with self.assertRaises(ValueError):
            approval_images(s.inputs,s.rows[src])
        # R8 preserves decisions only as an unverified draft, never an export.
        s.save()
        self.assertTrue(s.state["unverified"])
        with self.assertRaises(ValueError):
            s.export(self.base/"invalid")
        self.assertFalse((self.base/"invalid").exists())
        self.assertNotEqual(register.scan_capture(record,s.inputs.root)["digest"],s.rows[src]["digest"])
        fresh, different, resumed=self.review()
        self.assertNotEqual(path,different)
        self.assertFalse(resumed)
        self.assertFalse(fresh.decisions)

    def test_registration_uses_exact_individual_manual_evidence_and_ledger(self):
        _, source = self.material(blank=True)
        # Use a trusted synthetic pickle in a temporary directory, just as
        # the existing PR1/5 integration tests do. No real master is loaded.
        local_master=self.base/"synthetic-fixed-master"
        local_master.write_bytes(bz2.compress(pickle.dumps(json.loads(self.master.read_text()))))
        with patch.object(proposal,"MASTER",local_master), patch.object(register,"MASTER",local_master):
            session,_,_=review_round(self.root,self.base/"rounds",self.cal,status=lambda *_:None)
            key=demo.chart_key("A","nov")
            self.approve(session,source,key)
            session.save()
            exported=session.export(self.base/"out")
            registration=self.base/"registration"
            registration.mkdir()
            shutil.copyfile(self.base/"out"/"decisions.json",registration/"decisions.json")
            register.run(session.inputs.root, registration)
            ledger=session.ledger(exported=exported,registration=registration)
            self.assertEqual(ledger["registration_state"],"verified_registration",
                             ledger["registration_error"])
            self.assertEqual(ledger["charts"][key]["coverage"],"normal_approved")
            self.assertEqual(ledger["capture_only_counts"],{"approved":1})
            self.assertEqual(register.read(registration/"addon.json")["normal"],
                             {key:session.rows[source]["hash16"]})
            # A new conflicting association or exception, introduced only
            # at registration, must not be authorized by the manual export.
            h=session.rows[source]["hash16"]
            near=f"{int(h,16)^1:064x}"
            registered=register.scan(session.inputs.root,None)
            list(register.approved(registered,exported,session.inputs.charts))
            other=demo.chart_key("B","nov")
            self.assertEqual(register.manual_conflicts(registered,[(key,h),(other,near)],{},session.inputs.charts),[key])
            self.assertEqual(register.manual_conflicts(registered,[(key,h)],{"hold":{"samples":[near]}},session.inputs.charts),[key])

    def test_legacy_marker_is_not_a_capture_only_record(self):
        demo.write_json(self.root/"chart_A_nov"/"meta.json",{"capture_only":True,"requires_manual_link":True})
        s,_,_=self.review()
        self.assertTrue(s.rows["chart_A_nov"]["invalid"])
        self.assertNotIn("chart_A_nov",s.batch_preview(["chart_A_nov"])["eligible"])
        self.assertFalse(any(s.rows[f"chart_A_{slot}"]["status"]=="inferred"
                             for slot in ("adv","exh","APPEND")))


if __name__=="__main__":
    unittest.main()
