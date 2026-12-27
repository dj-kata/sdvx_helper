"""Independent generated movement diagnostics: pin, proof, pixels and rejection."""
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from tests import test_select_collection_r66_stationary as stationary
from tests import test_select_collection_live_transition as live
from tools import select_collection_capture as cap
from tools.select_collection import Sample
from tools.select_collection_movement import MovementTrace
from tools.select_collection_route import Point, Route, Halt
from tools.select_collection_start import InitialSelection


class FieldTrace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stationary.StationaryArrival.setUpClass()
        cls.detector = stationary.StationaryArrival.detector
        live.Movements.setUpClass()

    frame = stationary.StationaryArrival.frame
    observation = stationary.StationaryArrival.observation

    def setup_movement(self, offset=70):
        source = self.observation(0, 0)
        first = self.observation(1, offset)
        sample = Sample(self.frame(1, offset), ("local-sender", 7), 9, 1.1, True)
        route = Route("all", 1)
        route.last = replace(Point.from_observation(source), tracking_identity=object(), row_stable=True)
        route.starts = [route.last]
        route.visited = {0: route.last}
        route.waiting = "RIGHT"
        route.before_arrow("RIGHT", source, generation=sample.generation, sequence=8, at=1.)
        track = InitialSelection(first, sample)
        logs = []
        archive = Mock()
        trace = MovementTrace(logs.append, "run", 4, route._arrow_witness, "RIGHT", archive=archive)
        trace.start()
        route.observe_arrival(first, generation=sample.generation, sequence=sample.sequence,
                              at=sample.at, after=1.01, identity=track.identity, origin=True)
        trace.observe(sample, first, track, False, .001)
        return route, track, trace, logs, archive, sample

    def feed(self, route, track, trace, ob, seq, at, *, rejected=False):
        sample = SimpleNamespace(sequence=seq, at=at)
        route.observe_arrival(ob, generation=track.generation, sequence=seq, at=at,
                              after=1.01, identity=track.identity)
        trace.observe(sample, ob, track, rejected, .001,
                      rejection_code="image_mismatch" if rejected else None)
        return sample

    @staticmethod
    def changed(ob, region, x, y, value=1):
        parts = dict(ob.parts)
        parts[region] = parts[region].copy()
        color = parts[region].getpixel((x, y))
        updated = tuple(v + value if v <= 255-value else v-value for v in color)
        parts[region].putpixel((x, y), updated)
        return replace(ob, parts=parts, sig=cap.Signature.make(parts))

    @staticmethod
    def events(logs):
        return [json.loads(line.removeprefix("[MOVE] ")) for line in logs]

    def test_first_stationary_failure_and_final_rejection_keep_independent_pairs(self):
        route, track, trace, logs, archive, _ = self.setup_movement()
        first = track.reference
        self.assertTrue(route._arrow_witness.horizontal)
        a = self.changed(first, "jacket", 47, 68)
        self.feed(route, track, trace, a, 10, 1.23)
        b = self.changed(first, "difficulty", 31, 13, 5)
        decision = self.feed(route, track, trace, b, 11, 1.37, rejected=True)
        trace.finish(decision_sample=decision, failed=True)
        end = self.events(logs)[-1]
        self.assertEqual((end["id"], end["pin"]["sequence"], end["basis"]["sequence"]), (4, 9, 9))
        self.assertEqual(end["stationary_failure_detail"]["observed"]["sequence"], 10)
        self.assertEqual(end["first_nontext_difference"]["observed"]["sequence"], 10)
        self.assertEqual(end["first_nontext_difference"]["changes"]["center"]["changed"], 1)
        self.assertEqual(end["first_nontext_difference"]["changes"]["difficulty"]["changed"], 0)
        self.assertEqual(end["first_rejection"]["observed"]["sequence"], 11)
        self.assertEqual(end["first_rejection"]["reason_code"], "image_mismatch")
        self.assertEqual(end["first_rejection"]["stage"], "observation")
        self.assertEqual(end["terminal_failure"]["decision_frame"]["sequence"], 11)
        self.assertEqual(end["decision_frame"]["sequence"], 11)
        self.assertEqual(end["decision_comparison"]["changes"]["difficulty"]["maximum"], 5)
        self.assertEqual(end["decision_comparison"]["changes"]["center"]["changed"], 0)
        note_stages = [call.args[0] for call in archive.note.call_args_list]
        self.assertEqual(note_stages.count("first_difference"), 1)
        self.assertEqual(note_stages.count("first_stationary_failure"), 1)
        self.assertEqual(note_stages.count("first_rejected"), 1)
        self.assertNotIn("local-sender", "\n".join(logs))

    def test_unlinked_destination_has_pixel_diagnostics_without_stationary_proof(self):
        route, track, trace, logs, archive, _ = self.setup_movement(offset=147)
        first = track.reference
        self.assertEqual(route._arrow_witness.link_reason, "transition_text_unverified")
        self.assertIsNone(route._arrow_witness.static_reference)
        # Title-only raw change is different from first non-title change.
        a = self.changed(first, "title", 42, 14)
        self.feed(route, track, trace, a, 10, 1.24)
        b = self.changed(first, "jacket", 52, 78, 3)
        self.feed(route, track, trace, b, 11, 1.36)
        # Untested future stop image must not masquerade as a measured zero.
        trace.finish(decision_sample=SimpleNamespace(sequence=12, at=1.49))
        end = self.events(logs)[-1]
        self.assertIsNone(end["stationary_failure_detail"])
        self.assertEqual(end["first_raw_difference"]["observed"]["sequence"], 10)
        self.assertEqual(end["first_raw_difference"]["changes"]["center"]["changed"], 0)
        self.assertEqual(end["first_nontext_difference"]["observed"]["sequence"], 11)
        self.assertEqual(end["last_comparison"]["observed"]["sequence"], 11)
        self.assertEqual(end["last_comparison"]["changes"]["center"]["maximum"], 3)
        self.assertEqual(end["decision_frame"]["sequence"], 12)
        self.assertIsNone(end["decision_comparison"])
        self.assertEqual(end["decision_comparison_basis"], "not_observed")
        self.assertFalse(route._arrow_witness.horizontal)
        self.assertFalse(route._arrow_witness.horizontal_intervals.chained)
        # A diagnostic must not turn absent independent proof into a link.
        self.assertIsNone(route._arrow_witness.static_reference)

    def test_decision_rejection_is_not_an_observation_failure(self):
        route, track, trace, logs, archive, _ = self.setup_movement(offset=147)
        first = track.reference
        sample = self.feed(route, track, trace, first, 10, 1.26)
        self.assertIsNone(trace.first_rejection)
        trace.reject_decision(sample)
        trace.finish(decision_sample=sample, failed=True)
        end = self.events(logs)[-1]
        self.assertEqual(end["first_rejection"]["stage"], "walk_decision")
        self.assertEqual(end["first_rejection"]["observed"]["sequence"], 10)
        self.assertEqual(end["first_rejection"]["changes"]["center"]["changed"], 0)
        self.assertIsNotNone(end["terminal_failure"])
        archive.note.assert_any_call("first_rejected", sample, first)

    def test_provisional_down_observation_is_not_a_pin_or_zero_comparison(self):
        source = self.observation(0)
        current = self.observation(0, 30)
        route = Route("down", 2)
        route.last = Point.from_observation(source)
        route.waiting = "DOWN"
        route.before_arrow("DOWN", source, generation=1, sequence=3, at=1.)
        w = route._arrow_witness
        w.down_token = (4, 1.2)
        w.down_status = "candidate"
        w.down_provisional = {"sequence": 4, "at": 1.2, "reason": "uncorroborated"}
        logs = []
        archive = Mock()
        trace = MovementTrace(logs.append, "run", 1, w, "RIGHT", archive=archive)
        sample = SimpleNamespace(sequence=4, at=1.2)
        trace.observe(sample, current, None, False, .001)
        trace.finish(decision_sample=sample)
        frame, end = self.events(logs)
        self.assertEqual(frame["candidate"]["state"], "withheld")
        self.assertEqual(frame["candidate"]["classifier"], "candidate")
        self.assertEqual(end["first_provisional"]["sequence"], 4)
        self.assertIsNone(end["pin"])
        self.assertIsNone(end["first_valid"])
        self.assertIsNone(end["decision_comparison"])
        self.assertEqual(end["decision_comparison_basis"], "reference_unavailable")
        self.assertIsNone(end["terminal_failure"])
        archive.note.assert_any_call("first_provisional", sample, current)

    def test_actual_auto_entrypoint_keeps_first_rejection_and_pin(self):
        run = live.Movements()
        self.addCleanup(run.doCleanups)
        self.assertEqual(run.drive(change="difficulty")[0], 1)
        end = run.end
        self.assertEqual(end["basis"]["sequence"], end["pin"]["sequence"])
        self.assertIsNotNone(end["first_rejection"])
        first = end["first_nontext_difference"]
        self.assertIsNotNone(first)
        self.assertGreater(first["observed"]["sequence"], first["reference"]["sequence"])
        self.assertEqual(first["changes"]["difficulty"]["changed"], 1)
        self.assertEqual(end["decision_comparison_basis"], "last_observed")
        self.assertTrue(end["terminal_failure"])


if __name__ == "__main__":
    unittest.main()
