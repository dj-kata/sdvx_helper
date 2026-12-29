"""Fresh edge witnesses and historical chart continuity, with generated inputs."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as driver
from tests.select_collection_test_support import scene
from tests.select_collection_test_support import neighbor
from tools.select_collection_route import Halt, Point, Route
from tests.test_select_collection_tracked_route import Track


class TransitionContinuity(TestCase):
    @classmethod
    def setUpClass(cls):
        driver.ContinuousCollector.setUpClass()
        cls.sim = driver.ContinuousCollector()

    def observe(self,image):
        result=self.sim.detector.observe(image)
        self.assertEqual(result.kind,"song",result.reason)
        return result

    def test_generated_round_trip_at_independent_phase(self):
        phases=driver.phases
        with patch.object(driver,"phases",lambda n:phases(n+30)):
            r=self.sim.execute("all",2)
        self.assertEqual(r[:4],(7,0,["RIGHT"]*3+["LEFT"]*3+["DOWN"]+["RIGHT"]*2,
                               "count_limit"),r[:4])
        self.assertEqual([x[0] for x in r[4]],[0,1,2,3,0,1,2])

    def test_fast_three_pane_slot_sequence(self):
        # Different preset from the external review; no threshold tuning.
        with patch.object(driver,"SPEEDS",(11,9,13)):
            r=self.sim.execute("all",1)
        self.assertEqual(r[:4],(4,0,["RIGHT"]*3,"count_limit"),r[:4])

    def test_different_artist_at_first_post_key_stops(self):
        make=driver.picture
        def different(song,slot,n,**kw):
            kw["different_artist"]=bool(kw.get("different_artist") or song==0 and slot==1)
            return make(song,slot,n,**kw)
        with patch.object(driver,"SPEEDS",(11,9,13)),patch.object(driver,"picture",different):
            r=self.sim.execute("all",1)
        self.assertEqual(r[:3],(1,0,["RIGHT"]),r[:4])
        self.assertNotEqual(r[3],"count_limit")

    def test_changed_artist_after_first_post_key_stops(self):
        make=driver.picture
        first=None
        def different(song,slot,n,**kw):
            nonlocal first
            if song==0 and slot==1 and first is None:
                first=n
            kw["different_artist"]=bool(kw.get("different_artist")
                or song==0 and slot==1 and first is not None and n>=first+3)
            return make(song,slot,n,**kw)
        with patch.object(driver,"SPEEDS",(11,9,13)),patch.object(driver,"picture",different):
            r=self.sim.execute("all",1)
        self.assertEqual(r[:3],(1,0,["RIGHT"]),r[:4])
        self.assertNotEqual(r[3],"count_limit")

    def test_same_titles_but_wrong_historic_chart_art_on_return(self):
        make=driver.picture
        last_slot=0
        returning=False
        def wrong_chart(song,slot,n,**kw):
            nonlocal last_slot,returning
            image=make(song,slot,n,**kw)
            if song==0:
                returning |= slot<last_slot
                last_slot=slot
                if returning and slot==2:
                    # Fake game presents another jacket under otherwise
                    # matching track/level/slot observations.
                    fake=driver.frame(1,2)
                    image.paste(fake.crop((78,225,462,609)),(78,225))
                    image.paste(fake.crop((578,884,724,972)),(578,884))
            return image
        with patch.object(driver,"picture",wrong_chart):
            r=self.sim.execute("all",2)
        self.assertEqual(r[:3],(4,0,["RIGHT"]*3+["LEFT"]),r[:4])
        self.assertIn("return did not match",r[3])

    def test_wrong_destination_same_art_and_levels_cannot_bridge(self):
        make=driver.picture
        def different(song,slot,n,**kw):
            kw["different_title"]=bool(kw.get("different_title") or song==1 and n>0)
            return make(song,slot,n,**kw)
        with patch.object(driver,"picture",different),patch.object(driver,"SPEEDS",(11,9,13)):
            r=self.sim.execute("down",2)
        self.assertEqual(r[:3],(1,0,["DOWN"]),r[:4])
        self.assertNotEqual(r[3],"count_limit")

    def source_and_arrival(self):
        b=driver.picture(1,0,0)
        a=self.observe(neighbor(driver.picture(0,0,0),b,174))
        first=self.observe(neighbor(driver.picture(0,1,1),b,174))
        route=Route("all",1)
        old_id=object(); new_id=object()
        route.last=replace(Point.from_observation(a),row_stable=True,tracking_identity=old_id)
        route.waiting="RIGHT"
        route.before_arrow("RIGHT",a,generation=1,sequence=10,at=1.)
        return route,first,new_id

    def test_cached_probe_and_during_hold_do_not_consume_witness(self):
        route,first,new_id=self.source_and_arrival()
        for seq,at in ((10,1.),(11,1.04)):
            route.observe_arrival(first,generation=1,sequence=seq,at=at,
                                  after=1.08,identity=new_id,origin=True)
            self.assertFalse(route._arrow_witness.arrived)
        route.observe_arrival(first,generation=1,sequence=12,at=1.11,after=1.08,
                              identity=new_id,origin=True)
        self.assertTrue(route._arrow_witness.horizontal)

    def test_cached_probe_timestamp_conflict_stops(self):
        route,first,new_id=self.source_and_arrival()
        with self.assertRaisesRegex(Halt,"cached pre-key"):
            route.observe_arrival(first,generation=1,sequence=10,at=1.012,
                                  after=1.08,identity=new_id,origin=True)

    def test_no_late_track_origin_or_gap_resurrection(self):
        for at,origin in ((1.11,False),(1.41,True)):
            route,first,new_id=self.source_and_arrival()
            route.observe_arrival(first,generation=1,sequence=12,at=at,after=1.08,
                                  identity=new_id,origin=origin)
            route.observe_arrival(first,generation=1,sequence=13,at=at+.05,after=1.08,
                                  identity=new_id,origin=True)
            self.assertTrue(route._arrow_witness.arrived)
            self.assertIsNone(route._arrow_witness.first)

    def test_equal_time_probe_cannot_supply_positive_temporal_bridge(self):
        route,first,new_id=self.source_and_arrival()
        a=self.observe(neighbor(driver.picture(0,0,0),driver.picture(1,0,0),174))
        # A legacy adapter may expose distinct publication identities with
        # coarse/identical times. Pixel-based guards still run, but this is
        # insufficient for the new cross-key temporal witness.
        route.before_arrow("RIGHT",a,generation=1,sequence=10,at=1.,temporal=False)
        route.observe_arrival(first,generation=1,sequence=12,at=1.11,after=1.08,
                              identity=new_id,origin=True)
        point=replace(Point.from_observation(first),row_stable=True,tracking_identity=new_id)
        self.assertTrue(route._arrow_witness.arrived)
        self.assertFalse(route._arrow_witness.valid)
        self.assertIsNone(route._arrival_link(point))

    def test_prior_track_identity_cannot_be_bound_to_new_slot(self):
        route,first,_=self.source_and_arrival()
        route.observe_arrival(first,generation=1,sequence=12,at=1.11,after=1.08,
                              identity=route.last.tracking_identity,origin=True)
        self.assertTrue(route._arrow_witness.arrived)
        self.assertIsNone(route._arrow_witness.first)

    def test_early_wrong_neighbor_cannot_be_forgotten_when_late_rows_missing(self):
        a=self.observe(neighbor(scene(0,53),scene(1,109),174))
        wrong=self.observe(scene(1,193))
        route=Route("down",2)
        source=replace(Point.from_observation(a),row_stable=True)
        route.last,route.waiting,route.starts=source,"DOWN",[source]
        route.before_arrow("DOWN",a,generation=1,sequence=10,at=1.)
        route.observe_arrival(wrong,generation=1,sequence=12,at=1.11,after=1.08)
        self.assertEqual(route._arrow_witness.rows["expected"],"contradiction")
        # No continuous row witness at the final gate. Ordinary complete
        # title comparison still cannot erase the earlier known conflict.
        with self.assertRaisesRegex(Halt,"first and final row evidence conflict"):
            route.step(wrong)
        self.assertEqual(route.adjacency_outcome,"contradiction")

    def test_lost_surrounding_row_never_reacquired_by_endpoint_match(self):
        route,first,new_id=self.source_and_arrival()
        route.observe_arrival(first,generation=1,sequence=12,at=1.11,after=1.08,
                              identity=new_id,origin=True)
        self.assertTrue(route._arrow_witness.horizontal)
        absent=replace(first,adjacent_below=None)
        route.observe_arrival(absent,generation=1,sequence=13,at=1.16,after=1.08,
                              identity=new_id)
        route.observe_arrival(first,generation=1,sequence=14,at=1.21,after=1.08,
                              identity=new_id)
        point=replace(Point.from_observation(first),row_stable=True,tracking_identity=new_id)
        self.assertIsNone(route._arrival_link(point))

    def test_early_skip_pair_cannot_disappear_into_later_one_row(self):
        raw_a,raw_b,raw_c=scene(0,53),scene(1,109),scene(1,193)
        a=self.observe(neighbor(neighbor(raw_a,raw_b,174),raw_c,348))
        first=self.observe(neighbor(raw_c,raw_b,-174))
        final=self.observe(neighbor(raw_b,raw_a,-174))
        route=Route("down",2)
        source=replace(Point.from_observation(a),row_stable=True,tracking_identity=1)
        route.last,route.waiting,route.starts=source,"DOWN",[source]
        route.before_arrow("DOWN",a,generation=1,sequence=10,at=1.)
        route.observe_arrival(first,generation=1,sequence=12,at=1.11,after=1.08,
                              identity=2,origin=True)
        self.assertEqual((route._arrow_witness.rows["two_below"],route._arrow_witness.rows["skip_above"]),
                         ("match","match"))
        route.observe_arrival(final,generation=1,sequence=13,at=1.16,after=1.08,identity=2)
        route._next_row_stable=route._next_above_consistent=True
        route._next_titles_stationary=True
        with self.assertRaisesRegex(Halt,"early adjacent rows.*skip"):
            route.step(final,tracking=Track(2,True,True))
        self.assertEqual(route.adjacency_outcome,"suspected_skip")
