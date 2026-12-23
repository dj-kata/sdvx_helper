"""R12: deadline, app hook, and real loopback delivery checks."""
import ast
import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

from misc import test_sdvx_detect_handoff as handoff
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer
from websockets.asyncio.client import connect


class HandoffEdges(unittest.TestCase):
    def timeline(self, source, before_play, expected_title):
        fixture = handoff.DetectHandoff()
        fixture.setUp()
        fixture.frame(0, source)
        fixture.s.selection("CURRENT", fixture.difficulty, 19, source)
        for ms in range(125, before_play, 125):
            fixture.frame(ms, "init")
            self.assertIsNone(fixture.sink.last("select")["data"]["music"])
        music = fixture.begin(before_play)
        self.assertEqual(music and music["title"], expected_title)

    def test_detect_deadline_is_exclusive_and_init_does_not_extend_it(self):
        for ms, title in ((8124, "CURRENT"), (8125, None), (8126, None), (10125, None)):
            with self.subTest(ms=ms):
                self.timeline("detect", ms, title)

    def test_plain_select_keeps_existing_short_bridge(self):
        for ms, title in ((2124, "CURRENT"), (2125, None), (4750, None)):
            with self.subTest(ms=ms):
                self.timeline("select", ms, title)

    def test_same_source_gap_clears_detect_at_two_seconds_without_outage_poll(self):
        fixture = handoff.DetectHandoff()
        fixture.setUp()
        fixture.detect()
        fixture.frame(1000, "init")
        self.assertIsNone(fixture.begin(3000))

    def test_explicit_detect_miss_clears_confirmed_candidate(self):
        fixture = handoff.DetectHandoff()
        fixture.setUp()
        fixture.detect()
        fixture.s.selection(source="detect")
        self.assertIsNone(fixture.sink.last("select")["data"]["music"])
        self.assertIsNone(fixture.begin(fixture.loading(4699)))

    def test_app_detect_hook_reads_once_per_frame_and_reports_explicit_misses(self):
        source = Path(__file__).resolve().parents[1] / "sdvx_helper.pyw"
        node = next(n for n in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                    if isinstance(n, ast.FunctionDef) and n.name == "_process_detect")
        scope = dict(DETECT_CAPTURE_DELAY=0.2, logger=Mock(), get_title_with_chart=Mock())
        exec(compile(ast.Module([node], type_ignores=[]), str(source), "exec"), scope)
        for decision in (None, {"title": "incomplete"}, {"title": "NEW", "difficulty": NS(name="maximum")}):
            with self.subTest(decision=decision):
                fixture = handoff.DetectHandoff()
                fixture.setUp()
                fixture.detect()
                app = Mock(detect_read_done=False, detect_enter_time=float("inf"),
                           _developer_api_state=fixture.s)
                app.screen_reader.read_detect_images.return_value = None
                app.screen_reader.read_from_detect.return_value = decision
                app.song_database.get_song_info.return_value.get_level.return_value = 19
                hook = scope[node.name]
                hook(app)
                app.screen_reader.read_from_detect.assert_not_called()
                app.detect_enter_time = 0
                app._detect_frame_token = (1, 1)
                hook(app)
                hook(app)
                app.screen_reader.read_from_detect.assert_called_once_with()
                # Preserve the one-successful-read rule and explicit miss
                # behavior. Only new distinct frames can retry, at most 3.
                for token in ((1, 2), (1, 3), (1, 4)):
                    app._detect_frame_token = token
                    hook(app)
                self.assertEqual(app.screen_reader.read_from_detect.call_count,
                                 1 if decision and decision.get("difficulty") else 3)
                self.assertTrue(app.detect_read_done)
                public = fixture.sink.last("select")["data"]["music"]
                expected = "NEW" if decision and decision.get("difficulty") else None
                self.assertEqual(public and public["title"], expected)
                music = fixture.begin(fixture.loading(4699))
                self.assertEqual(music and music["title"], expected)


class HandoffWire(unittest.IsolatedAsyncioTestCase):
    async def test_select_clears_and_matching_music_arrives_on_play_and_reconnect(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        try:
            async with asyncio.timeout(4):
                while server.bound_port is None:
                    self.assertFalse(server.start_error)
                    await asyncio.sleep(.01)
            base = f"ws://127.0.0.1:{server.bound_port}/api/v1"

            def frame(i, mode):
                t = i / 10
                self.assertTrue(state.frame(True, (1, i), sampled_at=t, now=t))
                state.transition(mode, now=t)

            async def recv(ws):
                return json.loads(await asyncio.wait_for(ws.recv(), 2))

            async with connect(base + "?topics=select", proxy=None) as ws:
                self.assertIsNone((await recv(ws))["data"]["music"])
                frame(0, "detect")
                state.selection("CURRENT", NS(name="maximum"), 19, "detect")
                detected = (await recv(ws))["data"]["music"]
                self.assertEqual(detected["title"], "CURRENT")
                frame(1, "init")
                self.assertIsNone((await recv(ws))["data"]["music"])
                for i in range(2, 48):
                    frame(i, "init")
                async with connect(base + "?topics=play", proxy=None) as play:
                    self.assertFalse((await recv(play))["data"]["active"])
                    frame(48, "play")
                    first = await recv(play)
                    self.assertTrue(first["data"]["active"])
                    self.assertEqual(first["data"]["music"], detected)
            async with connect(base + "?topics=play", proxy=None) as play:
                self.assertEqual(await recv(play), first)
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
