"""Passive observation reporting uses synthetic publications, never game input."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.test_select_collection_integration import FakeClock
from tools import select_collection as app


class PassiveReporting(unittest.TestCase):
    def drive(self, *, destination=False, stop=None, skip=False, conflict=False):
        clock, logs, checked = FakeClock(), [], []
        clock.now = 11.
        # The last pre-observation frame predates the measurement.
        witness = SimpleNamespace(sequence=5, at=10.8, generation=4,
                                  passive_state=None, arrived=False, skip=None, conflict=None)
        trace = SimpleNamespace(w=witness, tags={"run_id": "synthetic", "id": None, "passive": True},
                                start=lambda: None, observe=lambda *args: None, finish=lambda: None)
        class Source:
            def poll(self):
                # Include cached duplicates; only genuinely distinct publications count.
                n = int(round((clock()-11)*20)) // 2
                return app.Sample(n, 4, 6+n, round(11.+n*.1, 6), True)

        class Route:
            def observe_passive_down(self, ob, *, generation, sequence, at, after):
                self.assertions = (generation, after)
                witness.passive_state = ("destination" if destination and ob >= 2 else "source_echo")
                witness.arrived = witness.arrived or witness.passive_state == "destination"
                if skip and ob >= 3:
                    witness.skip = {"skip_frame": sequence}
                    witness.passive_state = "skip"
                if conflict and ob >= 3:
                    witness.conflict = sequence
                    witness.passive_state = "contradiction"

        class Window:
            F9 = "F9"

            def pressed(self, key):
                checked.append(key)
                return stop is not None and clock() >= stop

            def _check_target(self):
                pass

        # Actual MovementTrace and detector integration are covered separately.
        with patch.object(app, "observe", side_effect=lambda _, sample, __:
                          SimpleNamespace(kind="song", sig=True, number=sample.image)):
            route = Route()
            observe = route.observe_passive_down
            route.observe_passive_down = lambda ob, **kw: observe(ob.number, **kw)
            with self.assertRaises(app.Halt) as caught:
                app._passive_down(Source(), None, None, Window(), route, trace,
                                  clock, clock.sleep, logs.append)
        summaries = [json.loads(s.split(" ", 1)[1]) for s in logs
                     if s.startswith("[PASSIVE_RESULT] ")]
        self.assertEqual(len(summaries), 1)
        self.assertTrue(checked and set(checked) == {"F9"})
        result = summaries[0]
        self.assertEqual(result["stop_reason"], str(caught.exception))
        self.assertEqual(result["started_at"], 11.)
        self.assertEqual(result["source"]["at"], 10.8)
        self.assertEqual(result["new_publications"], sum(result["status_counts"].values()))
        return result

    def test_move_confirmed(self):
        r = self.drive(destination=True)
        self.assertEqual(r["outcome"], "completed_move_confirmed")
        self.assertEqual(r["stop_reason"], "passive_observation_complete")
        self.assertTrue(r["move_candidate_seen"])
        self.assertEqual(r["ended_at"], 16.)
        self.assertEqual(r["new_publications"], 49)
        self.assertEqual(r["first_new"]["sequence"], 7)
        self.assertEqual(r["last_new"]["sequence"], 55)
        self.assertAlmostEqual(r["first_new"]["at"], 11.1)
        self.assertAlmostEqual(r["last_new"]["at"], 15.9)
        self.assertEqual(r["max_gap_ms"], 100)

    def test_complete_without_move(self):
        r = self.drive()
        self.assertEqual(r["outcome"], "completed_unconfirmed")
        self.assertEqual(r["status_counts"], {"source_echo": 49})
        self.assertFalse(r["move_candidate_seen"])
        self.assertEqual(r["stop_reason"], "passive_observation_complete")

    def test_interrupt_without_new_frame(self):
        r = self.drive(stop=11.)
        self.assertEqual(r["outcome"], "interrupted")
        self.assertEqual(r["stop_reason"], "F9 stop")
        self.assertEqual(r["new_publications"], 0)
        self.assertIsNone(r["first_new"])
        self.assertIsNone(r["last_new"])
        self.assertIsNone(r["max_gap_ms"])

    def test_veto_after_destination(self):
        for flags in ({"skip": True}, {"conflict": True}):
            with self.subTest(flags=flags):
                r = self.drive(destination=True, **flags)
                self.assertEqual(r["outcome"], "interrupted")
                self.assertTrue(r["move_candidate_seen"])
                self.assertTrue(r["skip_seen"] or r["conflict_seen"])
                self.assertGreater(r["new_publications"], 0)
