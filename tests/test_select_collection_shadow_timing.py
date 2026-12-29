"""Synthetic time-based D1/D2 analogues; no private crops or real input."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, Sample, run_auto
from tools.select_collection_route import Halt
from tests import test_select_collection_integration as f
from tests.test_select_collection_r34 import scene
from tests.test_select_collection_r40 import neighbor


class DelayedSource(f.Source):
    def __init__(self, clock, kind, delay):
        super().__init__(clock)
        self.kind,self.delay=kind,delay
        self.release=None
        self.early=False
        self.publication=None
        a,b,c=scene(0,53),scene(1,109),scene(1,193)
        c.paste(demo.jacket(59).resize((146,88)),(578,884))
        self.cache[(0,0)]=neighbor(neighbor(a,b,174),c,348)
        self.cache[(1,0)]=neighbor(neighbor(b,a,-174),c,174)
    def poll(self):
        # Fixed 50ms publisher; repeated reads of a token are byte/time
        # identical even when the driver's poll loop becomes faster.
        seq=int((self.clock()+1e-9)*20)
        if self.publication is not None and self.publication.sequence==seq:
            return self.publication
        at=round(seq*.05,6)
        if self.release is not None and at>=self.release+self.delay:
            if self.kind=="unknown":
                self.publication=Sample(Image.new("RGB",(1080,1920)),self.generation,seq,at,True)
                return self.publication
            self.song=1
            self.early=self.kind=="early_rows" and at < self.release+self.delay+.15
        image=self.cache[(self.song,0)]
        if self.early:
            image=image.copy()
            image.paste("black",cap.BOXES["title"])
        self.publication=Sample(image,self.generation,seq,at,True)
        return self.publication



class DelayedKeys(f.Keys):
    last_tap_receipt=None
    def __init__(self,source,clock,pre_cost):
        super().__init__(source,clock)
        self.pre_cost=pre_cost
    def tap(self,key):
        self.check()
        self.taps.append(key)
        start=self.clock()
        self.clock.sleep(self.pre_cost)
        press=self.clock()
        self.clock.sleep(.012)
        up=self.clock()
        self.source.release=up
        self.last_tap_receipt=dict(status="completed",key=key,started_at=start,
            press=dict(status="accepted",attempted=True,at=press,completed_at=press),
            release_attempts=[dict(status="accepted",attempted=True,at=up,completed_at=up)])


def run_case(root, calibration, *, pre_cost, delay, kind, compare=True, recognize_cost=0, save_cost=0):
    clock=f.FakeClock()
    source=DelayedSource(clock,kind,delay)
    win=DelayedKeys(source,clock,pre_cost)
    logs=[]
    class Detector(cap.Detector):
        def observe(self,image):
            result=super().observe(image)
            clock.sleep(recognize_cost)
            return result
    # Keep actual Detector for fixed timestamps. A loaded subclass uses the
    # pre-existing ordinary recognition path; no private timing claims.
    det=Detector(calibration) if recognize_cost else cap.Detector(calibration)
    with cap.Catalog(root) as catalog:
        class LoadedRecorder(Recorder):
            def record(self,*args,**kwargs):
                result=super().record(*args,**kwargs)
                clock.sleep(save_cost)
                return result
        rec=LoadedRecorder(catalog,"down","mock",log=lambda *_:None)
        try:
            run_auto(source,det,rec,win,mode="down",count=2,diagnose_one=True,
                     clock=clock,sleep=clock.sleep,log=logs.append,compare_movement=compare)
        except Halt:
            pass
        after=(tuple(win.taps),rec.saved,rec.duplicates,catalog.progress["stop_reason"])
    reports=[json.loads(x.partition(" ")[2]) for x in logs if x.startswith("[MOVE_COMPARE] ")]
    polls=[json.loads(x.partition(" ")[2]) for x in logs if x.startswith("[MOVE_POLL] ")]
    new=[row for row in polls if row.get("status")=="new"]
    times=sorted(set(row["after_pre_send_ms"] for row in new if row.get("after_pre_send_ms") is not None))
    gaps=[b-a for a,b in zip(times,times[1:])]
    proc=[row.get("processing_ms",0) for row in new]
    metric=dict(polls=len(polls),new=len(new),cached=sum(row.get("status")=="cached" for row in polls),
                omitted=sum(row.get("omitted",0) for row in polls),max_gap_ms=max(gaps,default=None),
                mean_gap_ms=sum(gaps)/len(gaps) if gaps else None,
                mean_processing_ms=sum(proc)/len(proc) if proc else None)
    return after,reports[0] if reports else None,metric


def benchmark(*, save_cost=0., loads=(0.,.05), select=None):
    rows=[]
    with TemporaryDirectory() as td:
        root=Path(td)
        demo.calibration(root)
        calibration=cap.load_calibration(root/"calibration.json")
        # Ground truth is defined by generated input, not inferred from the
        # collector's A result. Unknown screen has no positively read target.
        cases=(("clean",0.,.08,"normal",True),
               ("d1_time",.27,.234,"normal",True),
               ("d2_unknown",.27,.140,"unknown",False),
               ("early_rows",.05,.125,"early_rows",True),
               ("candidate_1000",.05,.65,"normal",True),
               ("candidate_1500",.05,1.2,"normal",True))
        for load in loads:
            for label,pre,delay,kind,truth in cases:
                if select is not None and label not in select:
                    continue
                stem=f"{label}-{load}"
                off,_,off_poll=run_case(root/(stem+"-off"),calibration,pre_cost=pre,delay=delay,
                                  kind=kind,compare=False,recognize_cost=load,save_cost=save_cost)
                on,report,on_poll=run_case(root/(stem+"-on"),calibration,pre_cost=pre,delay=delay,
                                  kind=kind,compare=True,recognize_cost=load,save_cost=save_cost)
                assert off==on,(label,load,off,on)
                assert len(on[0])<=1
                assert report is not None,(label,load)
                a=report["profiles"]["A"]
                profiles={}
                for name,value in report["profiles"].items():
                    if name=="A":
                        profiles[name]={"candidate":bool(value.get("first_valid")),
                          "capture":bool(value.get("actual_capture")),
                          "state":value.get("row_outcome"),
                          "candidate_at":(value.get("first_valid") or {}).get("at"),
                          "detail_ready_at":(value.get("pin") or {}).get("at"),
                          "capture_at":(value.get("decision_frame") or {}).get("at")}
                    else:
                        profiles[name]={"candidate":value.get("candidate_at") is not None,
                          "capture":value.get("capture_possible_at") is not None,
                          "state":value.get("status"),"strict_row_outcome":value.get("strict_row_outcome"),
                          "candidate_at":value.get("candidate_at"),
                          "detail_ready_at":value.get("detail_ready_at"),
                          "capture_at":value.get("capture_possible_at")}
                rows.append(dict(label=label,recognize_cost_ms=load*1000,save_cost_ms=save_cost*1000,truth=truth,
                    actual=on,actual_equivalent=True,profiles=profiles,off_poll=off_poll,on_poll=on_poll,
                    t_pre=report.get("t_pre"),t_up=report.get("t_up"),
                    local_first=report.get("first_local_change_at"),
                    max_gap_ms=report.get("max_gap_ms"),max_age_ms=report.get("max_age_ms"),
                    retained=report.get("buffer",{}).get("retained"),
                    snapshot_ms=report.get("buffer",{}).get("snapshot_ms"),
                    copy_ms=report.get("buffer",{}).get("copy_ms"),
                    analysis_ms=report.get("buffer",{}).get("analysis_ms"),
                    incomplete=report.get("buffer",{}).get("observation_incomplete")))
    return rows


class ComparisonTiming(unittest.TestCase):
    def test_pre_processing_cost_separates_deadline_and_arrival(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            demo.calibration(root)
            cal=cap.load_calibration(root/"calibration.json")
            off,_,_=run_case(root/"off",cal,pre_cost=.27,delay=.234,kind="normal",compare=False)
            on,r,_=run_case(root/"on",cal,pre_cost=.27,delay=.234,kind="normal",compare=True)
            self.assertEqual(off,on)
            self.assertEqual(len(on[0]),1)
            self.assertIsNotNone(r)
            self.assertGreaterEqual(r["t_up"]-r["t_pre"],.27)
            self.assertLess(r["first_local_change_at"]-r["t_up"],.4)
            self.assertGreater(r["first_local_change_at"]-r["t_pre"],.4)
            self.assertEqual(r["profiles"]["A"]["saved"],on[1])

    def test_passive_has_zero_actual_automatic_input(self):
        with TemporaryDirectory() as td:
            root=Path(td);demo.calibration(root);cal=cap.load_calibration(root/"calibration.json")
            clock=f.FakeClock();source=DelayedSource(clock,"normal",.10);source.release=2.0
            class PassiveKeys(f.Keys):
                def _check_target(self):
                    self.check()
                def tap(self,key):
                    raise AssertionError("passive tried to send")
            win=PassiveKeys(source,clock);logs=[]
            with cap.Catalog(root/"p") as catalog:
                rec=Recorder(catalog,"down","mock",log=lambda *_:None)
                run_auto(source,cap.Detector(cal),rec,win,mode="down",count=2,
                         observe_down=True,compare_movement=True,clock=clock,sleep=clock.sleep,log=logs.append)
                self.assertEqual(win.taps,[])
                self.assertEqual(rec.saved,1)
            r=next(json.loads(x.partition(" ")[2]) for x in logs if x.startswith("[MOVE_COMPARE] "))
            self.assertTrue(r["passive"])
            self.assertIsNone(r["t_up"])
            self.assertEqual(r["profiles"]["A"]["request_count"],0)
            self.assertTrue(all(v.get("capture_possible_at") is None for k,v in r["profiles"].items() if k!="A"))

    def test_save_load_preserves_actual_outcome(self):
        rows=benchmark(save_cost=.12,loads=(.05,),select={"early_rows"})
        self.assertEqual(len(rows),1)
        self.assertTrue(rows[0]["actual_equivalent"])
        self.assertEqual(rows[0]["save_cost_ms"],120)
        self.assertEqual(len(rows[0]["actual"][0]),1)

    def test_no_candidate_on_unknown(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            demo.calibration(root)
            cal=cap.load_calibration(root/"calibration.json")
            on,r,_=run_case(root/"on",cal,pre_cost=.27,delay=.14,kind="unknown",compare=True)
            self.assertEqual(on[1],1)
            self.assertTrue(all(x.get("capture_possible_at") is None for k,x in r["profiles"].items() if k!="A"))


if __name__=="__main__":
    import sys
    if "--save-benchmark" in sys.argv:
        print(json.dumps(benchmark(save_cost=.12,loads=(.05,),select={"clean","d1_time","early_rows"}),ensure_ascii=False,indent=2))
    elif "--benchmark" in sys.argv:
        print(json.dumps(benchmark(),ensure_ascii=False,indent=2))
    else:
        unittest.main()
