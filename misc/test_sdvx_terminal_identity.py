"""Synthetic state inputs timed from Windows observations (not image replay)."""
import unittest
from types import SimpleNamespace as NS
from misc.test_sdvx_developer_api_state import Sink, saved, result
from src.classes import clear_lamp
from src.developer_api_state import DeveloperApiState


class TerminalIdentityTests(unittest.TestCase):
    def start(self, *, chart=False, direct=False):
        self.sink = Sink()
        self.api = DeveloperApiState(self.sink)
        self.ms, self.mode, self.gen = -1000, "init", 1
        self.direct = direct
        if chart:
            self.go(-500, "detect")
            self.api.selection("Test", NS(name="exhaust"), 17, "detect")
        self.go(0, "play")
        self.pid = self.sink.last("play")["play_id"]

    def go(self, ms, mode, *, outage=False, changed=False):
        def frame(at, mode):
            token = None if getattr(self, "direct", False) else (self.gen, at)
            self.api.frame(True, token, sampled_at=at/1000, now=at/1000)
            self.api.transition(mode, now=at/1000)
        if not outage:
            for at in range(self.ms+100, ms, 100):
                frame(at, self.mode)
        if changed:
            self.gen += 1
        frame(ms, mode)
        self.ms, self.mode = ms, mode

    def ids(self):
        return {e["play_id"] for e in self.sink.messages if e["type"] == "play" and e["data"]["active"]}

    def test_windows_obs_terminal_return(self):
        self.start()
        self.go(644, "init")
        self.go(3276, "play")
        self.go(8634, "init")
        self.assertEqual(self.ids(), {self.pid})
        self.go(9945, "result_exscore")
        self.assertEqual(self.sink.last("result")["play_id"], self.pid)
        self.go(10686, "result_exscore")
        saved(self.api)
        saved(self.api)
        self.assertEqual([e["play_id"] for e in self.sink.confirms()], [self.pid])

    def test_direct_full_timeline_exceeds_original_bridge(self):
        self.start(chart=True, direct=True)
        self.go(1078, "init")
        self.go(3714, "play")
        self.go(8861, "init")
        self.go(11377, "result_exscore")
        self.assertEqual(self.ids(), {self.pid})
        self.assertIsNone(self.sink.last("result")["play_id"])
        self.assertEqual(self.sink.last("result")["data"]["status"], "pending")
        # A real database settlement can still be confirmed, but a result
        # beyond the correlation window must not claim the old play ID.
        saved(self.api)
        self.assertEqual(len(self.sink.confirms()), 1)
        self.assertIsNone(self.sink.confirms()[0]["play_id"])

    def test_result_bridge_exact_boundary_not_renewed_by_return(self):
        for elapsed in (9999, 10000, 10001):
            with self.subTest(elapsed=elapsed):
                self.start(direct=True)
                self.go(1078, "init")
                self.go(3714, "play")
                self.go(8861, "init")
                self.go(1078 + elapsed, "result")
                self.assertEqual(self.ids(), {self.pid})
                self.assertEqual(self.sink.last("result")["play_id"],
                                 self.pid if elapsed <= 10000 else None)

    def test_direct_terminal_and_short_controls(self):
        for gap in (321, 436, 2636):
            with self.subTest(gap=gap):
                self.start(chart=True)
                self.go(644, "init")
                self.go(644+gap, "play")
                self.go(644+gap+1500, "result")
                self.assertEqual(self.ids(), {self.pid})
                self.assertEqual(self.sink.last("result")["play_id"], self.pid)

    def test_explicit_retry_or_new_chart(self):
        for mode in ("detect", "select", "result"):
            with self.subTest(mode=mode):
                self.start(chart=True)
                self.go(644, "init")
                self.go(1500, mode)
                if mode == "result":
                    saved(self.api)
                elif mode == "detect":
                    self.api.selection("Test", NS(name="exhaust"), 17, "detect")
                else:
                    self.api.selection("Other", NS(name="maximum"), 18, "select")
                self.go(1700, "init")
                self.go(3276, "play")
                self.assertNotEqual(self.sink.last("play")["play_id"], self.pid)

    def test_disconnected_or_same_name_new_generation(self):
        for options in ({"outage": True}, {"changed": True}):
            with self.subTest(options=options):
                self.start()
                self.go(644, "init")
                self.go(3276, "play", **options)
                self.assertNotEqual(self.sink.last("play")["play_id"], self.pid)

    def test_ambiguity_deadline_not_renewed_by_flashes(self):
        self.start()
        self.go(644, "init")
        self.go(3276, "play")
        self.go(5000, "init")
        self.go(8000, "play")
        self.assertEqual(self.ids(), {self.pid})
        self.go(10645, "play")
        self.assertEqual(len(self.ids()), 2)

    def test_track_crash_result_and_abort_are_distinct(self):
        # A failed chart with an actual result is still an original play.
        self.start()
        self.go(644, "init")
        self.go(3276, "play")
        self.go(5000, "result")
        failed = result()
        failed.lamp = clear_lamp.played
        saved(self.api, failed)
        self.assertEqual(self.sink.confirms()[0]["play_id"], self.pid)
        self.assertEqual(self.sink.confirms()[0]["data"]["lamp"], "played")
        # An abort to selection without settlement does not synthesize a result.
        self.start()
        self.go(644, "init")
        self.go(3276, "play")
        self.go(4000, "select")
        self.assertEqual(self.sink.confirms(), [])
        self.go(4300, "detect")
        self.go(9000, "play")
        self.assertNotEqual(self.sink.last("play")["play_id"], self.pid)
