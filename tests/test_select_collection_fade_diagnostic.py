"""Independent synthetic rounding gap, and diagnostic/ordinary safety parity."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
from PIL import Image

from tests.test_select_collection_departed_contour import contour_pair
from tests.test_select_collection_integration import FakeClock, Keys
from tests import test_select_collection_quality as quality
from tests.test_select_collection_quality import low
from tools import select_collection as app, select_collection_capture as cap
from tools.select_collection_route import Halt, Point, Route
from tools.select_collection_start import departed_glow_evidence, _departed_glow_fades
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH, DIGIT_HEIGHT


def rounding_triplet(slot):
    # A purely synthetic connected contour, then an intermediate amplitude
    # rounded to RGB integers. This is not derived from field assets.
    a, b = contour_pair(slot, 1, connected=True, supported=True)
    aa, bb = (np.asarray(p, dtype=np.int16) for p in (a, b))
    m = np.rint(bb + .3 * (aa-bb))
    assert np.all(bb <= m) and np.all(m <= aa)
    return a, Image.fromarray(m.astype(np.uint8)), b


def diagnostic(a, b, slot):
    return departed_glow_evidence(SimpleNamespace(parts={"levels": a}),
                                   SimpleNamespace(parts={"levels": b}), slot)


class FadeDiagnostic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quality.DetailRefinementTests.setUpClass()
        cls.fixture = quality.DetailRefinementTests()

    def test_rounding_gap_keeps_fixed_and_previous_evidence_separate(self):
        for slot in range(4):
            with self.subTest(slot=slot):
                a, m, b = rounding_triplet(slot)
                fixed, first_step, previous = (diagnostic(x, y, slot)
                                                for x, y in ((a,b), (a,m), (m,b)))
                self.assertTrue(fixed["monotonic"])
                self.assertTrue(first_step["fade_proof"])
                self.assertTrue(fixed["fade_proof"])
                self.assertFalse(previous["fade_proof"])
                self.assertTrue(previous["monotonic"])
                self.assertGreater(previous["crossings"], 0)
                self.assertGreater(previous["unsupported"], 0)
                bad = [col for col in previous["columns"] if col["unsupported_y"]]
                self.assertTrue(bad)
                for col in bad:
                    self.assertGreaterEqual(col["x"], DIGIT_X[slot])
                    self.assertLess(col["x"], DIGIT_X[slot]+2*DIGIT_WIDTH)
                    self.assertLess(col["first_zero_y"], min(col["unsupported_y"]))
                    for row in col["unsupported_y"]:
                        self.assertIn(row, col["crossing_y"])
                        self.assertIn(row, col["flow_missing_y"])
                self.assertEqual(previous["fade_proof"], _departed_glow_fades(m,b,slot))
                json.dumps(previous, allow_nan=False)

    def test_detached_and_nonmonotonic_are_not_silently_validated(self):
        for slot in range(4):
            with self.subTest(slot=slot):
                a,b = contour_pair(slot,3)
                result = diagnostic(a,b,slot)
                self.assertFalse(result["fade_proof"])
                self.assertTrue(result["monotonic"])
                self.assertGreater(result["unsupported"],0)
                self.assertFalse(result["digit_unchanged"])
                reverse = diagnostic(b,a,slot)
                self.assertFalse(reverse["monotonic"])
                self.assertFalse(reverse["fade_proof"])
                self.assertIsNone(reverse["columns"])
                self.assertGreater(reverse["brighter_pixels"],0)
                unchanged = diagnostic(a,a,slot)
                self.assertTrue(unchanged["raw_unchanged"])
                self.assertTrue(unchanged["digit_unchanged"])
                self.assertFalse(unchanged["fade_proof"])
                self.assertEqual(unchanged["columns"],[])
        self.assertEqual(diagnostic(Image.new("RGB",(1,1)),Image.new("RGB",(1,1)),0),
                         {"state":"unavailable"})

    def frames(self, *, fractionated=True):
        f = self.fixture
        a,m,b = rounding_triplet(0)
        left, top, *_ = cap.BOXES["levels"]
        x = DIGIT_X[0]
        box = (x,20-DIGIT_HEIGHT//5,x+2*DIGIT_WIDTH,20+DIGIT_HEIGHT)
        def paste(image, panel):
            image = image.copy()
            image.paste(panel.crop(box),(left+x,top+box[1]))
            return image
        source = f.image(0)
        first = paste(f.image(1,low(f.art)),a)
        middle = paste(f.image(1,low(f.art)),m)
        final = paste(f.image(1),b)
        return source, first, middle if fractionated else first, final

    def test_route_tokens_are_exact_and_rejection_unchanged(self):
        f = self.fixture
        source,first,middle,final = [f.detector.observe(im) for im in self.frames()]
        for diagnostic_enabled in (False,True):
            with self.subTest(diagnostic=diagnostic_enabled):
                route=Route("all",1)
                point=replace(Point.from_observation(source),row_stable=True)
                route.last=point;route.starts=[point];route.visited={0:point};route.waiting="RIGHT"
                route.before_arrow("RIGHT",source,generation=1,sequence=1,at=.10)
                ident=object()
                kw=dict(generation=1,after=.15,identity=ident,
                        diagnose_departed_glow=diagnostic_enabled)
                route.observe_arrival(first,sequence=2,at=.30,origin=True,**kw)
                self.assertTrue(route._arrow_witness.horizontal)
                route.observe_arrival(middle,sequence=3,at=.48,**kw)
                self.assertTrue(route._arrow_witness.quality_fade_seen)
                with self.assertRaisesRegex(Halt,"departed glow continuity lost"):
                    route.observe_arrival(final,sequence=4,at=.65,**kw)
                w=route._arrow_witness
                self.assertEqual(w.quality_state,"rejected")
                self.assertIsNone(w.quality_point)
                checks=w.quality_checks
                if diagnostic_enabled:
                    result=checks["departed_glow_comparisons"]
                    self.assertEqual(result["observed"],dict(sequence=4,at=.65))
                    self.assertEqual(result["first"]["sequence"],2)
                    self.assertEqual(result["previous"]["sequence"],3)
                    self.assertEqual(result["first"]["at"],.30)
                    self.assertEqual(result["previous"]["at"],.48)
                    self.assertTrue(result["first"]["comparison"]["fade_proof"])
                    self.assertFalse(result["previous"]["comparison"]["fade_proof"])
                    self.assertGreater(result["previous"]["comparison"]["unsupported"],0)
                else:
                    self.assertNotIn("departed_glow_comparisons",checks)

    def test_live_entry_point_logs_failure_without_new_input_or_capture(self):
        f=self.fixture
        source,first,middle,final=self.frames()
        for diagnostic_enabled in (False,True):
            with self.subTest(diagnostic=diagnostic_enabled):
                clock=FakeClock()
                sent=None
                logs=[]
                class Camera:
                    song=slot=0
                    def poll(self):
                        elapsed=clock.now-sent if sent is not None else -1
                        image=(source if elapsed<0 else first if elapsed<.18 else
                               middle if elapsed<.38 else final)
                        return app.Sample(image,1,round(clock.now*20),clock.now,sender_new=True)
                    def sleep(self,dt):
                        clock.sleep(max(dt,.05))
                camera=Camera()
                class K(Keys):
                    def tap(self,key):
                        nonlocal sent
                        super().tap(key)
                        sent=clock.now
                keys=K(camera,clock)
                keys.pressed=lambda key: (clock.now>7 or len(keys.taps)>1) if key==keys.F9 else .25<=clock.now<.40
                captures=[]
                with TemporaryDirectory() as tmp,cap.Catalog(Path(tmp)/"cap") as catalog:
                    recorder=app.Recorder(catalog,"all","mock",log=logs.append)
                    writer=recorder.record
                    def record(ob,**kw):
                        out=writer(ob,**kw)
                        if out[0]=="saved":
                            captures.append(cap.crop_digest(cap.read_parts(out[1])))
                        return out
                    recorder.record=record
                    try:
                        app.run_auto(camera,f.detector,recorder,keys,mode="all",count=2,
                                     clock=clock,sleep=camera.sleep,log=logs.append,
                                     diagnose_one=diagnostic_enabled)
                    except Halt:
                        pass
                    self.assertEqual((recorder.saved,keys.taps,captures),
                                     (1,["RIGHT"],[cap.crop_digest(cap.crops(source))]))
                    self.assertIn("departed glow continuity lost",catalog.progress["stop_reason"])
                end=next(row for row in (json.loads(log[7:]) for log in logs if log.startswith("[MOVE] "))
                         if row["event"]=="end")
                checks=end["quality"]["checks"]
                if diagnostic_enabled:
                    result=checks["departed_glow_comparisons"]
                    self.assertTrue(result["first"]["comparison"]["fade_proof"])
                    self.assertFalse(result["previous"]["comparison"]["fade_proof"])
                    self.assertEqual(result["observed"]["sequence"],end["last_observed"]["sequence"])
                    self.assertLess(result["first"]["sequence"],result["previous"]["sequence"])
                else:
                    self.assertNotIn("departed_glow_comparisons",checks)


if __name__=="__main__":
    unittest.main()
