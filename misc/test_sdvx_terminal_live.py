"""A blank return must not mint an ID; real OCR evidence can resolve it."""
from types import SimpleNamespace as NS
import misc.test_sdvx_terminal_identity as terminal
from misc.test_sdvx_live_api import DemandSink, reading
from src.developer_api_state import DeveloperApiState
import unittest


class TerminalLiveTests(unittest.TestCase):
    def start(self, gap=2632):
        self.sink = DemandSink()
        self.sink.generation = 1
        self.api = DeveloperApiState(self.sink)
        self.ms, self.mode, self.gen = -100, "init", 1
        self.go(0, "play")
        self.pid = self.sink.last("play")["play_id"]
        self.live(100, 4300)
        self.go(644, "init")
        self.go(644 + gap, "play")

    go = terminal.TerminalIdentityTests.go

    def live(self, ms, ex, *, observed=None):
        self.go(ms, "play")
        self.api.observe_live(reading("ex_score", score=None, ex=ex), ms if observed is None else observed,
                              1, now=ms/1000)

    def test_blank_then_result_keeps_old_id(self):
        self.start()
        self.live(3376, None)
        self.live(3476, None)
        self.go(9945, "result_exscore")
        self.assertEqual(self.sink.last("result")["play_id"], self.pid)

    def test_continuing_score_resumes_old_identity(self):
        self.start()
        self.live(3376, 4301)
        self.assertEqual(self.sink.last("play")["play_id"], self.pid)
        self.assertTrue(self.sink.last("play")["data"]["active"])
        self.assertEqual(self.sink.last("play")["data"]["ex_score"], 4301)

    def test_retry_zero_and_coherent_growth_creates_new_id(self):
        self.start()
        self.live(3376, 0)
        self.live(3476, 5)
        self.assertEqual(self.sink.last("play")["play_id"], self.pid)
        self.assertFalse(self.sink.last("play")["data"]["active"])
        self.live(3576, 9)
        self.assertNotEqual(self.sink.last("play")["play_id"], self.pid)
        self.assertEqual(self.sink.last("play")["data"]["ex_score"], 9)
        self.go(3676, "result")
        self.assertEqual(self.sink.last("result")["play_id"], self.sink.last("play")["play_id"])

    def test_isolated_zero_cannot_start_retry(self):
        self.start()
        self.live(3376, 0)
        self.live(3476, None)
        self.live(3576, 5)
        self.live(3676, 9)
        self.assertEqual(self.sink.last("play")["play_id"], self.pid)
        self.assertFalse(self.sink.last("play")["data"]["active"])

    def test_final_plateau_stays_invalid_across_short_and_long_returns(self):
        for gap in (321, 436, 2632, 2636):
            with self.subTest(gap=gap):
                self.start(gap)
                for elapsed in (100, 200, 300):
                    self.live(644 + gap + elapsed, 4300)
                    self.assertFalse(self.sink.last("play")["data"]["active"])
                    self.assertIsNone(self.sink.last("play")["data"]["ex_score"])
                self.go(9945, "result")
                self.assertEqual(self.sink.last("result")["play_id"], self.pid)


class TerminalWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_subscriber_never_gets_new_empty_id_or_final_plateau(self):
        import asyncio
        import json
        from websockets.asyncio.client import connect
        from src.developer_api_transport import DeveloperApiServer
        from misc.test_sdvx_developer_api_state import saved, tick
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        async def recv(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 3))
        async def until(peer, fn):
            items = []
            async with asyncio.timeout(5):
                while True:
                    event = await recv(peer)
                    items.append(event)
                    if fn(event):
                        return items
        try:
            async with asyncio.timeout(5):
                while not server.bound_port:
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play,result,screen"
                async with connect(url, proxy=None) as peer:
                    for _ in range(3):
                        await recv(peer)
                    tick(state, "play", 0)
                    generation = server.play_generation()
                    state.observe_live(reading("ex_score", None, 4300), 1000, generation, now=.1)
                    first = (await until(peer, lambda e: e["type"] == "play" and e["data"]["ex_score"] == 4300))[-1]
                    pid = first["play_id"]
                    for n in range(2, 100):
                        t = n/10
                        tick(state, "play" if t < .644 or t >= 3.276 else "init", t)
                        if t >= 3.276:
                            state.observe_live(reading("ex_score", None, 4300), 1000+n*100,
                                               generation, now=t)
                    tick(state, "result_exscore", 9.945)
                    saved(state)
                    later = await until(peer, lambda e: e["type"] == "result" and e["data"]["status"] == "confirmed")
                    self.assertEqual(later[-1]["play_id"], pid)
                    self.assertTrue(any(e["type"] == "play" and not e["data"]["active"] for e in later))
                    for event in later:
                        if event["type"] == "play" and not event["data"]["active"]:
                            self.assertIsNone(event["data"]["ex_score"])
                        if event["type"] == "play" and event["data"]["active"]:
                            self.assertEqual(event["play_id"], pid)
                            self.assertIsNone(event["data"]["ex_score"])
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
