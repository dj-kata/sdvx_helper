"""Veto readable source-echo contradictions independently of artwork light."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import ImageDraw

from tests import test_select_collection_continuous_driver as live
from tests import test_select_collection_r73_horizontal as intervals
from tests.select_collection_test_support import neighbor
from tools.select_collection_route import Halt


class PhotometricEcho(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        intervals.HorizontalIntervals.setUpClass()
        cls.detector = intervals.HorizontalIntervals.detector

    initial = intervals.HorizontalIntervals.initial
    arrive = intervals.HorizontalIntervals.arrive
    decide = intervals.HorizontalIntervals.decide

    def frame(self, slot, offset=0, *, offsets=None, light=0, poison=(),
              weak=()):
        offsets = offsets or (offset,)*3
        with patch.object(live, "phases", return_value=offsets):
            image = live.picture(0, slot, 0)
            other = live.picture(0, slot, 0, different_artist=True, different_title=True)
        for index, (file, box) in enumerate(live.cap.TITLE_BOXES):
            name = ("left_title","artist","right_title")[index]
            bx, by, *_ = live.cap.BOXES[file[:-4]]
            x0,y0,x1,y1 = box
            bounds = (bx+x0,by+y0,bx+x1,by+y1)
            if name in poison:
                image.paste(other.crop(bounds),bounds[:2])
            elif name in weak:
                # Enough visible ink for the ordinary song detector but too
                # little horizontal extent for the strict translation proof.
                image.paste((40,40,40),bounds)
                ImageDraw.Draw(image).rectangle((bounds[0]+20,bounds[1]+4,
                                                 bounds[0]+23,bounds[1]+24),
                                                fill=(245,245,245))
        if light:
            bx,by,*_ = live.cap.BOXES["jacket"]
            x0,y0,x1,y1 = live.cap.INNER
            bounds = (bx+x0,by+y0,bx+x1,by+y1)
            image.paste(image.crop(bounds).point(lambda v: min(v+light,255)),bounds[:2])
        return neighbor(image, live.picture(1,0,0),174)

    def observation(self,*args,**kwargs):
        ob = self.detector.observe(self.frame(*args,**kwargs))
        self.assertEqual(ob.kind,"song",ob.reason)
        return ob

    def test_unique_reverse_survives_artwork_light_and_first_evidence(self):
        route = self.initial()
        echo = self.observation(0,offsets=(249,205,257),light=11)
        dest = self.observation(1,275)
        self.assertFalse(route.last.sig.nontext_matches(echo.sig))
        self.assertTrue(route.last.sig.transition_song_matches(dest.sig))
        identity = self.arrive(route,[echo,dest])
        w = route._arrow_witness
        conflict = w.horizontal_intervals.echo_conflict
        self.assertEqual(conflict["failure"],"artist:reverse_movement")
        self.assertEqual(conflict["basis"],"unique_reverse")
        self.assertEqual(conflict["panes"]["artist"]["dx"],-11)
        self.assertFalse(conflict["nontext_match"])
        self.assertEqual(conflict["source_sequence"],10)
        self.assertEqual(conflict["destination_sequence"],11)
        self.assertEqual(w.horizontal_intervals.failure,"echo_nontext_changed")
        self.assertFalse(w.horizontal)
        with self.assertRaisesRegex(Halt,"horizontal source echo continuity lost: artist:reverse_movement"):
            self.decide(route,dest,identity)
        self.assertEqual(w.horizontal_intervals.echo_conflict,conflict)

    def test_artist_replacement_with_light_uses_two_independent_titles(self):
        route = self.initial()
        echo = self.observation(0,offsets=(248,253,246),light=11,poison=("artist",))
        dest = self.observation(1,270)
        identity = self.arrive(route,[echo,dest])
        conflict = route._arrow_witness.horizontal_intervals.echo_conflict
        self.assertEqual(conflict["pane"],"artist")
        self.assertEqual(conflict["basis"],"readable_with_other_panes")
        self.assertEqual(set(conflict["corroborating_panes"]),{"left_title","right_title"})
        with self.assertRaisesRegex(Halt,"horizontal source echo continuity lost: artist:"):
            self.decide(route,dest,identity)

    def test_reverse_with_other_unverified_panes_is_still_measured(self):
        for poisoned in (("left_title",),("left_title","right_title")):
            with self.subTest(poisoned=poisoned):
                route = self.initial()
                echo = self.observation(0,offsets=(250,203,258),light=11,poison=poisoned)
                dest = self.observation(1,270)
                identity = self.arrive(route,[echo,dest])
                conflict = route._arrow_witness.horizontal_intervals.echo_conflict
                self.assertEqual(conflict["failure"],"artist:reverse_movement")
                self.assertEqual(conflict["basis"],"unique_reverse")
                for name in poisoned:
                    self.assertIsNone(conflict["panes"][name]["dx"])
                with self.assertRaisesRegex(Halt,"artist:reverse_movement"):
                    self.decide(route,dest,identity)

    def test_weak_or_unobservable_panes_do_not_manufacture_a_veto(self):
        route = self.initial()
        echo = self.observation(0,247,light=11,weak=("artist",))
        dest = self.observation(1,270)
        identity = self.arrive(route,[echo,dest])
        chain = route._arrow_witness.horizontal_intervals
        self.assertIsNone(chain.echo_conflict)
        self.assertEqual(chain.failure_interval["panes"]["artist"]["status"],"unobservable")
        self.assertEqual(self.decide(route,dest,identity),(True,"RIGHT"))

    def test_nontext_mismatch_and_unsupported_unmatched_pane_are_not_a_veto(self):
        route = self.initial()
        echo = self.observation(0,247,light=11,poison=("artist",),weak=("left_title",))
        dest = self.observation(1,270)
        identity = self.arrive(route,[echo,dest])
        chain = route._arrow_witness.horizontal_intervals
        self.assertIsNone(chain.echo_conflict)
        self.assertIsNone(chain.failure_interval["panes"]["artist"]["dx"])
        self.assertEqual(chain.failure_interval["panes"]["left_title"]["status"],"unobservable")
        self.assertEqual(self.decide(route,dest,identity),(True,"RIGHT"))

    def test_clean_artwork_light_is_not_a_positive_chain_or_negative_veto(self):
        for phase in (273,327):
            with self.subTest(destination=phase):
                route = self.initial()
                echo,dest=self.observation(0,254,light=11),self.observation(1,phase)
                identity=self.arrive(route,[echo,dest])
                w=route._arrow_witness
                self.assertIsNone(w.horizontal_intervals.echo_conflict)
                self.assertFalse(w.horizontal_intervals.chained)
                self.assertEqual(w.horizontal_intervals.failure,"echo_nontext_changed")
                if phase==273:
                    self.assertEqual(self.decide(route,dest,identity),(True,"RIGHT"))
                else:
                    self.assertFalse(w.horizontal)
                    with self.assertRaises(Halt):
                        self.decide(route,dest,identity)

    def test_prior_positive_interval_and_later_light_preserve_comparison_origin(self):
        route = self.initial()
        echo1 = self.observation(0,244)
        echo2 = self.observation(0,offsets=(260,232,267),light=11)
        dest = self.observation(1,270)
        identity=self.arrive(route,[echo1,echo2,dest])
        conflict=route._arrow_witness.horizontal_intervals.echo_conflict
        self.assertEqual(conflict["source_sequence"],11)
        self.assertEqual(conflict["destination_sequence"],12)
        self.assertEqual(conflict["failure"],"artist:reverse_movement")
        with self.assertRaisesRegex(Halt,"artist:reverse_movement"):
            self.decide(route,dest,identity)

    def test_after_gap_or_deadline_only_negative_evidence_is_recorded(self):
        route = self.initial()
        gap = replace(self.observation(0,232), sig=None)
        echo = self.observation(0,245,light=11,poison=("artist",))
        dest = self.observation(1,270)
        identity=self.arrive(route,[gap,echo,dest])
        chain=route._arrow_witness.horizontal_intervals
        self.assertEqual(chain.failure,"unreadable_intermediate")
        self.assertEqual(chain.echo_conflict["source_sequence"],10)
        self.assertEqual(chain.echo_conflict["destination_sequence"],12)
        with self.assertRaisesRegex(Halt,"artist:"):
            self.decide(route,dest,identity)
        route = self.initial()
        echo = self.observation(0,offsets=(254,205,260),light=11)
        route.observe_arrival(echo,generation=1,sequence=15,at=1.46,after=1.01)
        chain=route._arrow_witness.horizontal_intervals
        self.assertEqual(chain.echo_conflict["basis"],"unique_reverse")
        self.assertEqual(chain.echo_conflict["destination_sequence"],15)
        self.assertIsNone(route._arrow_witness.first)
        route._next_titles_stationary=True
        route._next_adjacent_consistent=True
        route._next_row_stable=True
        with self.assertRaisesRegex(Halt,"artist:reverse_movement"):
            route.step(self.observation(1,216))

    def test_actual_auto_next_key_requires_no_readable_conflict(self):
        for mode in ("reverse","artist","clean"):
            with self.subTest(mode=mode):
                clock=live.FakeClock()
                owner=self

                class Source:
                    slot=song=0
                    folder=False
                    sent=None
                    start_offset=0

                    def poll(self):
                        now=clock.now
                        n=int(now*100)
                        kwargs={}
                        if self.sent is None:
                            dx,slot=n*2,0
                            self.start_offset=dx
                        elif self.slot==1 and now-self.sent<=.16:
                            dx,slot=self.start_offset+32,0
                            kwargs["light"]=11
                            if mode=="reverse":
                                kwargs["offsets"]=(dx,self.start_offset-11,dx+7)
                            elif mode=="artist":
                                kwargs["poison"]=("artist",)
                        else:
                            dx,slot=self.start_offset+62+4*(self.slot-1),self.slot
                        return live.app.Sample(owner.frame(slot,dx,**kwargs),1,n,now,sender_new=True)

                source=Source()

                class Keys(live.Keys):
                    def pressed(self,key):
                        return clock.now>9 if key==self.F9 else .25<=clock.now<.40

                    def tap(self,key):
                        super().tap(key)
                        source.sent=clock.now

                keys=Keys(source,clock)
                with TemporaryDirectory() as tmp, live.cap.Catalog(Path(tmp)/"captures") as catalog:
                    recorder=live.app.Recorder(catalog,"all","synthetic",log=lambda _:None)
                    try:
                        live.app.run_auto(source,self.detector,recorder,keys,mode="all",count=1,
                                          clock=clock,sleep=clock.sleep,log=lambda _:None)
                    except Halt:
                        pass
                    if mode=="clean":
                        self.assertEqual((recorder.saved,keys.taps),(4,["RIGHT"]*3))
                    else:
                        self.assertEqual((recorder.saved,keys.taps),(1,["RIGHT"]))
                        self.assertIn("horizontal source echo continuity lost: artist:",
                                      catalog.progress["stop_reason"])


if __name__ == "__main__":
    unittest.main()
