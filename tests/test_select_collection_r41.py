"""F8 acceptance and original-position confirmation are separate gates."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import ImageFilter

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame
from tests.test_select_collection_integration import FakeClock, Keys
from tests.test_select_collection_r35 import Source
from test_select_collection_r34 import strokes


def dual(offset=0, *, other=False):
    im = frame(0, 0)
    for seed, index, height in ((511, 0, 28), (899 if not other else 501, 2, 30)):
        file, (x,y,r,b) = cap.TITLE_BOXES[index]
        bx,by,*_ = cap.BOXES[file[:-4]]
        width = r-x
        strip = strokes(seed,width,height,long=True).filter(ImageFilter.GaussianBlur(.7))
        rendered = strip.crop((offset,0,offset+width,height))
        if rendered.size != (width,b-y):
            rendered = rendered.resize((width,b-y))
        im.paste(rendered, (bx+x,by+y))
    return im


def triple(offsets=(0,0,0), *, artist_seed=1273, right_short=False):
    im=frame(0,0)
    for i,seed in enumerate((771,artist_seed,2019)):
        file,(x,y,r,b)=cap.TITLE_BOXES[i]
        bx,by,*_=cap.BOXES[file[:-4]]
        width,height=r-x,b-y
        long=not (i==2 and right_short)
        strip=strokes(seed,width,height,long=long).filter(ImageFilter.GaussianBlur(.65))
        off=offsets[i]
        im.paste(strip.crop((off,0,off+width,height)),(bx+x,by+y))
    return im


class Driver(TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            p=Path(tmp); demo.calibration(p)
            cls.detector=cap.Detector(cap.load_calibration(p/"calibration.json"))
        cls.base, cls.moved, cls.more, cls.other = (dual(0),dual(7),dual(16),dual(7,other=True))

    def execute(self, choose, *, count=1, mode="down", press=(.90,1.15), f9=8.,
                focus_loss=None, start_held=False, held_until=1.15):
        clock=FakeClock()
        def scenario(t,s):
            im=choose(t, s, recorder)
            if im is None:
                return None
            return replace(s,image=im)
        source=Source(clock,self.base,scenario)
        class Sink(Keys):
            last_tap_receipt=None
            def tap(self, key):
                super().tap(key)
                # A mock API acceptance, distinct from request count.
                self.last_tap_receipt={"key":key,"press":{"attempted":True,"status":"accepted"},
                                       "release_attempts":[{"attempted":True,"status":"accepted"}],
                                       "hold_ms":48.0}
        keys=Sink(source,clock,focus_loss=focus_loss)
        keys.pressed=lambda key: clock.now >= f9 if key==keys.F9 else (
            (start_held and clock.now < held_until) or press[0] <= clock.now < press[1])
        logs=[]
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"captures") as cat:
            recorder=app.Recorder(cat,mode,"mock",log=logs.append)
            try: app.run_auto(source,self.detector,recorder,keys,mode=mode,count=count,
                              clock=clock,sleep=clock.sleep,log=logs.append)
            except Halt: pass
            return recorder.saved,recorder.duplicates,keys.taps,cat.progress["stop_reason"],clock.now,logs

    def test_single_f8_dual_marquee_waits_then_recovers(self):
        r=self.execute(lambda t,s,rec: self.moved if 1.05<=t<1.75 else self.base)
        self.assertEqual(r[:4],(1,0,[],"count_limit"),r[:5])
        self.assertGreaterEqual(r[4],2.35)
        self.assertEqual(sum("[ARMED]" in x for x in r[5]),1)
        self.assertEqual(sum("[READY]" in x for x in r[5]),1)

    def test_continuous_dual_motion_no_save_no_send(self):
        r=self.execute(lambda t,s,rec: self.base if t<1.05 else self.moved if s.sequence%2 else self.more,
                       count=2)
        self.assertEqual(r[:3],(0,0,[]))
        self.assertIn("initial",r[3])

    def test_same_art_and_artist_but_other_title_is_not_tracked(self):
        r=self.execute(lambda t,s,rec:self.other if t>=1.05 else self.base, count=2)
        self.assertEqual(r[:3],(0,0,[])); self.assertLess(r[4],1.5)

    def test_f8_on_unavailable_screen_is_not_reserved(self):
        r=self.execute(lambda t,s,rec:None if t<1.3 else self.base,
                       press=(.90,1.15),f9=2.7)
        self.assertEqual(r[:3],(0,0,[])); self.assertIn("F9",r[3])
        self.assertTrue(any("F8不受理" in x for x in r[5]))
        self.assertFalse(any("[ARMED]" in x for x in r[5]))

    def test_launch_held_f8_does_not_arm(self):
        r=self.execute(lambda t,s,rec:self.base,start_held=True,press=(0.,0.),f9=2.7)
        self.assertEqual(r[:3],(0,0,[])); self.assertFalse(any("[ARMED]" in x for x in r[5]))

    def test_two_moving_panes_cannot_authorize_first_all_arrow(self):
        r=self.execute(lambda t,s,rec:self.moved if rec.saved else self.base,mode="all")
        self.assertEqual(r[:3],(1,0,[])); self.assertIn("initial",r[3])

    def test_motion_with_focus_loss_stops_without_input(self):
        r=self.execute(lambda t,s,rec:self.moved if t>=1.05 else self.base,focus_loss=1.5,count=2)
        self.assertEqual(r[:3],(0,0,[])); self.assertIn("focus lost",r[3])

    def test_receipt_and_transition_are_linked_to_one_request(self):
        # Ordinary short title, no adjacent evidence; actual press is mock.
        r=self.execute(lambda t,s,rec:frame(1,0) if t>=2.2 else frame(0,0),count=2)
        import json
        op=[json.loads(x[5:]) for x in r[5] if x.startswith("[OP] ")]
        self.assertEqual(r[:3],(2,0,["DOWN"]),r[:5])
        self.assertEqual([x["event"] for x in op],["request_result","first_new_frame","transition"])
        self.assertEqual({x["id"] for x in op},{1})
        self.assertTrue(op[0]["api_receipt"]["press"]["attempted"])
        self.assertLess(op[0]["pre_send_frame"]["sequence"],op[1]["frame"]["sequence"])
        self.assertEqual(op[-1]["row_outcome"],"unverified")

    def test_accept_one_f8_even_before_old_ready_window(self):
        def choose(t,s,rec):
            return self.base if t<.25 or .40<=t<.90 else self.moved
        r=self.execute(choose,press=(.25,.35))
        self.assertEqual(r[:4],(1,0,[],"count_limit"),r[:5])
        self.assertEqual(sum("[ARMED]" in x for x in r[5]),1)
        self.assertGreaterEqual(r[4],1.50)

    def test_artist_alone_moves_then_recovers_with_short_right(self):
        a,b=triple(right_short=True),triple((0,12,0),right_short=True)
        r=self.execute(lambda t,s,rec:b if 1.05<=t<1.70 else a)
        self.assertEqual(r[:4],(1,0,[],"count_limit"),r[:5])
        self.assertGreaterEqual(r[4],2.30)

    def test_three_independent_panes_return_at_different_times(self):
        states={offsets:triple(offsets) for offsets in [(0,0,0),(10,6,14),(0,6,14),(0,0,14),(9,0,0)]}
        def choose(t,s,rec):
            if t<1.05:return states[(0,0,0)]
            if t<1.45:return states[(10,6,14)]
            if t<1.70:return states[(0,6,14)]
            if t<1.85:return states[(0,0,14)]
            if t<2.10:return states[(9,0,0)]
            return states[(0,0,0)]
        r=self.execute(choose)
        self.assertEqual(r[:4],(1,0,[],"count_limit"),r[:5])
        self.assertGreaterEqual(r[4],2.70)

    def test_never_simultaneously_at_original_position(self):
        a=triple()
        choices=[triple((9,0,0)),triple((0,8,0)),triple((0,0,12))]
        r=self.execute(lambda t,s,rec:a if t<1.05 else choices[(s.sequence//4)%3],count=2)
        self.assertEqual(r[:3],(0,0,[]),r[:5])
        self.assertIn("initial",r[3])

    def test_same_title_and_art_but_different_artist_stops(self):
        a,b=triple(),triple(artist_seed=9898)
        r=self.execute(lambda t,s,rec:b if t>=1.05 else a,count=2)
        self.assertEqual(r[:3],(0,0,[])); self.assertIn("artist",r[3])

    def test_saved_then_only_artist_moves_no_first_arrow(self):
        a,b=triple(),triple((0,9,0))
        for mode in ("down","all"):
            with self.subTest(mode=mode):
                r=self.execute(lambda t,s,rec:b if rec.saved else a,mode=mode,count=2)
                self.assertEqual(r[:3],(1,0,[]),r[:5])

    def test_original_mid_position_is_not_replaced_by_new_static_head(self):
        mid,head=triple((9,8,14)),triple()
        r=self.execute(lambda t,s,rec:head if t>=1.05 else mid,count=2)
        self.assertEqual(r[:3],(0,0,[])); self.assertIn("initial",r[3])
