"""External review probes for dj-kata/sdvx_helper #66 at dd2d0ff.

Run from the repository root with the dependencies used for misc tests.
The schedule and synthetic chart come from #66's own retry fixture.
This file never reads player data. No screen images or local DB are needed.
"""
import ast
import asyncio
import json
import logging
import unittest
from time import time_ns
from types import SimpleNamespace
from unittest.mock import Mock, patch

from websockets.asyncio.client import connect

from misc.test_sdvx_developer_api_state import ROOT, result_hook
from misc.test_sdvx_late_completion import Episode, save_via_app
from misc.test_sdvx_live_api import reading
from misc.test_sdvx_retry_flash import retry
from src.classes import clear_lamp, detect_mode
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


class CaptureEpisode(Episode):
    def __init__(self, *, lead_ms=0, blank_first=False, partial=None, direct=True):
        self.lead_ms = lead_ms
        self.blank_first = blank_first
        self.partial = partial
        self.flash_seen = False
        self.clock_case_count = 0
        super().__init__(direct=direct)

    def step(self, ms, screen, sample=None):
        # Vary only the first init -> play tick after the short result.
        if self.flash_seen and not self.clock_case_count and self.screen == "init" and screen == "play":
            self.clock_case_count += 1
            assert self.time < ms - self.lead_ms
            captured = (ms - self.lead_ms) / 1000
            decision = ms / 1000
            token = None if self.direct else (self.token_gen, ms)
            assert self.s.frame(True, token, sampled_at=captured, now=(captured + decision) / 2)
            self.s.transition(screen, now=decision)
            if self.blank_first:
                sample = reading(None, None, None)
            self.s.observe_live(sample, 100_000 + ms - self.lead_ms, self.sink.play_generation(),
                                sampled_at=captured, now=decision + 0.001)
            self.time, self.screen = ms, screen
            return
        super().step(ms, screen, sample)
        if screen == "result_exscore" and not self.flash_seen:
            self.flash_seen = True
            if self.partial is not None:
                self.partial_read(self.partial)

    def partial_read(self, data):
        # Exercise the production early-return path, not a direct call to
        # observe_result_identity(). Missing lamp/score precludes persistence.
        mode = detect_mode.result_exscore
        w = Mock(current_mode=mode, config=SimpleNamespace(result_image_cache_enabled=False),
                 _result_registered=False, result_data_pre=None, result_timestamp=1)
        w._developer_api_state = self.s
        w._result_data_key.return_value = (None,) * 6
        w.screen_reader.read_from_result.return_value = dict(
            dict(title=None, difficulty=self.row.difficulty, score=None, exscore=None,
                 lamp=None, detect_mode=mode), **data)
        hook = result_hook((ROOT / "sdvx_helper.pyw").read_text(encoding="utf-8"))
        hook.__globals__.setdefault("logger", logging.getLogger("review"))
        hook(w)
        w.screen_reader.read_from_result.assert_called_once()
        w.result_database.add.assert_not_called()


class RetryClockTests(unittest.TestCase):
    def check(self, e, linked=True, **options):
        old, new = retry(e, **options)
        self.assertEqual(e.clock_case_count, 1)
        self.assertNotEqual(old, new)
        self.assertFalse(e.confirmed())
        self.assertIsNone(e.sink.last("result")["play_id"])
        plays = [m for m in e.sink.messages if m["type"] == "play" and m["play_id"] == new]
        self.assertTrue(plays)
        self.assertTrue(all(m["data"]["music"] is None for m in plays))
        e.s.observe_result_identity(e.row.title, e.row.difficulty, e.row.score, e.row.lamp)
        e.save(32500)
        e.save(32600)
        self.assertEqual([m["play_id"] for m in e.confirmed()], [new if linked else None])

    def test_same_time_control(self):
        self.check(CaptureEpisode())

    def test_one_ms_capture_lead(self):
        self.check(CaptureEpisode(lead_ms=1))

    def test_fifty_ms_capture_lead(self):
        self.check(CaptureEpisode(lead_ms=50))

    def test_spout_fresh_token(self):
        self.check(CaptureEpisode(lead_ms=50, direct=False))

    def test_first_frame_unclassified_next_tick_zero(self):
        # Recheck a truly fresh zero 100 ms later. Never use the blank as 0.
        self.check(CaptureEpisode(lead_ms=50, blank_first=True))

    def test_conflicting_title_only(self):
        self.check(CaptureEpisode(partial={"title": "Other synthetic chart"}), linked=False)

    def test_score_without_lamp(self):
        self.check(CaptureEpisode(partial={"score": 432100}), linked=False)

    def test_no_zero_is_not_proof(self):
        self.check(CaptureEpisode(lead_ms=50), linked=False, change="no_zero")

    def test_generation_change(self):
        self.check(CaptureEpisode(lead_ms=50), linked=False, change="late_generation")

    def test_expired_from_original_departure(self):
        self.check(CaptureEpisode(lead_ms=50), linked=False, growth=5401)


# In addition to the review's state-level probes, exercise the application's
# actual OCR handoff. The capture, classification, read and publication times
# advance separately; only the image/reader and virtual clock are synthetic.
class AppClockEpisode(Episode):
    def __init__(self, sink=None, *, state=None, direct=True, lead_ms=50, blank_first=False):
        self.lead_ms = lead_ms
        self.blank_first = blank_first
        self.flash_seen = False
        self.clock_case_count = 0
        self.reader = Mock()
        self.window = Mock(_developer_play_reader=self.reader)
        self.window.screen_reader.get_orientation.return_value = True
        self.window._developer_play_diagnostics = None
        source = ROOT / "sdvx_helper.pyw"
        node = next(n for n in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                    if isinstance(n, ast.FunctionDef) and n.name == "_read_developer_play")
        self.scope = {}
        exec(compile(ast.Module([node], type_ignores=[]), str(source), "exec"), self.scope)
        self.read_hook = self.scope[node.name]
        super().__init__(sink, state=state, direct=direct)

    def capture(self, ms, screen, sample=None, *, lead_ms=0, token=None,
                ready=True, captured=None, finish=None):
        decision = ms / 1000
        if captured is None:
            captured = (ms - lead_ms) / 1000
        if token is None and not self.direct:
            token = (self.token_gen, ms)
        # Same ordering as MainWindow.main_loop, including separate frame
        # and mode times and the real _read_developer_play entry point.
        fresh = self.s.frame(ready, token, sampled_at=captured, now=decision)
        self.s.transition(screen, now=decision)
        if screen == "play" and sample is not None:
            self.reader.read.return_value = sample
            finished = decision + .002 if finish is None else finish
            self.scope["monotonic"] = Mock(side_effect=(decision + .001, finished))
            self.scope["time_ns"] = lambda: int((100 + decision + .001) * 1_000_000_000)
            original = self.s.observe_live
            # State receives the same virtual clock as the app, while its
            # transport deadline uses real monotonic time (as in replay).
            with patch.object(self.s, "observe_live", side_effect=lambda *a, **kw:
                              original(*a, **{"now": finished + .001, **kw})):
                self.read_hook(self.window, self.s, fresh, captured)
        self.time, self.screen = ms, screen
        return fresh

    def step(self, ms, screen, sample=None):
        lead = 0
        if (self.flash_seen and not self.clock_case_count
                and self.screen == "init" and screen == "play"):
            self.clock_case_count += 1
            lead = self.lead_ms
            if self.blank_first:
                sample = reading(None, None, None)
        self.capture(ms, screen, sample, lead_ms=lead)
        if screen == "result_exscore":
            self.flash_seen = True

    def before_retry_start(self):
        self.go(-50, "detect")
        self.s.selection(self.row.title, self.row.difficulty, self.row.level, "detect")
        self.go(0, "play", reading("score", 210000, 100))
        self.go(150, "play", reading(None, None, None))
        self.go(1500, "init")
        self.go(2600, "result_exscore")
        self.go(2825, "init")
        self.go(5900, "init")
        assert self.s._retry_probe is not None


class AppClockRegressionTests(unittest.TestCase):
    def test_app_handoff_leads_and_unreadable_first_frame(self):
        for lead, blank, direct in ((0, False, True), (1, False, True),
                                    (50, False, False), (50, True, True)):
            with self.subTest(lead=lead, blank=blank, direct=direct):
                e = AppClockEpisode(lead_ms=lead, blank_first=blank, direct=direct)
                old, new = retry(e)
                self.assertNotEqual(old, new)
                self.assertEqual(e.clock_case_count, 1)
                self.assertFalse(e.confirmed())
                self.assertIsNone(e.sink.last("result")["play_id"])
                self.assertTrue(all(m["data"]["music"] is None for m in e.sink.messages
                                    if m["type"] == "play" and m["play_id"] == new))
                e.s.observe_result_identity(e.row.title, e.row.difficulty, e.row.score, e.row.lamp)
                e.save(32500)
                e.save(32600)
                self.assertEqual([m["play_id"] for m in e.confirmed()], [new])

    def test_no_evidence_without_fresh_capture_or_after_expiry(self):
        for scenario in ("missing", "expired", "reused", "reversed", "nonzero",
                         "generation", "source", "zero_late"):
            with self.subTest(scenario=scenario):
                e = AppClockEpisode(direct=False)
                e.before_retry_start()
                zero = reading("score", 0, 0)
                if scenario == "missing":
                    e.capture(6000, "play", zero, ready=False)
                elif scenario == "expired":
                    e.capture(6000, "play", zero, lead_ms=50, finish=6.951)
                elif scenario == "reused":
                    count = e.reader.read.call_count
                    e.capture(6000, "play", zero, token=(e.token_gen, 5900), captured=5.9)
                    self.assertEqual(e.reader.read.call_count, count)
                elif scenario == "reversed":
                    e.capture(6000, "play", zero, captured=5.89)
                elif scenario == "nonzero":
                    e.capture(6000, "play", reading("score", 6000, 4), lead_ms=50)
                elif scenario == "generation":
                    e.sink.generation += 1
                    e.capture(6000, "play", zero, lead_ms=50)
                elif scenario == "source":
                    e.token_gen += 1
                    e.capture(6000, "play", zero, lead_ms=50)
                else:
                    blank = reading(None, None, None)
                    e.capture(6000, "play", blank, lead_ms=50)
                    for ms in range(6100, 7000, 100):
                        e.capture(ms, "play", blank)
                    e.capture(7000, "play", zero)
                self.assertIsNone(e.s._retry_probe)
                # A later fresh reset may not resurrect a discarded probe.
                e.capture(7100, "play", zero)
                e.capture(7200, "play", reading("score", 6000, 4))
                e.capture(7300, "play", reading("score", 14000, 9))
                self.assertIsNone(e.s._retry_probe)

    def test_blank_is_not_zero_and_reuse_cannot_supply_growth(self):
        e = AppClockEpisode(direct=False)
        e.before_retry_start()
        e.capture(6000, "play", reading(None, None, None), lead_ms=50)
        probe = e.s._retry_probe
        self.assertIsNotNone(probe)
        self.assertIsNone(probe.previous)
        self.assertIsNone(e.sink.last("play")["data"]["score"])
        self.assertIsNone(e.sink.last("play")["data"]["ex_score"])
        e.capture(6100, "play", reading("score", 0, 0))
        self.assertEqual(probe.previous, (0, 0))
        e.capture(6200, "play", reading("score", 6000, 4))
        count = e.reader.read.call_count
        e.capture(6300, "play", reading("score", 14000, 9), token=(e.token_gen, 6200), captured=6.2)
        self.assertEqual(e.reader.read.call_count, count)
        self.assertFalse(probe.verified)
        self.assertEqual(probe.previous, (6000, 4))
        e.capture(6400, "play", reading("score", 14000, 9))
        self.assertTrue(probe.verified)
        self.assertEqual(probe.started, 6.0)
        self.assertEqual(probe.departure, 1.5)

    def test_prior_init_frame_cannot_be_reused_for_start(self):
        e = AppClockEpisode()
        e.before_retry_start()
        # Deliberately omit frame(): the last image belonged to init.
        e.s.transition("play", now=6.0)
        self.assertIsNone(e.s._retry_probe)
        e.capture(6100, "play", reading("score", 0, 0))
        self.assertIsNone(e.s._retry_probe)

    def test_configured_input_change_clears_retry(self):
        e = AppClockEpisode()
        e.s.sync_capture_input({"capture_method":"direct_window", "direct_capture_title":"A"}, now=-.1)
        e.before_retry_start()
        e.capture(6000, "play", reading("score", 0, 0), lead_ms=50)
        self.assertIsNotNone(e.s._retry_probe)
        e.s.sync_capture_input({"capture_method":"direct_window", "direct_capture_title":"B"}, now=6.05)
        e.capture(6100, "play", reading("score", 0, 0))
        self.assertIsNone(e.s._retry_probe)

    def test_direct_repeated_observation_cannot_supply_growth(self):
        e = AppClockEpisode()
        e.before_retry_start()
        e.capture(6000, "play", reading("score", 0, 0), lead_ms=50)
        # Artificial bypass of main_loop: without another frame, a second
        # observation cannot count as evidence even if the score increases.
        e.s.observe_live(reading("score", 6000, 4), 106001, 1, sampled_at=5.95, now=6.01)
        self.assertIsNone(e.s._retry_probe)

    def test_result_partials_default_lamp_and_ex_only(self):
        for partial, linked in (({"lamp": clear_lamp.played}, True),
                                ({"title": "Other", "lamp": clear_lamp.played}, False),
                                ({"exscore": 0}, False),
                                ({"lamp": clear_lamp.uc}, False),
                                ({}, True)):
            with self.subTest(partial=partial):
                RetryClockTests.check(self, CaptureEpisode(lead_ms=50, partial=partial), linked=linked)

    def test_uc_diagnostic_result_read_preserves_strict_correlation(self):
        e = Episode()
        e.row.lamp = clear_lamp.uc
        e.row.score += 5935
        blank = reading(None, None, None)
        e.go(0, "init")
        for start, end in ((2400, 2510), (2630, 3500), (3610, 3730), (3940, 7990)):
            e.go(start, "play", blank)
            e.go(end, "init", fill=blank)
        e.pending(15450)
        mode = e.row.detect_mode
        w = Mock(current_mode=mode, config=SimpleNamespace(result_image_cache_enabled=False),
                 _result_registered=False, result_data_pre=None, result_timestamp=1)
        w._developer_api_state = e.s
        diag = w._chart_detect_diagnostics = Mock(result_enabled=True)
        diag.capture_context.return_value = {}
        w._result_data_key.return_value = (e.row.title, e.row.difficulty, e.row.score,
                                            e.row.exscore, e.row.lamp, mode)
        w.screen_reader.read_from_result.return_value = dict(title=e.row.title,
            difficulty=e.row.difficulty, score=e.row.score, exscore=e.row.exscore,
            lamp=e.row.lamp, detect_mode=mode)
        hook = result_hook((ROOT / "sdvx_helper.pyw").read_text(encoding="utf-8"))
        # result_hook extracts one AST method, so supply its production
        # module's real time_ns import for this diagnostic-only branch.
        hook.__globals__["time_ns"] = time_ns
        hook(w)
        diag.record_result.assert_called_once()
        entry = diag.record_result.call_args.args[0]
        self.assertEqual(entry["phase"], "result_read")
        self.assertEqual(entry["correlation"], dict(elapsed_ms=15450, late_candidate=False,
            discarded="incomplete_first_return", accepted_score_matches=False, accepted_ex_matches=True))
        w.result_database.add.assert_not_called()
        e.save(15680)
        self.assertEqual([m["play_id"] for m in e.confirmed()], [None])

    def test_save_rejection_after_valid_retry(self):
        e = AppClockEpisode(lead_ms=50)
        retry(e)
        e.s.observe_result_identity(e.row.title, e.row.difficulty, e.row.score, e.row.lamp)
        e.save(32500, added=False)
        self.assertFalse(e.confirmed())
        self.assertEqual(e.sink.last("result")["data"]["status"], "unavailable")


class AppClockWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_websocket_and_sqlite_with_capture_lead(self):
        for blank, partial in ((False, None), (True, None), (False, {"title": "Other"})):
            with self.subTest(blank=blank, partial=partial):
                server = DeveloperApiServer(0)
                state = DeveloperApiState(server)
                server.start(state.initial())
                try:
                    async with asyncio.timeout(10):
                        while not server.bound_port:
                            await asyncio.sleep(.01)
                        url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play,result"
                        async with connect(url, proxy=None) as peer:
                            await peer.recv()
                            await peer.recv()
                            e = AppClockEpisode(server, state=state, direct=False,
                                                lead_ms=50, blank_first=blank)
                            if partial is not None:
                                original = e.step
                                def step(ms, screen, sample=None):
                                    original(ms, screen, sample)
                                    if ms == 2600 and screen == "result_exscore":
                                        CaptureEpisode.partial_read(e, partial)
                                e.step = step
                            old, new = retry(e)
                            e.go(32500, "result")
                            off = save_via_app(e, enabled=False)
                            on = save_via_app(e, enabled=True)
                            self.assertEqual(off, on)
                            self.assertEqual(len(on[0]), 1)
                            e.go(32700, "init")
                            results = []
                            while len(results) < 5:
                                event = json.loads(await peer.recv())
                                pid, data = event["play_id"], event["data"]
                                if event["type"] == "result":
                                    results.append((data["status"], pid))
                                elif pid == new:
                                    self.assertIsNone(data["music"])
                            self.assertEqual(results, [("pending", old), ("inactive", None),
                                ("pending", None), ("confirmed", new if partial is None else None),
                                ("inactive", None)])
                finally:
                    self.assertTrue(await asyncio.to_thread(server.stop, 3))


if __name__ == "__main__":
    unittest.main(verbosity=2)
