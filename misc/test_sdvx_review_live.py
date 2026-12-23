import asyncio
import json
from types import SimpleNamespace as NS
import unittest

from websockets.asyncio.client import connect

from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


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


def tick(state, mode, t, token=None, sampled=None):
    fresh = state.frame(True, token, sampled_at=t if sampled is None else sampled, now=t)
    state.transition(mode, now=t)
    return fresh


def observe(state, mode, normal, ex, t):
    sample = NS(score_display=mode, score=normal, ex_score=ex)
    state.observe_live(sample, 10000 + round(t * 1000), state.transport.play_generation(), now=t)


class LiveTests(unittest.TestCase):
    def test_guard_after_interruption(self):
        for gap in ("no_gap", "unknown", "init", "switch"):
            with self.subTest(gap=gap):
                sink = Sink()
                state = DeveloperApiState(sink)
                tick(state, "play", 0)
                observe(state, "score", 5_000_000, 2000, .01)
                first = sink.last("play")
                self.assertTrue(first["data"]["valid"])
                if gap == "unknown":
                    tick(state, "play", .1)
                    observe(state, None, None, None, .11)
                elif gap == "init":
                    tick(state, "init", .1)
                if gap in ("unknown", "init"):
                    self.assertIsNone(sink.last("play")["data"]["observed_at_ms"])
                tick(state, "play", .2)
                mode = "ex_score" if gap == "switch" else "score"
                observe(state, mode, 1, 1, .21)
                event = sink.last("play")
                self.assertEqual(first["play_id"], event["play_id"])
                d = event["data"]
                self.assertEqual((d["score"], d["ex_score"], d["observed_at_ms"]), (None, None, None))
                self.assertFalse(d["score_valid"] or d["ex_score_valid"] or d["valid"])
                tick(state, "play", .3)
                observe(state, mode, 5_001_000, 2001, .31)
                self.assertTrue(sink.last("play")["data"]["valid"])


    def test_no_regression_from_repeated_readings_across_mode_switch_and_reconnect(self):
        sink = Sink()
        state = DeveloperApiState(sink)
        tick(state, "play", 0)
        observe(state, "ex_score", 5_000_000, 2000, .01)
        for t in (.1, .2, .3, .4):
            tick(state, "play", t)
            observe(state, "score", 1, 1, t + .01)
            self.assertIsNone(sink.last("play")["data"]["score"])
        tick(state, "play", .5)
        observe(state, "score", None, 2001, .51)
        self.assertEqual(sink.last("play")["data"]["ex_score"], 2001)
        tick(state, "select", .6)
        tick(state, "play", .7)
        observe(state, "score", 1, 1, .71)
        self.assertTrue(sink.last("play")["data"]["valid"])

    def test_expired_at_ocr_entry_or_exit_invalidates_previous_values(self):
        import ast
        from pathlib import Path
        from unittest.mock import Mock
        source = Path(__file__).resolve().parents[1] / "sdvx_helper.pyw"
        node = next(n for n in ast.walk(ast.parse(source.read_text()))
                    if isinstance(n, ast.FunctionDef) and n.name == "_read_developer_play")
        for clocks, calls in (((1.,), 0), ((.999, 1.), 1)):
            with self.subTest(clocks=clocks):
                clock = iter(clocks)
                scope = dict(monotonic=lambda: next(clock), time_ns=lambda: 10_000_000_000)
                exec(compile(ast.Module([node], type_ignores=[]), str(source), "exec"), scope)
                sink = Sink()
                state = DeveloperApiState(sink)
                tick(state, "play", 0)
                observe(state, "score", 5_000_000, 2000, .01)
                win = Mock()
                scope[node.name](win, state, True, 0)
                self.assertEqual(win._developer_play_reader.read.call_count, calls)
                self.assertFalse(sink.last("play")["data"]["valid"])
                self.assertIsNone(sink.last("play")["data"]["observed_at_ms"])


class ReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_before_next_gui_frame(self):
        async with asyncio.timeout(8):
            await self._reconnect_before_next_gui_frame()

    async def _reconnect_before_next_gui_frame(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        try:
            async with asyncio.timeout(6):
                while not server.bound_port:
                    self.assertFalse(server.start_error, server.start_error)
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play"
                tick(state, "play", 0)
                async with connect(url, proxy=None) as ws:
                    initial = json.loads(await ws.recv())
                    observe(state, "score", 10001, 15, .1)
                    live = json.loads(await ws.recv())
                    self.assertEqual(live["data"]["score"], 10001)
                    self.assertGreater(live["sequence"], initial["sequence"])
                    generation = server.play_generation()
                    async with connect(url, proxy=None) as second:
                        self.assertEqual(json.loads(await second.recv()), live)
                    self.assertEqual(server.play_generation(), generation)
                    await ws.send('{"type":"request_snapshot"}')
                    self.assertEqual(json.loads(await ws.recv()), live)
                while server.play_generation() is not None:
                    await asyncio.sleep(.005)
                # No state.frame call between the last disconnect and new subscription.
                async with connect(url, proxy=None) as ws:
                    resumed = json.loads(await ws.recv())
                    self.assertEqual(resumed["session_id"], live["session_id"])
                    self.assertEqual(resumed["play_id"], live["play_id"])
                    self.assertTrue(resumed["data"]["active"])
                    for key in ("score", "ex_score", "observed_at_ms"):
                        self.assertIsNone(resumed["data"][key])
                    self.assertGreater(resumed["sequence"], live["sequence"])
                    await ws.send('{"type":"request_snapshot"}')
                    self.assertEqual(json.loads(await ws.recv()), resumed)
                    state.observe_live(NS(score_display="score", score=123, ex_score=1),
                                       10199, generation, now=.199)
                    observe(state, "score", 10002, 16, .2)
                    item = json.loads(await ws.recv())
                    self.assertEqual(item["data"]["score"], 10002)
                    self.assertGreater(item["sequence"], resumed["sequence"])
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))


class RestartTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_port_restart_is_new_session(self):
        async with asyncio.timeout(6):
            prior = None
            port = 0
            for _ in range(2):
                server = DeveloperApiServer(port)
                state = DeveloperApiState(server)
                server.start(state.initial())
                try:
                    while not server.bound_port:
                        self.assertFalse(server.start_error, server.start_error)
                        await asyncio.sleep(.01)
                    port = server.bound_port
                    url = f"ws://127.0.0.1:{port}/api/v1?topics=play"
                    async with connect(url, proxy=None) as ws:
                        first = json.loads(await ws.recv())
                        self.assertIsNone(first["data"]["score"])
                        self.assertNotEqual(first["session_id"], prior)
                        prior = first["session_id"]
                        tick(state, "play", 0)
                        await ws.recv()
                        observe(state, "score", 5000, 15, .1)
                        self.assertEqual(json.loads(await ws.recv())["data"]["score"], 5000)
                finally:
                    self.assertTrue(await asyncio.to_thread(server.stop, 2))
