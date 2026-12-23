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

    def pending(self):
        self.go(400, "init")
        p = self.entered(950)
        self.assertEqual(p["data"]["music"], self.chart)
        self.go(2000, "init")
        self.go(4514, "result_exscore")
        r = self.sink.last("result")
        self.assertEqual((r["data"]["status"], r["play_id"]), ("pending", p["play_id"]))
        self.go(4733, "init")
        return p["play_id"]

    def confirm(self, delay, switch=False, outage=False, title="Synthetic", full=True, extra=178):
        ms = 4733+delay
        self.go(ms, "result_exscore", switch=switch, outage=outage)
        self.go(ms+extra, "result_exscore")
        row = NS(title=title, difficulty=NS(name="exhaust"), level=14, score=9123456,
                 exscore=2345, lamp=NS(name="clear"), grade="AAA", detect_mode=NS(name="result_exscore"))
        self.api.settled_result(row, added=True, score_display="ex_score", full_recognition=full,
                                previous=(None, None, None), updated=True)
        results = [e for e in self.sink.out if e["data"].get("status") == "confirmed"]
        self.assertEqual(len(results), 1)
        return results[0]

    def test_pending_short_control(self):
        pid = self.pending()
        r = self.confirm(800)
        self.assertEqual((r["play_id"], r["data"]["chart_changed"]), (pid, True))

    def test_pending_1530(self):
        pid = self.pending()
        r = self.confirm(1530)
        self.assertEqual((r["play_id"], r["data"]["chart_changed"]), (pid, True))

    def test_pending_long_resume_cannot_attach_another_title_or_fallback(self):
        for kwargs in ({"title": "Other"}, {"full": False}):
            with self.subTest(kwargs=kwargs):
                self.setUp()
                self.pending()
                r = self.confirm(1530, **kwargs)
                self.assertIsNone(r["play_id"])
                self.assertIsNone(r["data"]["chart_changed"])

    def test_pending_long_resume_rechecks_prior_result_evidence(self):
        self.go(400, "init")
        self.entered(950)
        self.go(2000, "init")
        self.go(4514, "result_exscore")
        self.api.observe_result_identity("Synthetic", NS(name="exhaust"), 9123457, NS(name="clear"))
        self.go(4733, "init")
        self.assertIsNone(self.confirm(1530)["play_id"])

    def test_pending_long_resume_confirm_after_original_deadline(self):
        self.pending()
        self.assertIsNone(self.confirm(1530, extra=5800)["play_id"])

    def test_load_clears_when_result_reaches_settlement(self):
        self.go(991, "init")
        self.go(1957, "result_exscore")
        row = NS(title="Other", difficulty=NS(name="exhaust"), level=14, score=9123456,
                 exscore=2345, lamp=NS(name="clear"), grade="AAA", detect_mode=NS(name="result_exscore"))
        self.api.settled_result(row, added=True, score_display="ex_score", full_recognition=True,
                                previous=(None, None, None), updated=True)
        self.go(2064, "init")
        self.assertIsNone(self.entered(5614)["data"]["music"])

    def test_pending_new_source(self):
        self.pending()
        self.assertIsNone(self.confirm(1530, switch=True)["play_id"])

    def test_pending_intervening_selection(self):
        self.pending()
        self.go(4900, "select")
        self.go(5000, "init")
        self.assertIsNone(self.confirm(1530)["play_id"])

    def test_pending_gap(self):
        self.pending()
        self.assertIsNone(self.confirm(2200, outage=True)["play_id"])

    def test_pending_past_original_bridge(self):
        self.pending()
        self.assertIsNone(self.confirm(7400)["play_id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
