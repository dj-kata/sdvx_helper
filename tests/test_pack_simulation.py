"""Smoke-test the shipping offline harness without a desktop or device."""
import unittest
from unittest.mock import patch

from tools import pack_simulation, select_collection, select_collection_route


class PackSimulationTests(unittest.TestCase):
    def test_all_round_trip_without_live_io(self):
        with (patch.object(select_collection.SpoutSource, "__init__", side_effect=AssertionError),
              patch.object(select_collection.ScreenSource, "__init__", side_effect=AssertionError),
              patch.object(select_collection_route.Win, "__init__", side_effect=AssertionError)):
            pack_simulation.run()

    def test_diagnostic_fails_if_generated_data_passes_as_real(self):
        with patch.object(pack_simulation.pack_archive, "extract", return_value={}):
            with self.assertRaisesRegex(RuntimeError, "simulation accepted"):
                pack_simulation.run()
