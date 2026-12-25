"""Synthetic tests of pinned first-capture and first-arrow position evidence."""
from dataclasses import replace
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame
from tools.select_collection_start import _position_shift
from tests.test_select_collection_r35 import Source, FakeClock, Keys


def smooth_pane():
    """Irregular synthetic glyphs with short blank margins at either end."""
    rng = Random(73914)
    im = Image.new("RGB", (380, 28), (24, 24, 24))
    draw = ImageDraw.Draw(im)
    for x in range(8, 365, 11):
        top = rng.randrange(3, 8)
        bottom = rng.randrange(19, 25)
        draw.rectangle((x, top, x+rng.randrange(2, 5), bottom), fill=(220, 220, 220))
        if rng.randrange(2):
            draw.rectangle((x, top+2, x+7, top+6), fill=(244, 244, 244))
    return im.filter(ImageFilter.GaussianBlur(.85))


def show(pane, offset=0):
    render = Image.new("RGB", pane.size, (24, 24, 24))
    render.paste(pane, (offset, 0))
    image = frame(0, 0)
    x, y, _, _ = cap.BOXES["title"]
    image.paste(render, (x+2,y+3))
    return image


class PinnedStart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.detector = cap.Detector(cap.load_calibration(root/"calibration.json"))
        pane = smooth_pane()
        cls.initial, cls.left, cls.right = (show(pane, offset) for offset in (0,-1,1))
        cls.next_song = frame(1,0)

    def run_case(self, choose, count=1):
        clock = FakeClock()
        def scenario(t, sample):
            image = self.next_song if keys.taps else choose(t, sample, recorder)
            return replace(sample, image=image)
        source = Source(clock, self.initial, scenario)
        keys = Keys(source, clock)
        messages = []
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"capture") as cat:
            recorder = app.Recorder(cat,"down","mock",log=messages.append)
            try:
                app.run_auto(source,self.detector,recorder,keys,mode="down",count=count,
                             clock=clock,sleep=clock.sleep,log=messages.append)
            except Halt:
                pass
            return recorder.saved,recorder.duplicates,keys.taps,cat.progress["stop_reason"],clock.now

    def test_margin_does_not_hide_unique_near_shift(self):
        a,b,c = (self.detector.observe(im) for im in (self.initial,self.left,self.right))
        for ob in (b,c):
            self.assertTrue(a.stable_with(ob))
            self.assertFalse(cap._clipped_edges(a.sig.titles[0]))
            self.assertEqual(_position_shift(a.sig.titles[0],ob.sig.titles[0]),"unique")

    def test_continuous_alternation_cannot_save_or_send_first_down(self):
        for moved in (self.left,self.right):
            with self.subTest(direction=moved is self.left):
                result = self.run_case(lambda t,s,r: moved if t>=1.05 and s.sequence%2 else self.initial,2)
                self.assertEqual(result[:3],(0,0,[]),result)
                self.assertIn("timeout",result[3])

    def test_persistent_offset_cannot_become_new_reference(self):
        result = self.run_case(lambda t,s,r: self.right if t>=1.05 else self.initial)
        self.assertEqual(result[:3],(0,0,[]),result)
        self.assertIn("timeout",result[3])

    def test_recovery_requires_original_position_and_new_stability(self):
        result = self.run_case(lambda t,s,r: self.left if 1.05<=t<1.8 else self.initial)
        self.assertEqual(result[:4],(1,0,[],"count_limit"),result)
        self.assertGreaterEqual(result[4],2.4)

    def test_motion_after_durable_first_save_blocks_arrow(self):
        result = self.run_case(lambda t,s,r: self.left if r.saved else self.initial,2)
        self.assertEqual(result[:3],(1,0,[]),result)
        self.assertIn("no arrow",result[3])

    def test_first_key_final_new_frame_cannot_hide_motion(self):
        # A source with extra distinct acquisitions at the two pre-send
        # probes (same virtual time). Change only the last one.
        clock = FakeClock()
        class Probed(Source):
            n = 0
            seen_at = None
            polls_at = 0
            def poll(self):
                self.n += 1
                self.polls_at = self.polls_at+1 if self.seen_at == clock.now else 1
                self.seen_at = clock.now
                sample = super().poll()
                return replace(sample,sequence=self.n)
        def scenario(t,s):
            if recorder.saved and source.polls_at>=3:
                return replace(s,image=self.right)
            return s
        source = Probed(clock,self.initial,scenario)
        keys = Keys(source,clock)
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"capture") as cat:
            recorder = app.Recorder(cat,"down","mock",log=lambda _:None)
            with self.assertRaisesRegex(Halt,"initial reference moved at final verification"):
                app.run_auto(source,self.detector,recorder,keys,mode="down",count=2,
                             clock=clock,sleep=clock.sleep,log=lambda _:None)
            self.assertEqual((recorder.saved,recorder.duplicates,keys.taps),(1,0,[]))

    def test_weak_stationary_photometry_not_movement(self):
        baseline = self.detector.observe(self.initial)
        altered = self.initial.copy()
        x,y,_,_ = cap.BOXES["title"]
        crop = np.asarray(altered.crop((x+2,y+3,x+382,y+31)),dtype=np.int16)
        brighter = np.clip(crop+2,0,255).astype(np.uint8)
        altered.paste(Image.fromarray(brighter),(x+2,y+3))
        ob = self.detector.observe(altered)
        self.assertIsNone(_position_shift(baseline.sig.titles[0],ob.sig.titles[0]))
        result = self.run_case(lambda t,s,r: altered if t>=1.05 and s.sequence%2 else self.initial)
        self.assertEqual(result[:4],(1,0,[],"count_limit"),result)

    def test_repeated_ink_not_unique_and_tiny_overlap_not_motion(self):
        a = np.tile(np.array([[110,110,0,0,0,0,0,0]],dtype=np.int16),(14,48))
        b = np.roll(a,1,axis=1)
        self.assertEqual(_position_shift(a,b),"ambiguous")
        self.assertIsNone(_position_shift(a,a.copy()))
        weak = a+2
        self.assertIsNone(_position_shift(a,weak))
        x = np.zeros((14,378),dtype=np.int16)
        x[3:11,25:32]=120
        y = np.roll(x,55,axis=1)
        self.assertNotEqual(_position_shift(x,y),"unique")


if __name__ == "__main__":
    unittest.main()
