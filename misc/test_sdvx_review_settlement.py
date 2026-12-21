"""Result freshness and explicit chart-read failure regressions."""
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


class SettlementTests(StateCase):
    def case(self, age, added, raw_mode):
        self.begin()
        self.frame(0, "play", token=(1, 1))
        play_id = self.events.last("play")["play_id"]
        self.assertIsNotNone(play_id)
        self.frame(.25, raw_mode, token=(1, 2))
        self.assertEqual(self.events.last("result")["data"]["status"], "pending")

        # The app can complete its second matching read on a cached image.
        self.frame(.25 + age, raw_mode, token=(1, 2), sampled=.25)
        self.assertEqual(self.api.capture_ready, age < 1)
        row = NS(title="Z", difficulty=NS(name="exhaust"), level=17,
                 lamp=NS(name="clear"), grade="AAA+", score=9_876_543,
                 exscore=4321, detect_mode=NS(name=raw_mode))
        display = "score" if raw_mode == "result" else "ex_score"
        self.api.settled_result(row, added=added, score_display=display,
                                full_recognition=True, previous=(None, None, None),
                                updated=added)

        # Same generation, same result, no second database write or callback.
        for i in range(100):
            self.frame(.4 + age + i / 10, raw_mode, token=(1, 3 + i), registered=True)
        result = self.events.last("result")
        data = result["data"]
        self.assertEqual(data["status"], "confirmed" if added else "unavailable")
        keys = {
            (e["session_id"], e["data"]["confirmation_sequence"])
            for e in self.events.items
            if e["type"] == "result" and e["data"]["status"] == "confirmed"
        }
        if added:
            self.assertEqual(result["play_id"], play_id)
            self.assertEqual((data["score"], data["ex_score"], data["score_display"]),
                             (9_876_543, 4321, display))
            self.assertIsNotNone(data["confirmation_sequence"])
            self.assertEqual(keys, {(result["session_id"], data["confirmation_sequence"])})
        else:
            self.assertFalse(keys)
            self.assertIsNone(data["confirmation_sequence"])

    def test_before_timeout_control(self):
        for added in (True, False):
            self.case(.99, added, "result")

    def test_commit_during_short_stall(self):
        for mode in ("result", "result_exscore"):
            for age in (1., 1.1):
                with self.subTest(mode=mode, age=age):
                    self.case(age, True, mode)

    def test_rejected_insert_during_short_stall(self):
        for mode in ("result", "result_exscore"):
            with self.subTest(mode=mode):
                self.case(1.1, False, mode)


    def test_lost_source_never_attaches_old_save_to_new_play(self):
        self.begin()
        self.frame(0, "play", token=(1, 1))
        old = self.events.last("play")["play_id"]
        self.frame(.25, "result", token=(1, 2))
        self.api.frame(False, (2, 0), now=1.35)
        row = NS(detect_mode=NS(name="result"))
        self.api.settled_result(row, added=True, score_display="score",
                                full_recognition=True, previous=(None, None, None), updated=True)
        self.assertEqual(self.events.last("result")["data"]["status"], "unavailable")
        self.frame(1.45, "play", token=(2, 1))
        self.assertNotEqual(self.events.last("play")["play_id"], old)

    def test_only_processed_flag_cannot_claim_success(self):
        self.begin()
        self.frame(0, "play", token=(1, 1))
        self.frame(.2, "result", token=(1, 2))
        self.frame(.3, "result", token=(1, 3), registered=True)
        self.assertEqual(self.events.last("result")["data"]["status"], "unavailable")


class SelectionTests(StateCase):
    def unreadable(self):
        self.begin()
        self.frame(0, "select")
        self.api.selection("OLD", NS(name="exhaust"), 17)
        self.assertEqual(self.events.last("select")["data"]["music"]["title"], "OLD")
        for i in range(1, 101):
            # Fresh samples continue to arrive. This is not a capture outage.
            self.frame(i / 10, "select", token=None)
            self.assertTrue(self.api.capture_ready)
            self.api.selection()
        self.assertIsNone(self.events.last("select")["data"]["music"])

    def test_misses_do_not_revive_old_chart(self):
        for via_init in (False, True):
            with self.subTest(via_init=via_init):
                self.unreadable()
                if via_init:
                    self.frame(10.1, "init")
                self.frame(10.2, "play")
                self.assertIsNone(self.events.last("play")["data"]["music"])

    def test_valid_detect_takes_priority_control(self):
        self.unreadable()
        self.frame(10.1, "detect")
        self.api.selection("NEW", NS(name="exhaust"), 18, source="detect")
        self.frame(10.2, "play")
        self.assertEqual(self.events.last("play")["data"]["music"]["title"], "NEW")
