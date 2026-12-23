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

    def test_direct_full_timeline_with_prior_valid_score_and_final_plateau(self):
        self.sink = DemandSink()
        self.sink.generation = 1
        self.api = DeveloperApiState(self.sink)
        self.ms, self.mode, self.gen = -100, "init", 1
        self.direct = True  # Direct/OBS sources have no Spout frame token.
        self.go(0, "play")
        self.pid = self.sink.last("play")["play_id"]
        self.api.observe_live(reading("score", 9_000_000, 4000), 0, 1, now=0)
        self.go(1078, "init")
        self.go(3714, "play")
        for ms in (3714, 4000, 5000, 6000, 7000, 8000, 8800):
            self.go(ms, "play")
            self.api.observe_live(reading("score", 9_000_000, 4000), ms, 1, now=ms/1000)
            self.assertFalse(self.sink.last("play")["data"]["active"])
        self.go(8861, "init")
        self.go(11377, "result_exscore")
        self.assertIsNone(self.sink.last("result")["play_id"])
        self.assertEqual({e["play_id"] for e in self.sink.messages
                          if e["type"] == "play" and e["data"]["active"]}, {self.pid})

    def check_growth(self, before, after, active):
        self.sink = DemandSink()
        self.sink.generation = 1
        self.api = DeveloperApiState(self.sink)
        self.ms, self.mode, self.gen = -100, "init", 1
        self.go(0, "play")
        self.pid = self.sink.last("play")["play_id"]
        self.api.observe_live(reading("score", *before), 0, 1, now=0)
        self.go(100, "init")
        gap = self.api._play_gap
        self.go(421, "play")
        self.api.observe_live(reading("score", *after), 421, 1, now=.421)
        data = self.sink.last("play")["data"]
        self.assertEqual(data["active"], active)
        if not active:
            self.assertEqual(self.api._play_gap, gap)
            self.assertIsNone(data["score"])
            self.assertIsNone(data["ex_score"])
            # No fake active episode or deadline extension.
            self.go(1000, "init")
            self.go(10101, "result")
            self.assertIsNone(self.sink.last("result")["play_id"])
        else:
            self.assertEqual(self.sink.last("play")["play_id"], self.pid)

    def test_rejected_ex_growth_does_not_revive_normal_plateau(self):
        self.check_growth((9_000_000, 4000), (9_000_000, 9000), False)

    def test_rejected_normal_growth_does_not_revive_ex_plateau(self):
        self.check_growth((1_000_000, 4000), (9_000_000, 4000), False)

    def test_valid_growth_in_either_channel_resumes(self):
        for after in ((9_001_000, 4000), (9_000_000, 4001),
                      (9_001_000, 9000)):
            with self.subTest(after=after):
                self.check_growth((9_000_000, 4000), after, True)

    def test_both_plateau_or_unknown_channel_cannot_resume(self):
        for before, after in (((9_000_000, 4000), (9_000_000, 4000)),
                              ((None, 4000), (9_000_000, 9000)),
                              ((9_000_000, None), (9_000_000, 4000))):
            with self.subTest(before=before, after=after):
                self.check_growth(before, after, False)

    def test_no_prior_score_still_requires_two_increasing_samples(self):
        self.sink = DemandSink()
        self.sink.generation = 1
        self.api = DeveloperApiState(self.sink)
        self.ms, self.mode, self.gen = -100, "init", 1
        self.go(0, "play")
        self.pid = self.sink.last("play")["play_id"]
        self.go(100, "init")
        self.go(2736, "play")
        self.api.observe_live(reading("score", 500_000, 100), 2736, 1, now=2.736)
        self.assertFalse(self.sink.last("play")["data"]["active"])
        self.go(2836, "play")
        self.api.observe_live(reading("score", 501_000, 101), 2836, 1, now=2.836)
        self.assertTrue(self.sink.last("play")["data"]["active"])
        self.assertEqual(self.sink.last("play")["play_id"], self.pid)


class TerminalWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_growth_not_transmitted_or_used_to_renew_bridge(self):
        import asyncio
        import json
        from websockets.asyncio.client import connect
        from src.developer_api_transport import DeveloperApiServer
        from misc.test_sdvx_developer_api_state import tick, saved
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())

        async def recv(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 3))

        async def until(peer, predicate):
            events = []
            async with asyncio.timeout(5):
                while True:
                    event = await recv(peer)
                    events.append(event)
                    if predicate(event):
                        return events
        try:
            async with asyncio.timeout(5):
                while not server.bound_port:
                    await asyncio.sleep(.01)
            url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play,result"
            async with connect(url, proxy=None) as peer:
                for _ in range(2):
                    await recv(peer)
                tick(state, "play", 0)
                generation = server.play_generation()
                state.observe_live(reading("score", 9_000_000, 4000), 1000, generation, now=0)
                first = (await until(peer, lambda e: e["type"] == "play" and
                                     e["data"]["ex_score"] == 4000))[-1]
                tick(state, "init", .100)
                tick(state, "play", .421)
                state.observe_live(reading("score", 9_000_000, 9000), 1421, generation, now=.421)
                for i in range(5, 102):
                    tick(state, "init", i/10)
                tick(state, "result", 10.102)
                saved(state)
                later = await until(peer, lambda e: e["type"] == "result" and
                                    e["data"]["status"] == "confirmed")
                self.assertTrue(any(e["type"] == "play" and not e["data"]["active"]
                                    and e["play_id"] == first["play_id"] for e in later))
                self.assertFalse(any(e["type"] == "play" and e["data"]["active"]
                                     for e in later))
                self.assertIsNone(later[-1]["play_id"])
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))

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
