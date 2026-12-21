"""Single high OCR observation recovery in both display modes."""
from types import SimpleNamespace as NS
import unittest

from src.developer_api_state import DeveloperApiState


class Events:
    def __init__(self):
        self.items = []

    def play_generation(self):
        return 1

    def submit(self, topic, event, **opts):
        self.items.append(event)
        return True

    def last(self, topic):
        return next(e for e in reversed(self.items) if e["type"] == topic)


class StateCase(unittest.TestCase):
    def begin(self):
        self.events = Events()
        self.api = DeveloperApiState(self.events)
        self.events.items.extend(event for _, event in self.api.initial())

    def frame(self, t, mode, *, token=None, sampled=None, registered=False):
        self.api.frame(True, token, sampled_at=t if sampled is None else sampled, now=t)
        self.api.transition(mode, handled=registered, now=t)


class RecoveryTests(StateCase):
    def exercise(self, mode, field, bad_frame):
        self.begin()
        first_id = None
        # The two true values rise together. One field alone is read too high
        # once. The following 100 fresh, consistent samples stay below the error.
        for i in range(bad_frame + 101):
            t = i / 10
            self.frame(t, "play")
            if i == 0:
                first_id = self.events.last("play")["play_id"]
                self.assertIsNotNone(first_id)
            normal, ex = 5_000_000 + i * 1000, 2000 + i
            observed = {"score": normal, "ex_score": ex}
            if i == bad_frame:
                if field == "score":
                    observed[field] = 9_000_000 if i == 0 else 5_360_000
                else:
                    observed[field] = 9000 if i == 0 else 2900
            self.api.observe_live(NS(score_display=mode, **observed), 10_000 + i * 100,
                                  self.events.play_generation(), now=t + .01)
            event = self.events.last("play")
            self.assertEqual(event["play_id"], first_id)
            data = event["data"]
            if i >= bad_frame + 5:
                good = "ex_score" if field == "score" else "score"
                self.assertEqual(data[good], observed[good])
        self.assertEqual((data["score"], data["ex_score"]), (normal, ex))
        self.assertTrue(data["score_valid"] and data["ex_score_valid"] and data["valid"])

    def test_recovers_after_overread_at_start(self):
        for mode in ("score", "ex_score"):
            for field in ("score", "ex_score"):
                with self.subTest(mode=mode, field=field):
                    self.exercise(mode, field, 0)

    def test_recovers_after_one_overread_during_play(self):
        for mode in ("score", "ex_score"):
            for field in ("score", "ex_score"):
                with self.subTest(mode=mode, field=field):
                    self.exercise(mode, field, 5)

    def test_flat_low_values_never_count_and_recovery_needs_distinct_growth(self):
        self.begin()
        values = (9_000_000, 1, 1, 1, 5_010_000, 5_020_000, 5_030_000)
        for i, value in enumerate(values):
            t = i / 10
            self.frame(t, "play")
            self.api.observe_live(NS(score_display="ex_score", score=value, ex_score=2000+i),
                                  10_000+i*100, self.events.play_generation(), now=t+.01)
            data = self.events.last("play")["data"]
            self.assertEqual(data["ex_score"], 2000+i)
            self.assertEqual(data["score"], value if i in (0, 6) else None)

    def test_increasing_lower_values_below_prior_supported_score_stay_missing(self):
        self.begin()
        values = (5_000_000, 5_001_000, 5_360_000, 10, 20, 30, 40, 5_004_000, 5_005_000, 5_006_000)
        for i, value in enumerate(values):
            t = i / 10
            self.frame(t, "play")
            self.api.observe_live(NS(score_display="score", score=value, ex_score=2000+i),
                                  10_000+i*100, self.events.play_generation(), now=t+.01)
            data = self.events.last("play")["data"]
            self.assertEqual(data["ex_score"], 2000+i)
            self.assertEqual(data["score"], value if i in (0, 1, 2, 9) else None)
