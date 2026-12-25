"""End-to-end selection collection for independently scrolling synthetic panes.

The three schedules never have a common stationary frame. Every stored chart
uses the original five crops from one Detector observation, with mock keys.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame
from tests.test_select_collection_integration import FakeClock, Keys
from tests.test_select_collection_r40 import neighbor
from tests.test_select_collection_marquee import text

SCHEDULES=((0,60),(20,80),(40,60))
SPEEDS=(3,4,5)


def phases(n):
    return tuple(sum((k-offset)%period>=16 for k in range(1,n+1))*speed
                 for (offset,period),speed in zip(SCHEDULES,SPEEDS))


def picture(song,slot,n,*,different_artist=False,different_title=False, include_rows=True):
    image=frame(song,slot)
    offsets=phases(n)
    for i,(file,(x,y,r,b)) in enumerate(cap.TITLE_BOXES):
        bx,by,*_=cap.BOXES[file[:-4]]
        seed=(31,119,827)[i]+song*1013+(777 if different_artist and i==1
                                      or different_title and i in (0,2) else 0)
        period=text(seed,(479,433,524)[i],(43,36,53)[i])
        strip=np.take(period,np.arange(offsets[i],offsets[i]+r-x),axis=1,mode="wrap")
        raw=Image.fromarray(np.asarray(np.clip(strip+70,0,255),dtype=np.uint8)).convert("RGB")
        image.paste(raw.resize((r-x,b-y),Image.Resampling.NEAREST),(bx+x,by+y))
    # Normal selected row structure; upper/below are provided by the live
    # source's actual current simulated list, not by expected labels.
    if include_rows:
        image.paste((205,215,220),(748,960,1044,1002))
    return image


class ContinuousCollector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);demo.calibration(p)
            cls.detector=cap.Detector(cap.load_calibration(p/"calibration.json"))

    def execute(self,mode,count,*,fail_phase=None,skip=False):
        clock=FakeClock()
        class Source:
            folder=False
            slot=song=0
            generation=1
            first_time=0.
            last=None
            previous_song_image=None
            cached=None
            def poll(self):
                if fail_phase=="stale_after" and recorder.saved and self.cached is not None:
                    return self.cached
                n=max(0,round((clock.now-self.first_time)*20))
                if self.song>=2:
                    im=frame(1,0,folder=True)
                else:
                    different=(fail_phase=="before" and clock.now>=.55
                               or fail_phase=="after" and recorder.saved)
                    im=picture(self.song,self.slot,n,different_artist=bool(different),
                               different_title=fail_phase=="common_art" and clock.now>=.55)
                    if self.song==0:
                        im=neighbor(im,picture(1,0,0),174)
                    elif self.previous_song_image is not None:
                        im=neighbor(im,self.previous_song_image,-174)
                self.last=im
                self.cached=app.Sample(im,self.generation,round(clock.now*20),
                                       clock.now,sender_new=True)
                return self.cached
        source=Source()
        class MockKeys(Keys):
            last_tap_receipt=None
            def tap(self,key):
                prev=source.last
                super().tap(key)
                if key=="DOWN":
                    source.previous_song_image=prev
                    source.first_time=clock.now
                    if skip:source.song+=1
                self.last_tap_receipt={"key":key,"press":{"attempted":True,"status":"accepted"},
                                       "release_attempts":[{"attempted":True,"status":"accepted"}],
                                       "hold_ms":48.0}
        keys=MockKeys(source,clock)
        keys.pressed=lambda key: clock.now>=15 if key==keys.F9 else .25<=clock.now<.40
        logs=[]
        with TemporaryDirectory() as tmp,cap.Catalog(Path(tmp)/"captures") as cat:
            recorder=app.Recorder(cat,mode,"mock",log=logs.append)
            captured=[]
            original=recorder.record
            def record(ob,**kw):
                captured.append((ob.slot,ob.levels,cap.crop_digest(ob.parts)))
                # Read back the actual files and require the exact five crops.
                status,path=original(ob,**kw)
                if status=="saved":
                    self.assertEqual(cap.crop_digest(cap.read_parts(path)),captured[-1][2])
                return status,path
            recorder.record=record
            try:
                app.run_auto(source,self.detector,recorder,keys,mode=mode,count=count,
                             clock=clock,sleep=clock.sleep,log=logs.append)
            except Halt:
                pass
            return recorder.saved,recorder.duplicates,keys.taps,cat.progress["stop_reason"],captured,logs

    def test_down_one_no_common_static(self):
        self.assertFalse(any(all((n-o)%p<16 for o,p in SCHEDULES) for n in range(240)))
        r=self.execute("down",1)
        self.assertEqual(r[:4],(1,0,[],"count_limit"),r[:4])
        self.assertTrue(any("continuous evidence across all three" in x for x in r[-1]))

    def test_down_two_expected_row(self):
        r=self.execute("down",2)
        self.assertEqual(r[:4],(2,0,["DOWN"],"count_limit"),r[:4])
        self.assertNotEqual(r[4][0][1],r[4][1][1])
        op=[json.loads(x[5:]) for x in r[-1] if x.startswith("[OP] ")]
        self.assertEqual(sum(x["event"]=="request_result" for x in op),1)
        self.assertEqual(op[-1]["row_outcome"],"verified_one_row")

    def test_all_new_slot_has_own_evidence(self):
        r=self.execute("all",1)
        self.assertEqual(r[:4],(4,0,["RIGHT"]*3,"count_limit"),r[:4])
        self.assertEqual([item[0] for item in r[4]],[0,1,2,3])

    def test_lost_artist_before_save_never_input(self):
        r=self.execute("down",2,fail_phase="before")
        self.assertEqual(r[:3],(0,0,[]),r[:4])

    def test_lost_artist_after_save_preserves_one_and_no_key(self):
        r=self.execute("down",2,fail_phase="after")
        self.assertEqual(r[:3],(1,0,[]),r[:4])

    def test_common_art_and_same_levels_do_not_replace_titles(self):
        r=self.execute("down",2,fail_phase="common_art")
        self.assertEqual(r[:3],(0,0,[]),r[:4])

    def test_cached_previous_ready_frame_cannot_send(self):
        r=self.execute("down",2,fail_phase="stale_after")
        self.assertEqual(r[:3],(1,0,[]),r[:4])
        self.assertRegex(r[3],"stalled|stale")
