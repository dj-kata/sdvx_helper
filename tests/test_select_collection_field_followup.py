"""Fresh synthetic pictures and clocks; no field crops or calibration."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image

from tests import test_select_collection_quality as quality
from tests.test_select_collection_quality import low
from tests.test_select_collection_frame_glow import glow
from tests.select_collection_test_support import FakeClock, Keys
from tools import select_collection as app, select_collection_capture as cap
from tools.select_collection_route import Halt
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH, DIGIT_HEIGHT
from tools.select_collection_start import digit_failures


def old_glow(image, level, *, exterior=True, damaged=False):
    image = image.copy()
    left, top, *_ = cap.BOXES["levels"]
    x = DIGIT_X[0]
    box = (x, 20-DIGIT_HEIGHT//5, x+2*DIGIT_WIDTH, 20+DIGIT_HEIGHT)
    panel = glow(level, slot=0, exterior=exterior)
    # Only departed glyphs and the exterior band; not the selected tab.
    image.paste(panel.crop(box), (left+x, top+box[1]))
    if damaged:
        image.putpixel((left+x+18, top+37), (5, 6, 7))
    return image


class FieldFollowup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quality.DetailRefinementTests.setUpClass()
        cls.fixture = quality.DetailRefinementTests()

    def test_overlap_equivalent_to_exhaustive_reference(self):
        def old(a, b):
            def trim(mask):
                _, xs = np.nonzero(mask > 20)
                return mask[:, xs.min():xs.max()+1]
            a,b = trim(a),trim(b)
            n=min(a.shape[1],b.shape[1],40)
            if n<32 or cap._similar_text_position(a[:,:n],b[:,:n]):
                return True
            for shift in range(64-b.shape[1], a.shape[1]-63):
                left,right=max(shift,0),min(a.shape[1],shift+b.shape[1])
                x,y=a[:,left:right],b[:,left-shift:right-shift]
                if cap._ink(x) and cap._ink(y) and cap._similar_text_position(x,y):
                    return True
            return False
        rng=np.random.default_rng(293)
        for width in (65,97,204,408):
            for _ in range(12):
                a=rng.integers(0,256,(15,width),dtype=np.int16)
                a[:, :rng.integers(0,10)] = 0
                for b in (a, np.roll(a,17,axis=1), rng.integers(0,256,a.shape,dtype=np.int16),
                          np.clip(a.astype(np.int32)+12,0,255).astype(np.int16)):
                    self.assertEqual(cap._shared_title_extent(a,b),old(a,b))

    def test_continuation_rechecks_all_fresh_pixels_and_changed_panels(self):
        f=self.fixture
        source=f.image(0)
        detector=f.detector
        previous=detector.observe(source)
        for image, expected_skip in ((source, True),
             (f.image(0,low(f.art)),True), (f.image(1),False),
             (Image.new("RGB",source.size),False)):
            with self.subTest(expected_skip=expected_skip):
                previous=detector.observe(source)
                reference=cap.Detector(detector.calibration).observe(image)
                with patch.object(cap,"analyze_images",wraps=cap.analyze_images) as measured:
                    actual=detector.observe_continuation(image,previous)
                if expected_skip:
                    self.assertEqual(measured.call_count,0)
                self.assertEqual((actual.kind,actual.slot,actual.levels,actual.reason),
                                 (reference.kind,reference.slot,reference.levels,reference.reason))
                if actual.kind=="song":
                    self.assertEqual(actual.sig.exact_key,reference.sig.exact_key)
                    for name in ("adjacent_above","adjacent_below","adjacent_two_below"):
                        a,b=getattr(actual,name),getattr(reference,name)
                        self.assertEqual(a is None,b is None)
                        if a is not None:
                            np.testing.assert_array_equal(a.title,b.title)
                            np.testing.assert_array_equal(a.thumbnail,b.thumbnail)

    def drive(self, variant):
        f=self.fixture
        # Coarse art remains the same through fading; later independent
        # detail is identical to source and must settle on fresh frames.
        clock=FakeClock()
        source=f.image(0)
        coarse=old_glow(f.image(1,low(f.art)),36)
        faded=old_glow(f.image(1,low(f.art)),0)
        refined=old_glow(f.image(1),0)
        if variant=="damage":
            faded=old_glow(f.image(1,low(f.art)),0,damaged=True)
        if variant=="wrong_song":
            refined=f.image(1,seed=755)
        if variant=="changed_level":
            refined=f.image(2)
        if variant=="lost_neighbor":
            from tests.select_collection_test_support import neighbor
            refined=neighbor(refined,f.two,174)
        if variant=="no_detail":
            refined=faded
        if variant=="reverse_glow":
            refined=coarse
        sent=None
        logs=[]
        class Cam:
            song=slot=0
            def poll(self):
                elapsed=clock.now-sent if sent is not None else -1
                im=(source if elapsed<0 else coarse if elapsed<.18 else
                    faded if elapsed<.38 else refined)
                return app.Sample(im,1,round(clock.now*20),clock.now,sender_new=True)
            def sleep(self,dt): clock.sleep(max(dt,.05))
        camera=Cam()
        class K(Keys):
            def tap(self, key):
                nonlocal sent
                super().tap(key)
                sent=clock.now
        keys=K(camera,clock)
        keys.pressed=lambda key: clock.now>7 if key==keys.F9 else .25<=clock.now<.4
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"cap") as catalog:
            recorder=app.Recorder(catalog,"all","mock",log=logs.append)
            try:
                app.run_auto(camera,f.detector,recorder,keys,mode="all",count=2,
                             clock=clock,sleep=camera.sleep,log=logs.append,diagnose_one=True)
            except Halt:
                pass
            saved=recorder.saved
            reason=catalog.progress["stop_reason"]
        end=next(x for x in (json.loads(l[7:]) for l in logs if l.startswith("[MOVE] "))
                 if x["event"]=="end")
        return saved,keys.taps,reason,end

    def timed_down(self, *, provisional=False, arrival=.16, unknown=False, intermediate=None):
        from tests.test_select_collection_down_provisional import ProvisionalDown
        from tools.select_collection_route import Route
        from tools.select_collection_start import InitialSelection
        ProvisionalDown.setUpClass()
        fixture=ProvisionalDown()
        fixture.setUp()
        a, b, skip, mid, *_ = fixture.images
        # Keep independently matched upper art but make the old row title
        # unverified at its new phase. Late arrival may use only the
        # existing adjacent fallback, not the timely one-row link.
        from tests.select_collection_test_support import neighbor
        from tests.select_collection_test_support import strokes
        upper=a.copy()
        right=cap.BOXES["title_right"]
        upper.paste(strokes(91,408,30,long=True),(right[0],right[1]+5))
        b=neighbor(b,upper,-174)
        conflict=a.copy()
        conflict.paste(skip.crop(right),(right[0],right[1]+174))
        alternate=a.copy()
        xy=(600,870)
        alternate.putpixel(xy,tuple(v ^ 1 for v in alternate.getpixel(xy)))
        # The publication schedule is relative to the actual simulated key
        # press, NOT a synthetic retiming of the witness clock. OCR/guard
        # costs advance the consumer clock and can hide earlier frames.
        clock=FakeClock()
        logs=[]
        class Camera:
            folder=False
            sent=None
            last=None
            n=0
            def poll(self):
                clock.sleep(.016)
                self.n+=1
                at=clock()
                elapsed=at-self.sent if self.sent is not None else -1
                im=(a if self.n%2 else alternate)
                if elapsed>=arrival:
                    im=mid if provisional else b
                elif elapsed>=0 and unknown:
                    im=Image.new("RGB",a.size)
                elif elapsed>=0 and intermediate=="skip":
                    im=skip
                elif elapsed>=0 and intermediate=="conflict":
                    im=conflict
                self.last=app.Sample(im,1,round(at*1000000),at,sender_new=True)
                return self.last
        camera=Camera()
        class Sink(Keys):
            press=None
            def pressed(self,key):
                return clock()>9 if key==self.F9 else .25<=clock()<.4
            def tap(self,key):
                self.taps.append(key)
                self.press=clock()-camera.last.at
                camera.sent=clock()
                clock.sleep(.012)
        keys=Sink(camera,clock)
        full_ocr=cap.analyze_images
        original_observe=InitialSelection.observe
        original_witness=Route.before_arrow
        def cost_ocr(*args,**kwargs):
            if recorder.saved==1:
                clock.sleep(.105)
            return full_ocr(*args,**kwargs)
        def cost_verify(*args,**kwargs):
            if recorder.saved==1 and camera.sent is None:
                clock.sleep(.060)
            return original_observe(*args,**kwargs)
        def cost_witness(*args,**kwargs):
            clock.sleep(.060)
            return original_witness(*args,**kwargs)
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"cap") as catalog:
            recorder=app.Recorder(catalog,"down","mock",log=logs.append)
            with patch.object(cap,"analyze_images",side_effect=cost_ocr), \
                 patch.object(InitialSelection,"observe",cost_verify), \
                 patch.object(Route,"before_arrow",cost_witness):
                try:
                    app.run_auto(camera,fixture.detector,recorder,keys,mode="down",count=2,
                                 clock=clock,sleep=clock.sleep,log=logs.append,diagnose_one=True)
                except Halt:
                    pass
            saved=recorder.saved
            reason=catalog.progress["stop_reason"]
        end=next(x for x in (json.loads(l[7:]) for l in logs if l.startswith("[MOVE] "))
                 if x["event"]=="end")
        ops=[json.loads(l[5:]) for l in logs if l.startswith("[OP] ")]
        row=next((x["row_outcome"] for x in ops if x["event"]=="transition"),None)
        polls=[json.loads(l[12:]) for l in logs if l.startswith("[MOVE_POLL] ")]
        return saved,keys.taps,reason,row,round(keys.press*1000),end,polls

    def test_processing_clock_timely_evidence_never_moves_deadline(self):
        result=self.timed_down()
        self.assertEqual(result[:4],(2,["DOWN"],"count_limit","verified_one_row"),result[:5])
        self.assertLessEqual(result[5]["first_valid"]["ms"],400)
        self.assertLess(result[4],200)
        self.assertTrue(any(p.get("panel_ocr_reused") for p in result[6]))
        result=self.timed_down(provisional=True,arrival=.10,unknown=True)
        self.assertEqual(result[:2],(1,["DOWN"]),result[:5])
        self.assertIsNone(result[5]["first_valid"])
        self.assertEqual(result[3],"unverified")
        self.assertLessEqual(result[5]["down_provisional"]["ms"],400)

    def test_fixed_publication_clock_does_not_reinterpret_late_field_arrival(self):
        from tests.test_select_collection_down_provisional import ProvisionalDown
        from tests.test_select_collection_field_polling import DownPolling
        # Fixed publication schedule: independent right-list art supports
        # one row, but the old text is unverified. Expired D1 must remain
        # adjacent_matched even with a zero-cost consumer.
        DownPolling.setUpClass()
        d1=DownPolling().drive(.516,processing=0)
        self.assertEqual(d1[:4],(2,["DOWN"],"count_limit","adjacent_matched"))
        self.assertGreaterEqual(d1[4],516)
        # Fixed timestamp inputs, not an invented intermediate field image.
        ProvisionalDown.setUpClass()
        f=ProvisionalDown(); f.setUp()
        route=f.route()
        f.offer(route,cap.Observation("unknown","synthetic unreadable"),2,.313)
        with self.assertRaisesRegex(Halt,"arrival expired"):
            f.offer(route,f.mid,3,.422)
        self.assertFalse(route._arrow_witness.arrived)
        self.assertIsNone(route._arrow_witness.first)
        self.assertEqual(route._arrow_witness.down_provisional["ms"],422)

    def test_cost_reduction_does_not_skip_intermediate_conflicts(self):
        for kind in ("skip","conflict"):
            with self.subTest(kind=kind):
                result=self.timed_down(intermediate=kind)
                self.assertEqual(result[:2],(1,["DOWN"]),result[:5])

    def test_continuation_does_not_trust_mutated_or_checkpoint_reference(self):
        f=self.fixture
        source=f.image(0)
        detector=f.detector
        original=detector.observe(source)
        # A mutation of the prior returned image cannot establish panel
        # provenance by object identity. A checkpoint is not a full seed.
        original.parts["levels"].putpixel((7,7),(2,3,4))
        with patch.object(cap,"analyze_images",wraps=cap.analyze_images) as measured:
            observed=detector.observe_continuation(source,original)
        self.assertEqual(measured.call_count,1)
        checkpoint=detector.observe_checkpoint(source,observed)
        with patch.object(cap,"analyze_images",wraps=cap.analyze_images) as measured:
            detector.observe_continuation(source,checkpoint)
        self.assertEqual(measured.call_count,1)

    def test_missing_identity_is_not_a_failed_detail_comparison(self):
        from tools.select_collection_route import Point, Route
        f=self.fixture
        saved=f.detector.observe(f.image(0))
        coarse=f.detector.observe(f.image(1,low(f.art)))
        final=f.detector.observe(f.image(1))
        from tools.select_collection_quality import detail_refinement, center
        self.assertTrue(detail_refinement(center(coarse),center(final)))
        # No source/endpoint artist proof; art restoration cannot compensate.
        foreign=np.roll(saved.sig.titles[1],100,axis=1)
        bad=replace(saved,sig=replace(saved.sig,titles=(saved.sig.titles[0],foreign,saved.sig.titles[2])))
        route=Route("all",1)
        p=replace(Point.from_observation(bad),row_stable=True)
        route.last=p;route.starts=[p];route.visited={0:p};route.waiting="RIGHT"
        route.before_arrow("RIGHT",bad,generation=1,sequence=1,at=.10)
        ident=object()
        route.observe_arrival(coarse,generation=1,sequence=2,at=.32,after=.15,identity=ident,origin=True)
        self.assertFalse(route._arrow_witness.horizontal)
        with self.assertRaisesRegex(Halt,"prerequisite unverified"):
            route.observe_arrival(final,generation=1,sequence=3,at=.50,after=.15,identity=ident)
        checks=route._arrow_witness.quality_checks
        self.assertTrue(checks["current_origin"])
        self.assertFalse(checks["endpoint_first"])
        self.assertIsNone(checks["endpoint_current"])
        self.assertIsNone(checks["refinement"])
        self.assertEqual(route._arrow_witness.quality_state,"rejected")

    def test_old_slot_glow_relaxes_no_ordinary_comparator(self):
        f=self.fixture
        a=f.detector.observe(old_glow(f.image(1,low(f.art)),36))
        b=f.detector.observe(old_glow(f.image(1,low(f.art)),0))
        self.assertEqual((a.kind,b.kind,a.slot,b.slot),("song","song",1,1))
        self.assertTrue(digit_failures(a,b))
        self.assertFalse(digit_failures(a,b,fading_slot=0))
        self.assertTrue(digit_failures(b,a,fading_slot=0))
        self.assertTrue(digit_failures(a,b,fading_slot=2))

    def test_fade_then_independent_refinement_saves_only_after_stability(self):
        result=self.drive("refined")
        self.assertEqual(result[:3],(2,["RIGHT"],"single_operation_complete"),result[:3])
        self.assertEqual(result[3]["quality"]["state"],"refined")
        self.assertTrue(result[3]["quality"]["checks"]["refinement"]["directional_detail"])

    def test_coarse_or_contradictory_arrivals_do_not_save(self):
        for variant in ("damage","wrong_song","changed_level","lost_neighbor","no_detail","reverse_glow"):
            with self.subTest(variant=variant):
                result=self.drive(variant)
                self.assertEqual(result[:2],(1,["RIGHT"]),result[:3])

if __name__=="__main__":
    unittest.main()
