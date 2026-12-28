"""Synthetic contour changes during horizontal departure (no field assets)."""
import unittest
import numpy as np
from PIL import Image

from tests.test_select_collection_frame_glow import glow
from tools.select_collection_start import _departed_glow_fades
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH


def contour_pair(slot=0, width=3, *, connected=False, supported=False):
    bright, dim = (np.array(glow(level, slot=slot)) for level in (36, 0))
    # Generate a grayscale anti-aliased fringe along a lower horizontal
    # synthetic stroke, from its actual rendered outline.
    left = DIGIT_X[slot]
    glyph = dim[20:, left:left+2*DIGIT_WIDTH].min(axis=2)
    edge = (glyph[:-1] >= 223) & (glyph[1:] <= 155)
    row, col = np.argwhere(edge)[-width-2]
    x, y = left+int(col), 20+int(row)
    bright[y, x:x+width] = 206
    dim[y, x:x+width] = 196
    if connected:
        # Simulate an exterior-connected weak tail in the same columns.
        # Use a small delta to keep the established pulse scale unchanged.
        for i in range(x, x+width):
            base = dim[20:y, i].astype(int)
            dim[20:y, i] = base = np.where(base < 198, np.minimum(base,140), np.minimum(base,245))
            bright[20:y, i] = base+1
    if supported:
        # One-column case; a stable (non-crossing) neighbor has its own
        # band-connected illumination with comparable amplitude at the fringe.
        base = dim[20:y+1, x-1].astype(int)
        dim[20:y+1, x-1] = base = np.where(base < 198, np.minimum(base,140), np.minimum(base,245))
        bright[20:y+1, x-1] = base+10
    return Image.fromarray(bright), Image.fromarray(dim)


class DepartedContour(unittest.TestCase):
    def test_detached_binary_change_not_a_fade(self):
        for slot in range(4):
            for width in (1, 3):
                with self.subTest(slot=slot,width=width):
                    self.assertFalse(_departed_glow_fades(*contour_pair(slot,width),slot))

    def test_real_fade_controls(self):
        for slot in range(4):
            for level in (2,12,36,72):
                self.assertTrue(_departed_glow_fades(glow(level,slot),glow(slot=slot),slot))

    def test_tail_requires_both_connected_path_and_stable_neighbor(self):
        for slot in range(4):
            for connected,supported in ((True,False),(False,True),(True,True)):
                with self.subTest(slot=slot,connected=connected,supported=supported):
                    pair = contour_pair(slot,1,connected=connected,supported=supported)
                    self.assertEqual(_departed_glow_fades(*pair,slot),connected and supported)

    def test_departed_contour_does_not_authorize_refinement_or_next_input(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tests.test_select_collection_quality import DetailRefinementTests, low
        from tests.test_select_collection_integration import FakeClock, Keys
        from tools import select_collection as app, select_collection_capture as cap
        from tools.select_collection_route import Halt
        DetailRefinementTests.setUpClass()
        f = DetailRefinementTests()

        def paste_pair(image, panel):
            left, top, *_ = cap.BOXES["levels"]
            x = DIGIT_X[0]
            box = (x,15,x+2*DIGIT_WIDTH,70)
            image = image.copy()
            image.paste(panel.crop(box),(left+x,top+15))
            return image

        for diagnostic in (True,False):
            for simultaneous in (True,False):
                with self.subTest(diagnostic=diagnostic,simultaneous=simultaneous):
                    bright, dim = contour_pair(0,3)
                    source = f.image(0)
                    coarse = paste_pair(f.image(1,low(f.art)),bright)
                    faded = paste_pair(f.image(1,low(f.art)),dim)
                    refined = paste_pair(f.image(1),dim)
                    for image in (coarse,faded,refined):
                        ob = f.detector.observe(image)
                        self.assertEqual((ob.kind,ob.slot,ob.levels),
                                         ("song",1,f.detector.observe(source).levels))
                    clock = FakeClock()
                    sent = None
                    class Camera:
                        song=slot=0
                        def poll(self):
                            since = clock.now-sent if sent is not None else -1
                            image = (source if since<0 else coarse if since<.18 else
                                     faded if not simultaneous and since<.38 else refined)
                            return app.Sample(image,1,round(clock.now*20),clock.now,sender_new=True)
                        def sleep(self,dt):
                            clock.sleep(max(dt,.05))
                    cam=Camera()
                    class K(Keys):
                        def tap(self,key):
                            nonlocal sent
                            super().tap(key)
                            sent=clock.now
                    keys=K(cam,clock)
                    keys.pressed=lambda key: (clock.now>7 or len(keys.taps)>1) if key==keys.F9 else .25<=clock.now<.40
                    with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"capture") as catalog:
                        rec=app.Recorder(catalog,"all","mock",log=lambda *_:None)
                        captures=[]
                        writer=rec.record
                        def record(ob,**kw):
                            out=writer(ob,**kw)
                            if out[0]=="saved":
                                captures.append(cap.crop_digest(cap.read_parts(out[1])))
                            return out
                        rec.record=record
                        try:
                            app.run_auto(cam,f.detector,rec,keys,mode="all",count=2,
                                         clock=clock,sleep=cam.sleep,log=lambda *_:None,diagnose_one=diagnostic)
                        except Halt:
                            pass
                        self.assertEqual((rec.saved,keys.taps,captures),
                                         (1,["RIGHT"],[cap.crop_digest(cap.crops(source))]))
