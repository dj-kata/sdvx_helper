"""Operation-local detail refinement, generated artwork and virtual keys only."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import random
import unittest

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_quality import detail_refinement
from tools.select_collection_route import Halt, Point, Route
from tests.select_collection_test_support import FakeClock, Keys
from tests.select_collection_test_support import neighbor
from tests.test_select_collection_r47 import chart


def artwork(seed):
    """Independent geometric image, with local structure at several scales."""
    rng = random.Random(seed)
    im = Image.new("RGB",(344,344),(40,70,120))
    draw = ImageDraw.Draw(im)
    for _ in range(150):
        x,y = rng.randrange(344),rng.randrange(344)
        rgb = tuple(rng.randrange(30,240) for _ in range(3))
        draw.rectangle((x,y,x+rng.randrange(3,35),y+rng.randrange(3,40)),
                       fill=rgb,outline=(245,245,245),width=2)
    return im


def low(im, size=114, filter=Image.Resampling.BOX):
    return im.resize((size,size),filter).resize(im.size,Image.Resampling.BILINEAR)


def with_center(im, art):
    out = im.copy()
    x,y,*_ = cap.BOXES["jacket"]
    l,t,*_ = cap._RECAPTURE_CENTER
    out.paste(art,(x+l,y+t))
    out.paste(out.crop((116,263,424,450)).resize((146,88)),(578,884))
    return out


class DetailRefinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            path=Path(tmp);demo.calibration(path)
            cls.detector=cap.Detector(cap.load_calibration(path/"calibration.json"))
        cls.art=artwork(123)
        cls.upper=chart(1,0,228)
        cls.lower=chart(0,0,887)
        cls.two=chart(1,0,947)

    def image(self,slot,art=None,badge_blur=None,seed=137):
        im=with_center(chart(0,slot,seed),self.art if art is None else art)
        if badge_blur is not None:
            box=cap.BOXES["difficulty"]
            im.paste(im.crop(box).filter(ImageFilter.GaussianBlur(badge_blur)),box)
        return neighbor(neighbor(neighbor(im,self.upper,-174),self.lower,174),self.two,348)

    def test_directional_comparator_varies_scale_and_filter(self):
        for n,method in ((86,Image.Resampling.BILINEAR),
                         (114,Image.Resampling.BOX),
                         (172,Image.Resampling.BICUBIC),
                         (240,Image.Resampling.BOX)):
            with self.subTest(n=n,method=method):
                coarse=low(self.art,n,method)
                self.assertTrue(detail_refinement(coarse,self.art))
                self.assertFalse(detail_refinement(self.art,coarse))
        self.assertTrue(detail_refinement(self.art.filter(ImageFilter.GaussianBlur(1)),self.art))

    def test_no_arbitrary_similarity_or_new_detail(self):
        a=self.art
        pixel=a.copy();pixel.putpixel((50,50),(1,2,3))
        added=a.copy();ImageDraw.Draw(added).rectangle((90,90,160,180),fill=(250,3,10))
        missing=a.copy();ImageDraw.Draw(missing).rectangle((70,90,170,180),fill=(40,70,120))
        noise=np.asarray(a,dtype=np.int16)+np.random.default_rng(1).integers(-20,21,(344,344,3))
        for b in (a,pixel,added,missing,artwork(321),Image.fromarray(np.clip(noise,0,255).astype(np.uint8))):
            with self.subTest(b=b.size):
                self.assertFalse(detail_refinement(a,b))

    def drive(self,kind,*,delay=.35,diagnose_one=True):
        clock=FakeClock()
        source=self.image(0)
        refined=self.image(1)
        coarse=self.image(1,low(self.art))
        if kind=="distinct_refinement":
            distinct=artwork(631)
            refined=self.image(1,distinct)
            coarse=self.image(1,low(distinct),badge_blur=.5)
            delay=.25
        if kind=="smooth_distinct":
            refined=self.image(1,artwork(579).filter(ImageFilter.GaussianBlur(6)))
            coarse=refined
        if kind=="final_only":
            coarse=refined
        if kind=="post_change":
            # Refine then mutate the now-confirmed high-detail basis before a
            # possible subsequent input. Never mint a new quality epoch.
            delay=.20
        if kind=="one_pixel":
            refined=coarse.copy()
            x,y,*_=cap.BOXES["jacket"]
            refined.putpixel((x+90,y+90),(2,3,4))
        if kind=="wrong_song":
            refined=self.image(1,seed=755)
        if kind=="lost_neighbor":
            refined=neighbor(refined,self.two,174)
        if kind=="wrong_level":
            # Different recognized full level list and selection.
            refined=self.image(2)
        if kind=="unrelated_art":
            refined=self.image(1,artwork(321))
        started=None
        saved_changed=False
        class Camera:
            song=slot=0
            def poll(self):
                if started is None:
                    image=source
                elif kind=="coarse_only" or clock.now-started<delay:
                    image=coarse
                elif (kind=="post_change" and clock.now-started>delay+.35
                      or kind=="post_saved_change" and saved_changed):
                    image=refined.copy();x,y,*_=cap.BOXES["jacket"]
                    image.putpixel((x+90,y+90),(1,2,3))
                else:
                    image=refined
                return app.Sample(image,1,round(clock.now*20),clock.now,sender_new=True)
            def sleep(self,dt):
                clock.sleep(max(dt,.05))
        cam=Camera()
        class K(Keys):
            def tap(self,key):
                nonlocal started
                super().tap(key)
                started=clock.now
        keys=K(cam,clock)
        keys.pressed=lambda key: clock.now>7 if key==keys.F9 else .25<=clock.now<.40
        logs=[];captures=[]
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"captures") as cat:
            rec=app.Recorder(cat,"all","mock",log=logs.append)
            original=rec.record
            def record(ob,**kw):
                nonlocal saved_changed
                r=original(ob,**kw)
                if r[0]=="saved":
                    parts=cap.read_parts(r[1])
                    self.assertEqual(cap.crop_digest(parts),cap.crop_digest(ob.parts))
                    captures.append(cap.crop_digest(parts))
                    if len(captures)==2 and kind=="post_saved_change":
                        saved_changed=True
                return r
            rec.record=record
            try:
                app.run_auto(cam,self.detector,rec,keys,mode="all",count=2,
                            clock=clock,sleep=cam.sleep,log=logs.append,
                            diagnose_one=diagnose_one)
            except Halt:
                pass
            frames=[json.loads(l[7:]) for l in logs if l.startswith("[MOVE] ")]
            end=next((f for f in frames if f["event"]=="end"),None)
            return rec.saved,keys.taps,cat.progress["stop_reason"],captures,end,cap.crop_digest(cap.crops(refined))

    def test_hold_coarse_even_when_long_stationary(self):
        r=self.drive("coarse_only")
        self.assertEqual(r[:2],(1,["RIGHT"]),r[:3])
        self.assertEqual(r[4]["quality"]["state"],"pending")

    def test_refined_exact_frame_only_and_fresh_window(self):
        for delay in (.20,.45,1.10):
            with self.subTest(delay=delay):
                r=self.drive("refined",delay=delay)
                self.assertEqual(r[:2],(2,["RIGHT"]),r[:3])
                self.assertEqual(r[3][-1],r[5])
                q=r[4]["quality"]
                self.assertEqual(q["state"],"refined")
                self.assertGreaterEqual(q["ready_at"]-q["refined_candidate"]["at"],.60-1e-8)
                self.assertLess(q["first_arrival"]["at"],q["refined_candidate"]["at"])

    def test_valid_stable_final_and_smooth_distinct_art(self):
        for kind in ("final_only","smooth_distinct"):
            with self.subTest(kind=kind):
                r=self.drive(kind)
                self.assertEqual(r[:2],(2,["RIGHT"]),r[:3])
                self.assertEqual(r[3][-1],r[5])
                self.assertEqual(r[4]["quality"]["state"],"ordinary")

    def test_distinct_art_can_refine_with_independent_badge(self):
        r=self.drive("distinct_refinement")
        self.assertEqual(r[:2],(2,["RIGHT"]),r[:3])
        self.assertEqual(r[3][-1],r[5])
        self.assertEqual(r[4]["quality"]["state"],"refined")

    def test_bad_replacement_or_context_cannot_reset(self):
        for kind in ("one_pixel","wrong_song","lost_neighbor","wrong_level","unrelated_art","post_change"):
            with self.subTest(kind=kind):
                r=self.drive(kind)
                self.assertEqual(r[:2],(1,["RIGHT"]),r[:3])

    def test_late_unrelated_art_never_saves_or_advances(self):
        # Both panes show the same coarse placeholder past the normal settle
        # window. Also exercise All without the single-operation key limit.
        source = cap.crop_digest(cap.crops(self.image(0)))
        for single in (True, False):
            with self.subTest(diagnose_one=single):
                saved, taps, reason, captures, end, _ = self.drive(
                    "unrelated_art", delay=1.10, diagnose_one=single)
                self.assertEqual((saved, taps, captures), (1, ["RIGHT"], [source]))
                self.assertIn("refinement not proven", reason)
                self.assertEqual(end["quality"]["state"], "rejected")
                self.assertEqual(end["quality"]["reason"], "refinement_not_proven")

    def test_refinement_after_durable_save_cannot_rebase_or_send(self):
        r=self.drive("post_saved_change",diagnose_one=False)
        self.assertEqual(r[:2],(2,["RIGHT"]),r[:3])
        self.assertIn("stationary arrival proof lost",r[2])
        self.assertEqual(r[3][-1],r[5])

    def test_direct_endpoint_and_pre_send_are_independent(self):
        # Simulate a previously validated pre-send observation with a
        # different marquee phase, not a new song identity. Explicit route
        # boundary mirrors the independently checked pre-send API.
        saved=self.detector.observe(self.image(0))
        coarse=self.detector.observe(self.image(1,low(self.art)))
        final=self.detector.observe(self.image(1))
        shift=np.roll(saved.sig.titles[1],100,axis=1)
        pre=replace(saved,sig=replace(saved.sig,titles=(saved.sig.titles[0],shift,saved.sig.titles[2])))
        self.assertTrue(saved.sig.same_song(coarse.sig))
        self.assertFalse(pre.sig.transition_song_matches(coarse.sig))
        route=Route("all",1)
        point=replace(Point.from_observation(saved),row_stable=True)
        route.last=point;route.starts=[point];route.visited={0:point};route.waiting="RIGHT"
        route.last_checked_frame=(1,.05)
        route.before_arrow("RIGHT",pre,generation=1,sequence=2,at=.10)
        ident=object()
        route.observe_arrival(coarse,generation=1,sequence=3,at=.30,after=.15,identity=ident,origin=True)
        w=route._arrow_witness
        self.assertFalse(w.horizontal)
        self.assertEqual(w.quality_state,"pending")
        self.assertEqual(route.observe_arrival(final,generation=1,sequence=4,at=.48,after=.15,identity=ident),
                         "quality_refined")
        for seq,t in ((5,.70),(6,.94),(7,1.10)):
            route.observe_arrival(final,generation=1,sequence=seq,at=t,after=.15,identity=ident)
        route._next_titles_stationary=True
        route._next_row_stable=True
        route._next_above_consistent=True
        route._next_adjacent_consistent=True
        self.assertEqual(route.step(final,candidate_identity=ident),(True,"RIGHT"))
        self.assertTrue(w.decision["direct"])
        self.assertFalse(w.decision["bridge"])

    def quality_route(self):
        saved=self.detector.observe(self.image(0))
        route=Route("all",1)
        point=replace(Point.from_observation(saved),row_stable=True)
        route.last=point;route.starts=[point];route.visited={0:point};route.waiting="RIGHT"
        route.last_checked_frame=(1,.05)
        route.before_arrow("RIGHT",saved,generation=1,sequence=2,at=.10)
        return route,saved

    def test_late_coarse_is_quality_veto_never_link(self):
        coarse=self.detector.observe(self.image(1,low(self.art)))
        for milliseconds in (399,401,406,425):
            with self.subTest(milliseconds=milliseconds):
                route,source=self.quality_route()
                ident=object()
                t=.10+milliseconds/1000
                route.observe_arrival(source,generation=1,sequence=3,at=.272,after=.15)
                route.observe_arrival(coarse,generation=1,sequence=4,at=t,after=.15,
                                      identity=ident,origin=True)
                w=route._arrow_witness
                self.assertEqual(w.quality_state,"pending")
                self.assertEqual(w.quality_arrival_time,(4,t))
                self.assertEqual(w.quality_reason,"coarse_relative_to_pre_send")
                if milliseconds > 400:
                    self.assertIsNone(w.first)
                    self.assertIsNone(w.identity)
                    self.assertEqual(w.link_reason,"arrival_expired")
                    with self.assertRaisesRegex(Halt,"quality"):
                        route.observe_arrival(coarse,generation=1,sequence=5,at=t+.16,
                                              after=.15,identity=ident)
                    self.assertEqual(w.link_reason,"arrival_expired")
                    self.assertEqual(w.quality_arrival_time,(4,t))
                with self.assertRaisesRegex(Halt,"quality"):
                    route.step(coarse,candidate_identity=ident)

    def test_source_echo_expiry_does_not_skip_first_actual_destination(self):
        for coarse in (True,False):
            with self.subTest(coarse=coarse):
                route,source=self.quality_route()
                # Already expired when a readable original-slot echo arrives.
                route.observe_arrival(source,generation=1,sequence=3,at=.52,after=.15)
                w=route._arrow_witness
                self.assertEqual(w.link_reason,"arrival_expired")
                self.assertIsNone(w.quality_arrival_time)
                dest=self.detector.observe(self.image(1,low(self.art) if coarse else self.art))
                ident=object()
                route.observe_arrival(dest,generation=1,sequence=4,at=.65,after=.15,
                                      identity=ident,origin=True)
                self.assertEqual(w.quality_arrival_time,(4,.65))
                self.assertIsNone(w.first)
                self.assertIsNone(w.identity)
                self.assertEqual(w.link_reason,"arrival_expired")
                if coarse:
                    self.assertEqual(w.quality_state,"pending")
                    with self.assertRaisesRegex(Halt,"quality"):
                        route.step(dest,candidate_identity=ident)
                else:
                    self.assertEqual(w.quality_state,"ordinary")
                    # Independent direct same-song still valid; no new link.
                    self.assertEqual(route.step(dest,candidate_identity=ident),(True,"RIGHT"))
                    self.assertTrue(w.decision["direct"])
                    self.assertFalse(w.decision["bridge"])

    def test_late_coarse_refinement_cannot_create_new_arrival_proof(self):
        route,source=self.quality_route()
        coarse=self.detector.observe(self.image(1,low(self.art)))
        fine=self.detector.observe(self.image(1))
        ident=object()
        route.observe_arrival(source,generation=1,sequence=3,at=.272,after=.15)
        route.observe_arrival(coarse,generation=1,sequence=4,at=.525,after=.15,
                              identity=ident,origin=True)
        with self.assertRaisesRegex(Halt,"refinement not proven"):
            route.observe_arrival(fine,generation=1,sequence=5,at=.685,after=.15,
                                  identity=ident)
        w=route._arrow_witness
        self.assertEqual(w.quality_state,"rejected")
        self.assertEqual(w.quality_arrival_time,(4,.525))
        self.assertIsNone(w.quality_refined_time)
        self.assertIsNone(w.identity)
        self.assertEqual(w.link_reason,"arrival_expired")

    def test_final_coarse_veto_after_ordinary_late_arrival(self):
        route,source=self.quality_route()
        fine=self.detector.observe(self.image(1))
        coarse=self.detector.observe(self.image(1,low(self.art)))
        ident=object()
        route.observe_arrival(source,generation=1,sequence=3,at=.272,after=.15)
        route.observe_arrival(fine,generation=1,sequence=4,at=.525,after=.15,
                              identity=ident,origin=True)
        self.assertEqual(route._arrow_witness.quality_state,"ordinary")
        route.observe_arrival(coarse,generation=1,sequence=5,at=.685,after=.15,
                              identity=ident)
        with self.assertRaisesRegex(Halt,"coarse save candidate"):
            route.step(coarse,candidate_identity=ident)
        self.assertEqual(route._arrow_witness.link_reason,"arrival_expired")
        self.assertEqual(route._arrow_witness.quality_reason,"coarse_save_candidate")
