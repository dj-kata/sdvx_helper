"""Run from sdvx_helper root. No game, OCR, user log, network or fixture DB."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from src.developer_api_state import DeveloperApiState


class Sink:
    def __init__(self):
        self.events = []

    def play_generation(self):
        return 1

    def submit(self, topic, event, **kwargs):
        self.events.append(event)
        return True

    def last(self, topic):
        return next(e for e in reversed(self.events) if e["type"] == topic)


class DetectHandoff(unittest.TestCase):
    def setUp(self):
        self.sink = Sink()
        self.s = DeveloperApiState(self.sink)
        self.sink.events.extend(e for _, e in self.s.initial())
        self.seq = 0
        self.generation = 1
        self.difficulty = SimpleNamespace(name="maximum")

    def frame(self, ms, mode):
        self.seq += 1
        t = ms / 1000
        fresh = self.s.frame(True, (self.generation, self.seq), sampled_at=t, now=t)
        self.assertTrue(fresh)
        self.s.transition(mode, now=t)
        self.assertTrue(self.s.capture_ready)

    def detect(self, title="CURRENT"):
        self.frame(0, "detect")
        self.s.selection(title, self.difficulty, 19, "detect")
        music = self.sink.last("select")["data"]["music"]
        self.assertEqual(music, dict(title=title, difficulty="MXM", level=19, source="detect"))
        return music

    def begin(self, ms):
        self.frame(ms, "play")
        event = self.sink.last("play")
        self.assertTrue(event["data"]["active"])
        self.assertIsNotNone(event["play_id"])
        return event["data"]["music"]

    def loading(self, duration_ms, start=100):
        for ms in range(start, start + duration_ms, 100):
            self.frame(ms, "init")
            self.assertIsNone(self.sink.last("select")["data"]["music"])
        return start + duration_ms

    def check_detect(self, duration_ms, display="score"):
        expected = self.detect()
        end = self.loading(duration_ms)
        self.assertEqual(self.begin(end), expected)
        self.frame(end + 100, "play")
        score = 10 if display == "score" else None
        self.s.observe_live(SimpleNamespace(score_display=display, score=score, ex_score=1),
                            123456, 1, now=(end + 100)/1000)
        data = self.sink.last("play")["data"]
        self.assertEqual(data["music"], expected)
        self.assertEqual((data["score_display"], data["score"], data["ex_score"]), (display, score, 1))

    def test_normal_transition_4646_ms(self):
        self.check_detect(4646)

    def test_ex_transition_4699_ms(self):
        self.check_detect(4699, "ex_score")

    def test_short_transition(self):
        self.check_detect(1000)

    def test_no_title_no_guess(self):
        self.frame(0, "detect")
        self.assertIsNone(self.begin(self.loading(4699)))

    def test_explicit_select_miss_stays_empty(self):
        self.frame(0, "select")
        self.s.selection("OLD", self.difficulty, 19)
        self.frame(100, "select")
        self.s.selection()
        self.assertIsNone(self.begin(200))

    def test_no_stale_selection_in_long_init(self):
        self.frame(0, "select")
        self.s.selection("OLD", self.difficulty, 19)
        self.assertIsNone(self.begin(self.loading(4699)))

    def test_actual_capture_outage(self):
        self.detect()
        self.frame(100, "init")
        self.s.frame(False, now=2.2)
        self.assertIsNone(self.begin(2300))

    def test_different_spout_generation(self):
        self.detect()
        self.frame(100, "init")
        self.generation += 1
        self.assertIsNone(self.begin(200))

    def test_return_to_selection_cancels(self):
        self.detect()
        self.frame(100, "init")
        self.frame(300, "select")
        self.assertIsNone(self.begin(400))

    def test_new_detect_overrides(self):
        self.detect("OLD")
        self.frame(100, "init")
        self.frame(200, "detect")
        self.s.selection("NEW", self.difficulty, 19, "detect")
        self.assertEqual(self.begin(300)["title"], "NEW")

    def test_next_play_does_not_inherit(self):
        self.detect()
        self.assertEqual(self.begin(100)["title"], "CURRENT")
        self.frame(200, "select")
        self.assertIsNone(self.begin(300))


if __name__ == "__main__":
    unittest.main(verbosity=2)
