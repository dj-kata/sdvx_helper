"""Only consecutive readable echoes supply new negative history after loss."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests import test_select_collection_continuous_driver as live
from tests import test_select_collection_r81_photometric_echo as r81
from tools.select_collection_route import Halt


class ConsecutiveEchoVeto(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r81.PhotometricEcho.setUpClass()
        cls.detector = r81.PhotometricEcho.detector

    frame = r81.PhotometricEcho.frame
    observation = r81.PhotometricEcho.observation
    initial = r81.PhotometricEcho.initial
    arrive = r81.PhotometricEcho.arrive
    decide = r81.PhotometricEcho.decide

    @staticmethod
    def feed(route, ob, seq, at, *, generation=1, identity=None, origin=False):
        route.observe_arrival(ob,generation=generation,sequence=seq,at=at,
                              after=1.01,identity=identity,origin=origin)

    def test_two_echoes_forward_from_source_but_relative_reverse(self):
        route=self.initial()
        first=self.observation(0,254,light=11)
        second=self.observation(0,offsets=(271,239,274))
        dest=self.observation(1,278)
        self.feed(route,first,11,1.10)
        chain=route._arrow_witness.horizontal_intervals
        self.assertEqual(chain.failure,"echo_nontext_changed")
        failure_interval=chain.failure_interval
        positive_state=(chain.previous,chain.token,chain.rows,chain.echoes)
        self.feed(route,second,12,1.17)
        conflict=chain.echo_conflict
        self.assertEqual(conflict["comparison"],"previous_source_echo")
        self.assertEqual(conflict["source_sequence"],11)
        self.assertEqual(conflict["source_at"],1.10)
        self.assertEqual(conflict["destination_sequence"],12)
        self.assertEqual(conflict["destination_at"],1.17)
        self.assertEqual(conflict["pane"],"artist")
        self.assertEqual(conflict["panes"]["artist"]["dx"],-15)
        self.assertEqual(conflict["failure"],"artist:reverse_movement")
        identity=object()
        self.feed(route,dest,13,1.25,identity=identity,origin=True)
        self.assertEqual((chain.previous,chain.token,chain.rows,chain.echoes),positive_state)
        self.assertIs(chain.failure_interval,failure_interval)
        self.assertFalse(chain.chained)
        with self.assertRaisesRegex(Halt,"artist:reverse_movement"):
            self.decide(route,dest,identity)
        self.assertIs(chain.echo_conflict,conflict)

    def test_three_echoes_use_immediate_previous_after_light_recovers(self):
        route=self.initial()
        first=self.observation(0,246,light=11)
        second=self.observation(0,259)
        third=self.observation(0,offsets=(276,249,273))
        dest=self.observation(1,282)
        identity=self.arrive(route,[first,second,third,dest])
        chain=route._arrow_witness.horizontal_intervals
        self.assertEqual(chain.failure_interval["destination_sequence"],11)
        conflict=chain.echo_conflict
        self.assertEqual((conflict["source_sequence"],conflict["destination_sequence"]),(12,13))
        self.assertEqual(conflict["panes"]["artist"]["dx"],-10)
        self.assertTrue(conflict["nontext_match"])
        with self.assertRaisesRegex(Halt,"artist:reverse_movement"):
            self.decide(route,dest,identity)

    def test_forward_clean_controls_cannot_revive_the_chain(self):
        for phase in (281,328):
            with self.subTest(phase=phase):
                route=self.initial()
                first=self.observation(0,245,light=11)
                second=self.observation(0,262)
                third=self.observation(0,270)
                dest=self.observation(1,phase)
                identity=self.arrive(route,[first,second,third,dest])
                chain=route._arrow_witness.horizontal_intervals
                self.assertEqual(chain.failure,"echo_nontext_changed")
                self.assertIsNone(chain.echo_conflict)
                self.assertFalse(chain.chained)
                self.assertEqual(chain.token,(11,1.10))
                if phase==281:
                    self.assertEqual(self.decide(route,dest,identity),(True,"RIGHT"))
                else:
                    with self.assertRaises(Halt):
                        self.decide(route,dest,identity)

    def test_unreadable_interruption_clears_adjacent_but_not_direct_veto(self):
        for absolute in (False,True):
            with self.subTest(absolute=absolute):
                route=self.initial()
                first=self.observation(0,254,light=11)
                last=self.observation(0,offsets=(267,206 if absolute else 239,267))
                self.feed(route,first,11,1.10)
                self.feed(route,replace(first,sig=None),12,1.16)
                chain=route._arrow_witness.horizontal_intervals
                self.assertIsNone(chain.echo_previous)
                self.feed(route,last,13,1.23)
                if absolute:
                    self.assertEqual(chain.echo_conflict["comparison"],"pre_key")
                    self.assertEqual(chain.echo_conflict["source_sequence"],10)
                else:
                    self.assertIsNone(chain.echo_conflict)

    def test_other_slot_and_mismatched_geometry_end_negative_history(self):
        for gap_kind in ("slot","geometry"):
            with self.subTest(gap_kind=gap_kind):
                route=self.initial()
                first=self.observation(0,254,light=11)
                last=self.observation(0,offsets=(267,239,267))
                self.feed(route,first,11,1.10)
                gap=(self.observation(1,260) if gap_kind=="slot"
                     else replace(first,geometry=("changed",)))
                self.feed(route,gap,12,1.16)
                chain=route._arrow_witness.horizontal_intervals
                self.assertIsNone(chain.echo_previous)
                self.feed(route,last,13,1.23)
                self.assertIsNone(chain.echo_conflict)
                self.assertFalse(chain.chained)

    def test_acquisition_gap_uses_existing_freshness_bound(self):
        for delta in (.34,.36):
            with self.subTest(delta=delta):
                route=self.initial()
                first=self.observation(0,254,light=11)
                last=self.observation(0,offsets=(267,239,267))
                self.feed(route,first,11,1.10)
                self.feed(route,last,12,1.10+delta)
                chain=route._arrow_witness.horizontal_intervals
                self.assertTrue(route._arrow_witness.arrived)
                self.assertIsNone(route._arrow_witness.first)
                if delta<.35:
                    self.assertEqual(chain.echo_conflict["source_sequence"],11)
                else:
                    self.assertIsNone(chain.echo_conflict)

    def test_same_token_is_ignored_but_regression_clears_history(self):
        for event in ("duplicate","pre_key","generation","regression"):
            with self.subTest(event=event):
                route=self.initial()
                first=self.observation(0,254,light=11)
                last=self.observation(0,offsets=(267,239,267))
                self.feed(route,first,11,1.10)
                chain=route._arrow_witness.horizontal_intervals
                if event=="duplicate":
                    self.feed(route,first,11,1.10)
                    self.assertEqual(chain.echo_token,(11,1.10))
                elif event=="pre_key":
                    self.feed(route,self.observation(0,216),10,1.)
                    self.assertIsNone(chain.echo_previous)
                elif event=="generation":
                    with self.assertRaisesRegex(Halt,"generation"):
                        self.feed(route,last,12,1.16,generation=2)
                    self.assertIsNone(chain.echo_previous)
                else:
                    with self.assertRaisesRegex(Halt,"regressed"):
                        self.feed(route,last,12,1.09)
                    self.assertIsNone(chain.echo_previous)
                self.feed(route,last,13,1.23)
                if event=="duplicate":
                    self.assertEqual(chain.echo_conflict["source_sequence"],11)
                else:
                    self.assertIsNone(chain.echo_conflict)

    def test_light_restoration_with_unsupported_adjacent_pane_is_not_a_veto(self):
        route=self.initial()
        first=self.observation(0,247,light=11,poison=("artist",),weak=("left_title",))
        second=self.observation(0,259)
        dest=self.observation(1,274)
        identity=self.arrive(route,[first,second,dest])
        chain=route._arrow_witness.horizontal_intervals
        self.assertIsNone(chain.echo_conflict)
        self.assertEqual(chain.failure,"echo_nontext_changed")
        self.assertEqual(self.decide(route,dest,identity),(True,"RIGHT"))

    def test_actual_auto_entry_stops_before_second_arrow_only_on_reverse(self):
        for scenario in ("forward","reverse","unconfirmed","stale","cached"):
            with self.subTest(scenario=scenario):
                reverse=scenario!="forward"
                clock=live.FakeClock()
                owner=self

                class Source:
                    slot=song=0
                    folder=False
                    sent=None
                    start_offset=0
                    previous=None
                    injected=False

                    def poll(self):
                        now=clock.now
                        n=int(now*100)
                        kwargs={}
                        if self.sent is None:
                            dx,slot=n*2,0
                            self.start_offset=dx
                        elif self.slot==1 and now-self.sent<=.27:
                            dt=now-self.sent
                            slot=0
                            if dt<=.09:
                                dx=self.start_offset+24
                                kwargs["light"]=11
                            elif dt<=.18:
                                dx=self.start_offset+40
                            else:
                                dx=self.start_offset+51
                                if reverse:
                                    kwargs["offsets"]=(dx,self.start_offset+29,dx+4)
                                if dt<=.225 and scenario=="cached":
                                    self.injected=True
                                    return replace(self.previous,sender_new=False)
                                if dt<=.225 and scenario=="unconfirmed":
                                    self.injected=True
                                    return live.app.Sample(owner.frame(slot,dx,**kwargs),1,n,now,sender_new=False)
                                if dt<=.225 and scenario=="stale":
                                    self.injected=True
                                    return live.app.Sample(owner.frame(slot,dx,**kwargs),1,n,now-.4,sender_new=True)
                        else:
                            dx,slot=self.start_offset+62+4*(self.slot-1),self.slot
                        self.previous=live.app.Sample(owner.frame(slot,dx,**kwargs),1,n,now,sender_new=True)
                        return self.previous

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
                    if scenario in ("unconfirmed","stale","cached"):
                        self.assertTrue(source.injected)
                    if scenario in ("reverse","cached"):
                        self.assertEqual((recorder.saved,keys.taps),(1,["RIGHT"]))
                        self.assertIn("artist:reverse_movement",catalog.progress["stop_reason"])
                    else:
                        self.assertEqual((recorder.saved,keys.taps),(4,["RIGHT"]*3))


if __name__ == "__main__":
    unittest.main()
