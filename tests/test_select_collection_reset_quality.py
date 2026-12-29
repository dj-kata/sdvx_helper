"""Generated independent panes and crops; no field images or calibration."""
from dataclasses import replace
import unittest

import numpy as np
from PIL import Image

from tests import test_select_collection_quality as quality
from tests.test_select_collection_frame_glow import glow
from tests.test_select_collection_marquee import text
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH
from tools.select_collection_route import Point, Route, Halt
from tools.select_collection_capture import (
    BOXES, TITLE_BOXES, crop_digest, Signature,
)


class ResetQuality(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quality.DetailRefinementTests.setUpClass()
        cls.factory = quality.DetailRefinementTests()
        cls.periods = (text(842, 467, 47), text(290, 510, 58))

    def picture(self, slot, phases, *, coarse=False, fade=0):
        f = self.factory
        im = f.image(slot, quality.low(f.art) if coarse else f.art)
        # Each title has its own independently generated period and movement.
        for index, phase, period in zip((0, 2), phases, self.periods):
            name, (x,y,r,b) = TITLE_BOXES[index]
            bx,by,*_ = BOXES[name[:-4]]
            strip = np.take(period, np.arange(phase, phase+r-x), axis=1, mode="wrap")
            raw = Image.fromarray(np.clip(strip+70,0,255).astype("uint8")).convert("RGB")
            im.paste(raw.resize((r-x,b-y), Image.Resampling.NEAREST), (bx+x,by+y))
        if slot == 1:
            left,top,*_ = BOXES["levels"]
            x = DIGIT_X[0]
            im.paste(glow(fade,0).crop((x,15,x+2*DIGIT_WIDTH,70)),(left+x,top+15))
        return im

    def ob(self, *args, **kwargs):
        result = self.factory.detector.observe(self.picture(*args, **kwargs))
        self.assertEqual(result.kind, "song")
        return result

    def setUp(self):
        self.saved = self.ob(0,(44,61))
        self.source = self.ob(0,(253,305))
        self.echo = self.ob(0,(295,353))
        self.coarse = self.ob(1,(0,0),coarse=True,fade=36)
        self.final = self.ob(1,(0,0))
        self.mid = self.ob(1,(0,0),coarse=True,fade=18)
        self.identity = object()
        self.route = Route("all", 1)
        route = self.route
        route.last = replace(Point.from_observation(self.saved),
                             tracking_identity=object(), row_stable=True)
        route.starts = [route.last]
        route.visited = {0:route.last}
        route.waiting = "RIGHT"
        route.last_checked_frame = (2,.50)
        route.before_arrow("RIGHT",self.source,generation=1,sequence=5,at=1.)
        self.w = route._arrow_witness
        self.w.confirmed_time = (2,.50)

    def feed(self, ob, seq, at, *, origin=False, generation=1, identity=None,
             diagnostics=False):
        return self.route.observe_arrival(ob,generation=generation,sequence=seq,
                                          at=at,after=1.04,
                                          identity=self.identity if identity is None else identity,
                                          origin=origin, diagnose_departed_glow=diagnostics)

    def arrived(self, *, first=None, diagnostics=False):
        self.feed(self.echo,6,1.12)
        self.feed(self.coarse if first is None else first,7,1.28,origin=True,
                  diagnostics=diagnostics)

    def stabilize(self):
        for seq,t in ((9,1.70),(10,1.91),(11,2.14)):
            self.feed(self.final,seq,t)
        self.route._next_titles_stationary = True
        self.route._next_row_stable = True
        self.route._next_above_consistent = True
        self.route._next_adjacent_consistent = True
        return self.route.step(self.final,candidate_identity=self.identity)

    def changed_pane(self, ob, index, left, right):
        # Alter real generated pixels, then recompute the actual signature.
        parts = dict(ob.parts)
        name,(x,y,r,b) = TITLE_BOXES[index]
        key = name[:-4]
        image = parts[key].copy()
        image.paste((28,28,28),(x+left,y,x+right,b))
        parts[key] = image
        return replace(ob, parts=parts, sig=replace(Signature.make(parts),row=ob.sig.row))

    def test_refinement_keeps_direct_route_and_real_final_crop(self):
        for diagnose in (False,True):
            with self.subTest(diagnose=diagnose):
                self.setUp()
                self.arrived(diagnostics=diagnose)
                self.assertTrue(self.w.reset_quality_support)
                self.assertFalse(self.w.horizontal)
                self.assertFalse(self.w.horizontal_intervals.chained)
                self.assertIsNotNone(self.w.horizontal_intervals.failure)
                self.assertEqual(self.feed(self.final,8,1.53,diagnostics=diagnose),
                                 "quality_refined")
                self.assertEqual(self.w.quality_checks["refinement_path"],"direct_reset")
                self.assertEqual(self.w.static_frames,1)
                self.assertEqual(self.w.quality_point.sig.exact_key,crop_digest(self.final.parts))
                self.assertEqual(self.stabilize(),(True,"RIGHT"))
                self.assertTrue(self.w.decision["direct"])
                self.assertFalse(self.w.decision["bridge"])
                self.assertIs(self.route.last.static_arrival_identity,self.identity)
                self.assertFalse(self.route._lineage_complete)

    def test_newly_exposed_prefix_is_not_a_partial_match(self):
        # The saved crop still aligns with most of the destination, but an
        # independently changed prefix in only one title lacks reset proof.
        for index in (0,2):
            with self.subTest(index=index):
                self.setUp()
                first = self.changed_pane(self.coarse,index,12,29)
                self.arrived(first=first)
                self.assertFalse(self.w.reset_quality_support)
                with self.assertRaises(Halt):
                    self.feed(self.final,8,1.53)
                self.assertEqual(self.route.last.slot,0)

    def test_common_prefix_and_same_art_do_not_cover_changed_suffix(self):
        for index in (0,2):
            with self.subTest(index=index):
                self.setUp()
                pane_width=TITLE_BOXES[index][1][2]-TITLE_BOXES[index][1][0]
                first=self.changed_pane(self.coarse,index,pane_width-10,pane_width-8)
                # The coarse legacy comparison allows this shared-prefix
                # case, but the strict reset crop coverage must reject it.
                self.assertTrue(self.saved.sig.same_song(first.sig))
                self.arrived(first=first)
                self.assertFalse(self.w.reset_quality_support)
                with self.assertRaises(Halt):
                    self.feed(self.final,8,1.53)

    def test_readable_echo_art_change_cannot_be_redeemed(self):
        ob=self.echo
        parts=dict(ob.parts)
        art=parts["jacket"].copy()
        from tools.select_collection_capture import _RECAPTURE_CENTER
        x,y,*_=_RECAPTURE_CENTER
        value=art.getpixel((x+20,y+20))
        art.putpixel((x+20,y+20),tuple(255-v for v in value))
        parts["jacket"]=art
        changed=replace(ob,parts=parts,sig=replace(Signature.make(parts),row=ob.sig.row))
        self.feed(changed,6,1.12)
        self.feed(self.coarse,7,1.28,origin=True)
        self.assertFalse(self.w.reset_quality_support)
        with self.assertRaises(Halt):
            self.feed(self.final,8,1.53)

    def test_newly_exposed_echo_glyphs_cannot_be_redeemed(self):
        for index in (0,2):
            with self.subTest(index=index):
                self.setUp()
                width = TITLE_BOXES[index][1][2]-TITLE_BOXES[index][1][0]
                self.feed(self.changed_pane(self.echo,index,width-26,width-8),6,1.12)
                self.feed(self.coarse,7,1.28,origin=True)
                self.assertFalse(self.w.reset_quality_support)
                with self.assertRaises(Halt):
                    self.feed(self.final,8,1.53)

    def test_missing_early_evidence_and_row_conflict_never_permit_fade(self):
        for scenario in ("no_echo","missing","broken","lost_row","conflict_row",
                         "reversed","late","wrong_identity","no_confirmed","no_track"):
            with self.subTest(scenario=scenario):
                self.setUp()
                def attempt():
                    if scenario == "no_confirmed":
                        self.w.confirmed_time = None
                    if scenario == "no_track":
                        self.w.source = replace(self.w.source,tracking_identity=None)
                    if scenario == "missing":
                        self.feed(replace(self.echo,sig=None),6,1.08)
                    if scenario != "no_echo":
                        self.feed(self.echo,7,1.12)
                    if scenario == "broken":
                        self.route.break_horizontal_echo_history()
                    if scenario == "reversed":
                        self.feed(self.source,8,1.20)
                    ob = self.coarse
                    if scenario == "lost_row":
                        ob=replace(ob,adjacent_above=None)
                    if scenario == "conflict_row":
                        ob=replace(ob,adjacent_above=ob.adjacent_below)
                    self.feed(ob,9,1.41 if scenario=="late" else 1.28,origin=True)
                    self.feed(self.final,10,1.58,identity=object() if scenario=="wrong_identity" else None)
                    return self.route.step(self.final,candidate_identity=self.identity)
                with self.assertRaises(Halt):
                    attempt()
                self.assertIsNone(self.w.quality_point)
                self.assertEqual(self.route.last.slot,0)

    def test_first_and_previous_fade_evidence_required(self):
        self.arrived()
        self.feed(self.mid,8,1.43)
        self.assertTrue(self.w.reset_quality_fade_seen)
        # Returning to the original brightness is not a monotonic fade.
        with self.assertRaisesRegex(Halt,"direct reset fade"):
            self.feed(self.coarse,9,1.58)
        self.assertEqual(self.w.quality_state,"rejected")

    def test_refined_candidate_must_still_stabilize(self):
        for scenario in ("text","row","gap","old_light"):
            with self.subTest(scenario=scenario):
                self.setUp()
                self.arrived()
                self.feed(self.final,8,1.53)
                mutated = (self.changed_pane(self.final,0,35,58) if scenario=="text" else
                           replace(self.final,adjacent_below=None) if scenario=="row" else
                           self.ob(1,(0,0),fade=12) if scenario=="old_light" else self.final)
                self.feed(mutated,9,1.98 if scenario=="gap" else 1.70)
                self.assertIsNotNone(self.w.static_failure)
                with self.assertRaises(Halt):
                    self.route.step(self.final,candidate_identity=self.identity)

    def test_generation_time_regression_stops(self):
        self.feed(self.echo,6,1.12)
        with self.assertRaises(Halt):
            self.feed(self.coarse,7,1.11,origin=True)
        self.setUp()
        with self.assertRaises(Halt):
            self.feed(self.echo,6,1.12,generation=2)

    def test_distinct_title_even_with_same_art_is_not_a_reset(self):
        # Independent title with identical artwork and same level list.
        self.periods=(text(903,467,47),text(187,510,58))
        different=self.ob(1,(0,0),coarse=True,fade=36)
        self.arrived(first=different)
        self.assertFalse(self.w.reset_quality_support)
        with self.assertRaises(Halt):
            self.feed(self.final,8,1.53)

if __name__=="__main__":
    unittest.main()
