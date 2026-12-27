"""Independent generated movement and retained-row authorization checks."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from tests import test_select_collection_live_transition as live
from tools.select_collection_start import InitialSelection


class RetainedLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.Movements.setUpClass()

    def test_echo_never_pins_or_supplies_stability(self):
        scenario = live.Movements()
        self.addCleanup(scenario.doCleanups)
        self.assertEqual(scenario.drive([0, 0, 0, 1]), (2, "count_limit"))
        echoes = [f for f in scenario.frames if f["status"] == "source_echo"]
        self.assertGreaterEqual(len(echoes), 2)
        self.assertTrue(all(f["pin"] is None for f in echoes))
        self.assertEqual(scenario.end["pin"]["sequence"], scenario.end["first_valid"]["sequence"])

    def test_skip_is_retained_even_if_expected_returns(self):
        scenario = live.Movements()
        self.addCleanup(scenario.doCleanups)
        self.assertEqual(scenario.drive([0, 2, 1])[0], 1)
        self.assertIsNotNone(scenario.end["skip"])
        self.assertEqual(scenario.ops[-1]["row_outcome"], "suspected_skip")


class SelectedRowOverride(unittest.TestCase):
    def setUp(self):
        def row(value="match"):
            r = Mock()
            r.compare_row.return_value = value
            r.same_art.return_value = True
            r.same_position.return_value = True
            return r
        self.a = SimpleNamespace(sig=SimpleNamespace(row=row("contradiction")),
                                 adjacent_above=row(), adjacent_below=row(),
                                 adjacent_two_below=row())
        self.b = SimpleNamespace(sig=SimpleNamespace(row=row()),
                                 adjacent_above=row(), adjacent_below=row(),
                                 adjacent_two_below=row())

    def verified(self):
        return InitialSelection._row_support(self.a,self.b,require_retained=True,
                                             tracked_selected=True)

    def test_selected_only_cannot_override_neighbors(self):
        self.assertFalse(InitialSelection._row_support(self.a,self.b))
        self.assertTrue(self.verified())  # caller separately proves fresh panes
        self.a.adjacent_below.same_position.return_value = False
        self.assertFalse(self.verified())

    def test_missing_selected_or_neighbor_is_not_proof(self):
        self.b.adjacent_two_below = None
        self.assertFalse(self.verified())
        self.b.adjacent_two_below = Mock()
        self.a.sig.row = None
        self.assertFalse(self.verified())

    def test_displaced_art_and_no_neighbor_are_not_proof(self):
        self.a.sig.row.same_art.return_value = False
        self.assertFalse(self.verified())
        self.a.sig.row.same_art.return_value = True
        self.a.adjacent_above = self.a.adjacent_below = self.a.adjacent_two_below = None
        self.assertFalse(self.verified())
