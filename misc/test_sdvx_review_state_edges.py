"""Capture and result handoff boundary regressions (R28 and R29)."""
import unittest
from types import SimpleNamespace as NS

from src.developer_api_state import DeveloperApiState


class Sink:
    def __init__(self):
        self.out = []

    def play_generation(self):
        return 1

    def submit(self, topic, event, **kwargs):
        self.out.append(event)
        return True

    def last(self, topic):
        return next(e for e in reversed(self.out) if e["type"] == topic)


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.sink = Sink()
        self.api = DeveloperApiState(self.sink)
        self.sink.out.extend(e for _, e in self.api.initial())
        self.ms, self.gen = -1, 1
        self.mode, self.handled = "init", False
        self.go(0, "detect")
        self.api.selection("Synthetic", NS(name="maximum"), 17, "detect")
        self.chart = self.sink.last("select")["data"]["music"]
        self.assertEqual(self.chart, dict(title="Synthetic", difficulty="MXM", level=17, source="detect"))

    def frame(self, ms, mode, handled):
        t = ms/1000
        self.assertTrue(self.api.frame(True, (self.gen, ms), sampled_at=t, now=t))
        self.api.transition(mode, handled=handled, now=t)
        self.ms, self.mode, self.handled = ms, mode, handled

    def go(self, ms, mode, handled=False, switch=False, outage=False):
        self.assertGreater(ms, self.ms)
        if not outage:
            for k in range(self.ms+100, ms, 100):
                self.frame(k, self.mode, self.handled)
        if switch:
            self.gen += 1
        self.frame(ms, mode, handled)

    def entered(self, ms):
        self.go(ms, "play")
        p = self.sink.last("play")
        self.assertTrue(p["data"]["active"])
        self.assertIsNotNone(p["play_id"])
        return p

    def load(self, flash=True):
        self.go(991, "init")
        self.assertIsNone(self.sink.last("select")["data"]["music"])
        if flash:
            self.go(1957, "result_exscore", True)
            self.go(2064, "init")
            self.assertFalse(any(e["data"].get("status") == "confirmed" for e in self.sink.out))

    def test_load_control(self):
        self.load(False)
        self.assertEqual(self.entered(5614)["data"]["music"], self.chart)

    def test_load_flash(self):
        self.load()
        self.assertEqual(self.entered(5614)["data"]["music"], self.chart)

    def test_load_expired_from_original_exit(self):
        self.load()
        self.assertIsNone(self.entered(8992)["data"]["music"])

    def test_load_source_changed(self):
        self.load()
        self.go(2200, "init", switch=True)
        self.assertIsNone(self.entered(5614)["data"]["music"])

    def test_load_new_selection(self):
        self.load()
        self.go(2200, "select")
        self.go(2350, "init")
        self.assertIsNone(self.entered(5614)["data"]["music"])

    def test_load_explicit_miss(self):
        self.api.selection(source="detect")
        self.load()
        self.assertIsNone(self.entered(5614)["data"]["music"])

    def test_load_clears_when_result_reaches_settlement(self):
        self.go(991, "init")
        self.go(1957, "result_exscore")
        row = NS(title="Other", difficulty=NS(name="exhaust"), level=14, score=9123456,
                 exscore=2345, lamp=NS(name="clear"), grade="AAA", detect_mode=NS(name="result_exscore"))
        self.api.settled_result(row, added=True, score_display="ex_score", full_recognition=True,
                                previous=(None, None, None), updated=True)
        self.go(2064, "init")
        self.assertIsNone(self.entered(5614)["data"]["music"])

