"""Independent two-row evidence tests; fresh mock frames, no physical input."""
from types import SimpleNamespace
import unittest

from tools.select_collection_route import Route
from tools import select_collection_capture as cap
from tests import test_select_collection_r40 as cases
from tests.select_collection_test_support import neighbor
from tests.select_collection_test_support import scene, strokes


class RouteAfterDown(unittest.TestCase):
    def test_competing_row_matches_are_not_a_verified_step(self):
        class Row:
            def __init__(self, results):
                self.results = results
            def compare_row(self, current, *, tracked=False):
                return self.results.get(current, "unverified")

        for expected, above, skip, want in (
            ("unverified","unverified",True,"suspected_skip"),
            ("match","match",True,"suspected_skip"),
            ("match","unverified",True,"suspected_skip"),
            ("contradiction","unverified",True,"verified_skip"),
            ("contradiction","match",True,"suspected_skip"),
            ("match","match",False,"verified_one_row"),
            ("unverified","unverified",False,"unverified"),
            ("contradiction","unverified",False,"contradiction"),
        ):
            with self.subTest(expected=expected,above=above,skip=skip):
                r=Route("down",2)
                r.last=SimpleNamespace(
                    row_stable=True, sig=SimpleNamespace(row=Row({"above":above})),
                    adjacent_below=Row({"selected":expected,"above":"match" if skip else "unverified"}),
                    adjacent_two_below=Row({"selected":"match" if skip else "unverified"}))
                current=SimpleNamespace(row_stable=True,sig=SimpleNamespace(row="selected"),
                                        adjacent_above="above")
                r._assess_down_transition(current)
                self.assertEqual(r.adjacency_outcome,want)

    def test_real_detector_shared_art_skip_stops_before_destination_save(self):
        cases.RowTransitions.setUpClass()
        fixture=cases.RowTransitions()
        a,b,c=scene(0,271),scene(1,529),scene(1,771)
        b.paste(strokes(727,408,30,long=True).crop((0,0,408,30)),(648,1007))
        # B/C share art (same generated chart source); long B title
        # does not provide a decisive contradiction to C's short title.
        first=fixture.observe(neighbor(neighbor(a,b,174),c,348))
        jumped=fixture.observe(neighbor(c,b,-174))
        keys,stored,walk=fixture.run_walk(first,[jumped])
        self.assertEqual(keys,["DOWN"])
        self.assertEqual(stored,[first])
        self.assertFalse(walk.completed)
        self.assertIn(walk.route.adjacency_outcome,("suspected_skip","verified_skip"))
        self.assertEqual(walk.route.adjacency_detail["two_below"],"match")
        self.assertEqual(walk.route.adjacency_detail["skip_above"],"match")
