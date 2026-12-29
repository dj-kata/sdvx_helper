"""Intermittent upper rows, using generated charts and a virtual key sink."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.select_collection_test_support import FakeClock, Keys
from tests.select_collection_test_support import strokes, title
from tests.select_collection_test_support import neighbor
from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Point, Route
from tools.select_collection_simulate import frame


def chart(song, slot, seed):
    image = title(frame(song, slot), seed)
    image.paste((205, 215, 220), (748, 960, 1044, 1002))
    return image


class IntermittentRows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            demo.calibration(Path(tmp))
            cls.detector = cap.Detector(cap.load_calibration(Path(tmp) / "calibration.json"))
        # Only B has a clipped right title. B and C share thumbnail art.
        b = chart(1, 0, 415)
        b.paste(strokes(831, 408, 30, long=True).crop((0, 0, 408, 30)), (648, 1007))
        c = chart(1, 0, 691)
        cls.start = [neighbor(neighbor(chart(0, slot, 137), b, 174), c, 348)
                     for slot in range(4)]
        cls.hidden, cls.visible = c, neighbor(c, b, -174)
        cls.a, cls.jump = map(cls.detector.observe, (cls.start[0], cls.visible))

    def drive(self, mode, visible, *, normal=False):
        clock = FakeClock()
        images = self.start if mode == "all" else self.start[:1]
        hidden, shown = self.hidden, self.visible
        if normal:
            hidden = chart(1, 0, 903)
            images = [neighbor(chart(0, 0, 137), hidden, 174)]
            shown = neighbor(hidden, images[0], -174)

        class Source:
            song = slot = 0
            first = None

            def poll(self):
                seq = round(clock.now * 20)
                if self.song:
                    if self.first is None:
                        self.first = seq
                    image = shown if visible(seq - self.first) else hidden
                else:
                    image = images[self.slot]
                return app.Sample(image, 1, seq, clock.now, sender_new=True)

        stream = Source()
        keys = Keys(stream, clock)
        keys.pressed = lambda key: clock.now > 15 if key == keys.F9 else .25 <= clock.now < .40
        logs = []
        root = Path(self.enterContext(TemporaryDirectory())) / "captures"
        with cap.Catalog(root) as cat:
            recorder = app.Recorder(cat, mode, "mock", log=logs.append)
            try:
                app.run_auto(stream, self.detector, recorder, keys, mode=mode, count=2,
                             clock=clock, sleep=clock.sleep, log=logs.append)
            except Halt:
                pass
        with cap.Catalog(root) as reopened:
            progress = reopened.progress
            self.assertEqual(len(reopened.paths), recorder.saved)
            self.assertEqual(recorder.duplicates, 0)
            self.assertEqual(keys.taps, (["RIGHT"] * 3 + ["LEFT"] * 3 if mode == "all" else [])
                             + ["DOWN"])
            if normal:
                self.assertEqual((recorder.saved, progress["stop_reason"]), (2, "count_limit"))
                return
            self.assertIn("skip", progress["stop_reason"])
            self.assertEqual(recorder.saved, len(images))
            last = progress["last_confirmed"]
            self.assertEqual(last["levels"], list(self.a.levels))
            self.assertEqual(last["slot"], cap.SLOTS[len(images) - 1])
            self.assertEqual(len(progress["current_slots"]), len(images))
        ops = [json.loads(line[5:]) for line in logs if line.startswith("[OP] ")]
        op = ops[-1]
        self.assertEqual((op["event"], op["key"], op["id"]), ("transition", "DOWN", len(keys.taps)))
        self.assertEqual(op["row_outcome"], "suspected_skip")
        rows = op["row_detail"]
        self.assertEqual((rows["two_below"], rows["skip_above"]), ("match", "match"))
        detected = rows["skip_frame"]
        self.assertEqual(detected - stream.first, next(i for i in range(13) if visible(i)))
        self.assertLess(detected, op["decision_frame"]["sequence"])
        self.assertTrue(any(line.startswith("[ROW]") and f"skip_frame={detected}" in line
                            for line in logs))

    def test_down_two_initial_gaps(self):
        self.drive("down", lambda n: n >= 2)

    def test_all_only_one_middle_pair(self):
        self.drive("all", lambda n: n == 5)

    def test_correct_short_step_after_gap(self):
        self.drive("down", lambda n: n > 0, normal=True)

    def setUp(self):
        self.route = Route("down", 3)
        self.route.last = replace(Point.from_observation(self.a), row_stable=True)
        self.route.waiting = "DOWN"
        self.route.before_arrow("DOWN", self.a, generation=4, sequence=10, at=1.)

    def feed(self, ob, seq, generation=4):
        self.route.observe_arrival(ob, generation=generation, sequence=seq, at=seq / 10,
                                   after=1.1, identity=7, origin=seq == 12)

    def test_separate_halves_never_form_pair(self):
        self.feed(replace(self.jump, adjacent_above=None), 12)
        self.feed(replace(self.jump, sig=self.a.sig), 13)
        self.assertIsNone(self.route._arrow_witness.skip)
        # Exercise the corroboration path separately. Even a valid link
        # cannot combine first-frame C with final-frame upper B.
        with patch.object(self.route, "_arrival_link", return_value=self.route._arrow_witness):
            self.route._assess_down_transition(Point.from_observation(self.jump))
        self.assertNotIn("skip", self.route.adjacency_outcome)

    def test_cached_held_and_previous_generation(self):
        self.feed(self.jump, 10)
        self.feed(self.jump, 11)
        self.feed(replace(self.jump, adjacent_above=None), 12)
        self.feed(self.jump, 12)
        with self.assertRaisesRegex(Halt, "generation"):
            self.feed(self.jump, 13, generation=3)
        self.assertIsNone(self.route._arrow_witness.skip)

    def test_source_echo_cannot_supply_pair(self):
        self.route.last = replace(self.route.last, adjacent_two_below=self.a.sig.row)
        source = replace(self.a, adjacent_two_below=self.a.sig.row)
        self.route.before_arrow("DOWN", source, generation=4, sequence=10, at=1.)
        self.feed(replace(source, adjacent_above=source.adjacent_below), 12)
        self.assertFalse(self.route._arrow_witness.arrived)
        self.assertIsNone(self.route._arrow_witness.skip)

    def test_interrupted_trace_uses_only_its_own_pair(self):
        logs = []
        trace = app.OperationTrace(logs.append)
        walk = SimpleNamespace(route=self.route)
        for seq in (10, 20):
            self.route.before_arrow("DOWN", self.a, generation=4, sequence=seq, at=seq / 10)
            witness = self.route._arrow_witness
            entry = trace.begin("DOWN", witness)
            entry.update(adapter_called=True, witness=witness, pre_send_frame=trace.frame(witness))
            self.feed(replace(self.jump, adjacent_above=None), seq + 2)
            if seq == 10:
                self.feed(self.jump, seq + 3)
            trace.end(walk, "focus lost")
        first, second = [json.loads(line[5:]) for line in logs if line.startswith("[OP] ")]
        self.assertEqual((first["id"], first["row_outcome"], first["stop_reason"]),
                         (1, "suspected_skip", "focus lost"))
        self.assertEqual(first["row_detail"]["skip_frame"], 13)
        self.assertEqual((second["id"], second["row_detail"]), (2, {}))
        rows = [line for line in logs if line.startswith("[ROW]")]
        self.assertEqual(len(rows), 1)
        self.assertIn("id=1", rows[0])
        for name, value in first["row_detail"].items():
            self.assertIn(f"{name}={value}", rows[0])

    def test_new_arrow_drops_previous_veto(self):
        self.feed(self.jump, 12)
        self.assertEqual(self.route._arrow_witness.skip["skip_frame"], 12)
        self.route.before_arrow("DOWN", self.a, generation=4, sequence=20, at=2.)
        self.feed(replace(self.jump, adjacent_above=None), 21)
        self.assertIsNone(self.route._arrow_witness.skip)


class DownDiagnostics(unittest.TestCase):
    def transitions(self, status):
        logs = []
        trace = app.OperationTrace(logs.append)
        route = Route("down", 3)
        walk = SimpleNamespace(route=route)
        before = SimpleNamespace(sequence=10, at=1.)
        after = SimpleNamespace(sequence=11, at=1.1)
        for frame, press in ((before, "accepted"), (after, status)):
            entry = trace.begin("DOWN", frame)
            entry.update(adapter_called=True, pre_send_frame=trace.frame(frame))
            adapter = SimpleNamespace(last_tap_receipt={"press": {"status": press}})
            reason = None if frame is before else "tap interrupted"
            trace.receipt(entry, adapter, reason)
            # The second operation only sees a cached pre-send frame.
            trace.observe(after)
            if frame is before:
                route.adjacency_outcome = "verified_one_row"
                route.adjacency_detail = {"expected": "match", "above": "match"}
            trace.end(walk, reason, after)
        return [event for line in logs if (event := json.loads(line[5:]))["event"] == "transition"]

    def test_interrupted_down_cannot_inherit_previous_result(self):
        first, second = self.transitions("accepted")
        self.assertEqual((first["id"], first["row_outcome"]), (1, "verified_one_row"))
        self.assertTrue(first["row_detail"])
        self.assertEqual((second["id"], second["stop_reason"]), (2, "tap interrupted"))
        self.assertIsNone(second["first_new_frame"])
        self.assertEqual((second["row_outcome"], second["row_detail"]), ("unverified", {}))

    def test_unconfirmed_press_never_reports_previous_rows(self):
        for status, expected in (("rejected", "not_sent"), ("not_attempted", "not_sent"),
                                 ("unknown", "unverified")):
            with self.subTest(status=status):
                _, second = self.transitions(status)
                self.assertEqual((second["row_outcome"], second["row_detail"]), (expected, {}))
