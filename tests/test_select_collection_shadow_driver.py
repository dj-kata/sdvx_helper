"""End-to-end generated comparison runs; no Windows, Spout or actual keys."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, run_auto
from tools.select_collection_route import Halt
from tools.select_collection_shadow_replay import successful_release, ComparisonSession
from tests import test_select_collection_integration as fixtures


class ReceiptKeys(fixtures.Keys):
    last_tap_receipt = None
    def _check_target(self):
        self.check()
    def tap(self,key):
        start=self.clock()
        super().tap(key)
        self.clock.sleep(.012)
        self.last_tap_receipt={"status":"completed","key":key,"started_at":start,
            "press":{"status":"accepted","attempted":True,"at":start,"completed_at":start},
            "release_attempts":[{"status":"accepted","attempted":True,"at":self.clock(),"completed_at":self.clock()}]}


class ComparisonDriver(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.folder)
        self.cal=cap.load_calibration(self.folder/"calibration.json")

    def run_once(self,compare,*,mode="all",passive=False,focus_loss=None, load=0):
        clock=fixtures.FakeClock()
        source=fixtures.Source(clock)
        win=ReceiptKeys(source,clock,focus_loss=focus_loss)
        logs=[]
        detector=cap.Detector(self.cal)
        class Loaded(cap.Detector):
            def observe(self,image):
                result=super().observe(image)
                clock.sleep(load)
                return result
        if load:
            detector=Loaded(self.cal)
        with cap.Catalog(self.folder/f"{mode}-{compare}-{passive}-{focus_loss}-{load}") as catalog:
            rec=Recorder(catalog,mode,"mock",log=lambda *_:None)
            try:
                run_auto(source,detector,rec,win,mode=mode,count=2,clock=clock,sleep=clock.sleep,
                         log=logs.append,diagnose_one=not passive,observe_down=passive,
                         compare_movement=compare)
                reason=catalog.progress["stop_reason"]
            except Halt as exc:
                reason=str(exc)
            reports=[json.loads(row.partition(" ")[2]) for row in logs
                     if row.startswith("[MOVE_COMPARE] ")]
            result=(tuple(win.taps),rec.saved,rec.duplicates,reason)
            self.assertFalse(win.armed)
            return result,reports,logs

    def test_actual_all_unchanged_with_comparison(self):
        original,_,_ = self.run_once(False)
        comparison,reports,_ = self.run_once(True)
        self.assertEqual(original,comparison)
        self.assertEqual(comparison[:3],(("RIGHT",),2,0))
        self.assertEqual(len(reports),1)
        r=reports[0]
        self.assertTrue(r["comparison_only"])
        self.assertEqual(r["actual_policy"],"unchanged")
        self.assertEqual(r["profiles"]["A"]["saved"],2)
        self.assertEqual(r["profiles"]["A"]["request_count"],1)
        self.assertEqual(r["profiles"]["A"]["api_receipt"]["status"],"completed")
        self.assertEqual(r["profiles"]["B"]["status"],"capture_possible",r["profiles"]["B"])

    def test_shifted_destination_conflict_only_vetoes_comparison(self):
        from tests.test_select_collection_e import move_strip
        from tests.test_select_collection_r40 import neighbor
        from tests.test_select_collection_r47 import chart

        below=chart(1,0,791)
        source,target=(neighbor(chart(0,slot,51),below,174) for slot in (0,1))
        first=move_strip(target,3)
        first.paste(demo.levels_image((3,8,14,18),'adv'),cap.BOXES['levels'])
        first.paste('black',cap.BOXES['title'])

        class Transition(fixtures.Source):
            def __init__(self,clock):
                super().__init__(clock)
                self.cache={(0,0):source,(0,1):first}

            def poll(self):
                sample=super().poll()
                if self.slot==1:
                    self.cache[0,1]=target
                return sample

        with patch.object(fixtures,'Source',Transition):
            actual,_,_=self.run_once(False)
            comparison,reports,_=self.run_once(True)
        self.assertEqual(actual,(("RIGHT",),2,0,"single_operation_complete"))
        self.assertEqual(comparison,actual)
        method=reports[0]['method_e']
        self.assertIsNotNone(method['first_failure'])
        self.assertEqual(method['first_failure']['reason'],'destination_levels_changed')
        self.assertEqual(len(method['profiles']),6)
        for profile in method['profiles'].values():
            self.assertIsNone(profile['capture_possible_at'])
            self.assertFalse(profile['continue_candidate'])

    def test_actual_down_unchanged(self):
        before,_,_=self.run_once(False,mode="down")
        after,reports,_=self.run_once(True,mode="down")
        self.assertEqual(before,after)
        self.assertEqual(len(reports),1)
        self.assertEqual(after[:3],(("DOWN",),2,0))
        self.assertEqual(reports[0]["profiles"]["A"]["saved"],2)

    def test_bad_receipt_no_success(self):
        normal={"status":"completed","started_at":1.0,
                "press":{"attempted":True,"status":"accepted","at":1.0,"completed_at":1.001},
                "release_attempts":[{"attempted":True,"status":"accepted","at":1.012,"completed_at":1.013}]}
        self.assertEqual(successful_release(normal,1.0),1.013)
        self.assertIsNone(successful_release(normal,1.1))
        self.assertIsNone(successful_release({**normal,"press":{**normal["press"],"attempted":False}}))
        self.assertIsNone(successful_release({**normal,"release_attempts":[{**normal["release_attempts"][0],"at":.99}]}))
        self.assertIsNone(successful_release({"status":"stopped","press":{"status":"accepted",
            "completed_at":1.0},"release_attempts":[{"status":"accepted","completed_at":1.01}]}))
        self.assertIsNone(successful_release({"status":"completed","press":{"status":"accepted",
            "completed_at":1.0},"release_attempts":[{"status":"rejected","completed_at":1.01},
            {"status":"accepted","completed_at":1.02}]}))

    def test_comparison_failure_does_not_change_actual(self):
        expected,_,_=self.run_once(False)
        with patch.object(ComparisonSession,"poll",side_effect=RuntimeError("synthetic comparison failure")):
            outcome,reports,_=self.run_once(True)
        self.assertEqual(outcome,expected)
        self.assertEqual(len(reports),1)
        self.assertTrue(reports[0]["buffer"]["observation_incomplete"])

    def test_duplicate_is_not_a_new_hypothetical_capture(self):
        root=self.folder/"duplicate"
        for compare in (False,True):
            clock=fixtures.FakeClock();source=fixtures.Source(clock)
            win=ReceiptKeys(source,clock);logs=[]
            with cap.Catalog(root) as catalog:
                rec=Recorder(catalog,"all","mock",log=lambda *_:None)
                run_auto(source,cap.Detector(self.cal),rec,win,mode="all",count=2,
                    diagnose_one=True,compare_movement=compare,clock=clock,sleep=clock.sleep,log=logs.append)
                self.assertEqual(win.taps,["RIGHT"])
                self.assertEqual(len(catalog.paths),2)
                self.assertEqual((rec.saved,rec.duplicates),(0,2) if compare else (2,0))
                if compare:
                    r=next(json.loads(x.partition(" ")[2]) for x in logs if x.startswith("[MOVE_COMPARE] "))
                    self.assertTrue(r["profiles"]["B"]["would_duplicate"])
                    self.assertTrue(all(v.get("capture_possible_at") is None for k,v in r["profiles"].items() if k!="A"))
                    self.assertTrue(all(v.get("post_capture_confirmed_at") is None
                                        for k,v in r["profiles"].items() if k!="A"))
                    self.assertTrue(all(v.get("would_duplicate") for k,v in r["profiles"].items() if k!="A"))
                    self.assertEqual(r["profiles"]["A"]["duplicates"],2)

    def test_focus_loss_after_release_has_identical_stop(self):
        before,_,_=self.run_once(False,focus_loss=2.1)
        after,reports,_=self.run_once(True,focus_loss=2.1)
        self.assertEqual(before,after)
        self.assertEqual(len(after[0]),1)
        self.assertEqual(after[1],1)
        self.assertTrue(all(v.get("capture_possible_at") is None for k,v in reports[0]["profiles"].items() if k!="A"))

    def test_buffer_loss_never_claims_capture(self):
        before,_,_=self.run_once(False)
        with patch("tools.select_collection_shadow_replay.MAX_FRAMES",2):
            after,reports,_=self.run_once(True)
        self.assertEqual(before,after)
        self.assertGreater(reports[0]["buffer"]["dropped"],0)
        self.assertEqual(reports[0]["buffer"]["first_gap"]["reason"],"record_count_limit")
        self.assertTrue(all(v.get("capture_possible_at") is None for k,v in reports[0]["profiles"].items() if k!="A"))

    def test_reject_comparison_in_normal_walk(self):
        clock=fixtures.FakeClock()
        source=fixtures.Source(clock)
        win=ReceiptKeys(source,clock)
        with self.assertRaisesRegex(Halt,"comparison requires"):
            run_auto(source,cap.Detector(self.cal),object(),win,mode="all",count=2,
                     compare_movement=True,clock=clock,sleep=clock.sleep)
        self.assertEqual(win.taps,[])


if __name__=="__main__":
    unittest.main()
