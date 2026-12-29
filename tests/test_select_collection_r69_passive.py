"""Passive row observations never authorize an arrow, even on a verified move."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tests.select_collection_test_support import neighbor
from tools.select_collection_route import Halt, Point, Route


class PassiveRows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector

    def make(self, song, slot, phase=0):
        with patch.object(live, 'phases', return_value=(phase,phase,phase)):
            return live.picture(song, slot, 0)

    def observe(self, image):
        ob = self.detector.observe(image)
        self.assertEqual(ob.kind, 'song')
        return ob

    def setup_source(self):
        a, b, c = self.make(0,0), self.make(1,0), self.make(1,1,100)
        self.a, self.b, self.c = a, b, c
        source = self.observe(neighbor(neighbor(a,b,174),c,348))
        self.route = Route('down', 2)
        self.route.last = replace(Point.from_observation(source), row_stable=True)
        self.route.waiting = 'DOWN'
        self.route.before_arrow('DOWN', source, generation=1, sequence=10, at=1.)
        self.w = self.route._arrow_witness

    def feed(self, ob, seq, at):
        self.route.observe_passive_down(ob, generation=1, sequence=seq, at=at, after=1.01)

    def test_scroll_without_departure_never_latches_row_contradiction(self):
        self.setup_source()
        for n in range(1,51):
            raw = self.make(0,0,n*20)
            self.feed(self.observe(neighbor(neighbor(raw,self.b,174),self.c,348)), 10+n, 1+n*.1)
            self.assertIsNone(self.w.conflict)
            self.assertIsNone(self.w.skip)
            self.assertFalse(self.w.arrived)
        self.assertIsNone(self.w.first)
        self.assertIsNone(self.w.identity)

    def test_late_manual_move_is_observed_but_cannot_supply_link(self):
        self.setup_source()
        for n in range(1,13):
            raw = self.make(0,0,n*20)
            self.feed(self.observe(neighbor(neighbor(raw,self.b,174),self.c,348)), 10+n, 1+n*.1)
        dst = self.observe(neighbor(neighbor(self.b,self.a,-174),self.c,174))
        self.feed(dst,23,2.3)
        self.assertTrue(self.w.arrived)
        self.assertEqual(self.w.passive_state, 'destination')
        self.assertIsNone(self.w.conflict)
        self.assertIsNone(self.route._arrival_link(Point.from_observation(dst)))

    def test_source_echo_with_unknown_rows_is_not_departure(self):
        self.setup_source()
        raw = self.make(0,0,160)
        unknown = replace(self.observe(raw), adjacent_below=None,
                          adjacent_above=None, adjacent_two_below=None)
        self.feed(unknown,11,1.1)
        self.assertIsNone(self.w.conflict)
        self.assertFalse(self.w.arrived)

    def test_independent_wrong_row_departure_latches_contradiction(self):
        self.setup_source()
        # Different selected chart and a conflicting expected row, without
        # an above witness. No verified skip or positive one-row match.
        dst = self.observe(live.picture(1,1,0,different_title=True,different_artist=True))
        self.feed(dst, 11, 1.1)
        self.assertFalse(self.w.arrived)
        self.assertIsNone(self.w.skip)
        self.assertEqual(self.w.conflict, 11)
        self.assertEqual(self.w.passive_state, 'contradiction')
        self.assertIsNone(self.w.first)

    def test_skip_pair_cannot_be_composed_across_frames(self):
        self.setup_source()
        dst = self.observe(neighbor(self.c,self.b,-174))
        self.feed(replace(dst,adjacent_above=None),11,1.1)
        self.assertIsNone(self.w.skip)
        self.feed(replace(dst,sig=replace(dst.sig,row=None)),12,1.2)
        self.assertIsNone(self.w.skip)
        self.feed(dst,13,1.3)
        self.assertEqual(self.w.skip['skip_frame'],13)
        self.assertEqual(self.w.skip['two_below'],'match')
        self.assertEqual(self.w.skip['skip_above'],'match')
        self.assertIsNone(self.w.first)


if __name__ == '__main__':
    unittest.main()
