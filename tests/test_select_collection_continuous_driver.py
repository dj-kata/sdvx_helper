"""End-to-end selection collection for independently scrolling synthetic panes.

The three schedules never have a common stationary frame. Every stored chart
uses the original five crops from one Detector observation, with mock keys.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame
from tests import select_collection_test_support as shared
from tests.select_collection_test_support import (
    FakeClock, IndependentDetector, Keys, SCHEDULES, SPEEDS, generated_calibration, neighbor, text,
)


# Keep this module's knobs as the point patched by older tests and private
# fixtures. The shared pure renderer receives the actual current callbacks.
def phases(n):
    return shared.phases(n, schedules=SCHEDULES, speeds=SPEEDS)


def picture(song, slot, n, *, different_artist=False, different_title=False, include_rows=True):
    return shared.picture(song, slot, n, different_artist=different_artist,
                          different_title=different_title, include_rows=include_rows,
                          phase_fn=phases, frame_fn=frame, text_fn=text)


class ContinuousCollector(unittest.TestCase):
    detector = IndependentDetector()

    @classmethod
    def setUpClass(cls):
        cls._generated_calibration = generated_calibration()

    def test_shared_fixtures_preserve_phase_overrides_and_detector_isolation(self):
        # Old fixtures patch module-level phase functions / speeds. A mere
        # re-export would leave them patching a now-unused variable.
        original = picture(0, 0, 30).tobytes()
        with patch(__name__ + ".SPEEDS", (11, 9, 13)):
            self.assertNotEqual(picture(0, 0, 30).tobytes(), original)
        with patch(__name__ + ".phases", return_value=(0, 0, 0)):
            self.assertEqual(picture(0, 0, 30).tobytes(), picture(0, 0, 0).tobytes())
        first, second = type(self)(), type(self)()
        detector = first.detector
        detector.last = 90
        detector.calibration["digits"].clear()
        self.assertIs(first.detector, detector)
        self.assertIsNot(second.detector, detector)
        self.assertIsNone(second.detector.last)
        self.assertEqual(set(second.detector.calibration["digits"]), set(range(10)))
        self.assertIsNot(type(self).detector, type(self).detector)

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
                app.run_auto(source,type(self).detector,recorder,keys,mode=mode,count=count,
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
