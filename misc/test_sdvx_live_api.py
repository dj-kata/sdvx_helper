"""ライブスコアの購読・取得制御。実画面の校正試験とは別。"""
import ast
import asyncio
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from websockets.asyncio.client import connect

from misc.test_sdvx_developer_api_state import NONE_BEST, ROOT, Sink, result, tick
from src.classes import detect_mode
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


def reading(mode="score", score=6512345, ex=3210):
    return NS(score_display=mode, score=score, ex_score=ex)


class DemandSink(Sink):
    generation = None

    def play_generation(self):
        return self.generation


class LiveStateTests(unittest.TestCase):
    def test_independent_scores_and_capture_time_in_both_modes(self):
        for mode in ("score", "ex_score"):
            with self.subTest(mode=mode):
                sink = DemandSink()
                sink.generation = 4
                s = DeveloperApiState(sink)
                tick(s, "play", 0)
                s.observe_live(reading(mode), 10000, 4, now=.01)
                d = sink.last("play")["data"]
                self.assertEqual((d["score_display"], d["score"], d["ex_score"]),
                                 (mode, 6512345, 3210))
                self.assertTrue(d["valid"])
                tick(s, "play", .1)
                s.observe_live(reading(mode, ex=None), 10100, 4, now=.11)
                d = sink.last("play")["data"]
                self.assertEqual((d["score_valid"], d["ex_score_valid"], d["valid"],
                                  d["ex_score"], d["observed_at_ms"]), (True, False, False, None, 10100))
                tick(s, "play", .2)
                s.observe_live(reading(None), 10200, 4, now=.21)
                d = sink.last("play")["data"]
                self.assertIsNone(d["score"])
                self.assertIsNone(d["ex_score"])
                self.assertIsNone(d["observed_at_ms"])
                self.assertFalse(d["valid"])

    def test_capture_outage_and_subscription_change_clear_old_observation(self):
        sink = DemandSink()
        sink.generation = 1
        state = DeveloperApiState(sink)
        tick(state, "play", 0)
        state.observe_live(reading(), 1, 1, now=.1)
        self.assertTrue(sink.last("play")["data"]["valid"])
        sink.generation = 2
        tick(state, "play", .2)
        self.assertFalse(sink.last("play")["data"]["valid"])
        state.observe_live(reading(), 2, 1, now=.21)
        self.assertFalse(sink.last("play")["data"]["valid"])
        state.observe_live(reading(), 2, 2, now=.22)
        self.assertTrue(sink.last("play")["data"]["valid"])
        state.frame(False, now=.4)
        self.assertFalse(sink.last("play")["data"]["valid"])

    def test_four_display_combinations_confirm_same_play(self):
        for play_display in ("score", "ex_score"):
            for result_display in ("score", "ex_score"):
                with self.subTest(play=play_display, result=result_display):
                    sink = DemandSink()
                    sink.generation = 1
                    state = DeveloperApiState(sink)
                    tick(state, "play", 0)
                    old = sink.last("play")["play_id"]
                    state.observe_live(reading(play_display), 1000, 1, now=.01)
                    self.assertEqual(sink.last("play")["data"]["score_display"], play_display)
                    state.observe_live(reading(None), 1001, 1, now=.02)
                    self.assertFalse(sink.last("play")["data"]["valid"])
                    state.observe_live(reading(play_display), 1002, 1, now=.03)
                    self.assertTrue(sink.last("play")["data"]["valid"])
                    mode = detect_mode.result if result_display == "score" else detect_mode.result_exscore
                    tick(state, mode.name, .1)
                    self.assertFalse(sink.last("play")["data"]["active"])
                    state.settled_result(result(mode=mode), added=True, score_display=result_display,
                                         full_recognition=True, previous=NONE_BEST, updated=True)
                    confirmed = sink.confirms()[0]
                    self.assertEqual(confirmed["play_id"], old)
                    self.assertEqual((confirmed["data"]["score"], confirmed["data"]["ex_score"]),
                                     (9876543, 4321))
                    self.assertEqual(confirmed["data"]["score_display"], result_display)

    def test_jump_rejected_and_normal_values_can_resume(self):
        sink = DemandSink()
        sink.generation = 1
        state = DeveloperApiState(sink)
        tick(state, "play", 0)
        state.observe_live(reading(score=10_000, ex=12), 1000, 1, now=.01)
        state.observe_live(reading(score=9_000_000, ex=15), 1100, 1, now=.1)
        self.assertEqual(sink.last("play")["data"]["ex_score"], 15)
        self.assertIsNone(sink.last("play")["data"]["score"])
        state.observe_live(reading(score=20_000, ex=17), 1200, 1, now=.2)
        self.assertEqual(sink.last("play")["data"]["score"], 20_000)
        self.assertTrue(sink.last("play")["data"]["valid"])


class OCRGateTests(unittest.TestCase):
    def test_no_calibration_no_subscriber_reused_and_unoriented_samples(self):
        source = ROOT / "sdvx_helper.pyw"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_read_developer_play")
        ns = dict(monotonic=lambda: 10.1, time_ns=lambda: 10_100_000_000)
        exec(compile(ast.Module([node], type_ignores=[]), str(source), "exec"), ns)
        hook = ns[node.name]
        api = Mock()
        win = Mock(_developer_play_reader=None)
        hook(win, api, True, 10.0)
        api.transport.play_generation.assert_not_called()
        win._developer_play_reader = Mock()
        api.transport.play_generation.return_value = None
        hook(win, api, True, 10.0)
        win._developer_play_reader.read.assert_not_called()
        api.transport.play_generation.return_value = 3
        hook(win, api, False, 10.0)
        win._developer_play_reader.read.assert_not_called()
        win.screen_reader.get_orientation.return_value = None
        hook(win, api, True, 10.0)
        win._developer_play_reader.read.assert_called_once_with(None)
        self.assertAlmostEqual(api.observe_live.call_args.args[1], 10_000, delta=1)


class RealSubscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_gets_no_value_from_previous_demand(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        async def read(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 2))
        try:
            async with asyncio.timeout(5):
                while not server.bound_port:
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics="
                tick(state, "play", 0)
                async with connect(url+"result", proxy=None) as result_only:
                    await read(result_only)
                    self.assertIsNone(server.play_generation())
                    async with connect(url+"play", proxy=None) as live:
                        self.assertIsNone((await read(live))["data"]["score"])
                        epoch = server.play_generation()
                        state.observe_live(reading(), 2000, epoch, now=.1)
                        self.assertEqual((await read(live))["data"]["score"], 6512345)
                    while server.play_generation() is not None:
                        await asyncio.sleep(.01)
                    async with connect(url+"play", proxy=None) as live:
                        self.assertNotEqual(server.play_generation(), epoch)
                        first = await read(live)
                        self.assertTrue(first["data"]["active"])
                        self.assertIsNone(first["data"]["score"])
                        state.observe_live(reading(), 2001, epoch, now=.2)
                        state.observe_live(reading(score=6512346), 2002, server.play_generation(), now=.3)
                        fresh = await read(live)
                        self.assertEqual(fresh["data"]["score"], 6512346)
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
