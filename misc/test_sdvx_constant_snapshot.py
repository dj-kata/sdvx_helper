"""Equal OCR values update pull snapshots, never the push cadence."""
import ast
import asyncio
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from stream_helper_core.websocket import WebSocketPeer
from websockets.asyncio.client import connect

from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


async def receive(peer):
    return json.loads(await asyncio.wait_for(peer.recv(), 2))


class ConstantSnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = 0.
        patches = [
            patch("src.developer_api_state.monotonic", side_effect=lambda: self.clock),
            patch("src.developer_api_transport.monotonic", side_effect=lambda: self.clock),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.server = DeveloperApiServer(0)
        self.state = DeveloperApiState(self.server)
        self.server.start(self.state.initial())
        self.addAsyncCleanup(self.stop)
        async with asyncio.timeout(3):
            while self.server.bound_port is None:
                self.assertFalse(self.server.start_error)
                await asyncio.sleep(.01)
        self.url = f"ws://127.0.0.1:{self.server.bound_port}/api/v1?topics=play"

    async def stop(self):
        self.assertTrue(await asyncio.to_thread(self.server.stop, 3))

    def frame(self, at, step):
        self.clock = at
        self.assertTrue(self.state.frame(True, (1, step), sampled_at=at))
        self.state.transition("play")

    def observe(self, ex_mode, stamp):
        reading = SimpleNamespace(score_display="ex_score" if ex_mode else "score",
                                  score=None if ex_mode else 5000, ex_score=0 if ex_mode else 10)
        self.state.observe_live(reading, stamp, self.server.play_generation(), sampled_at=self.clock)

    async def assert_snapshot(self, ex_mode):
        async with connect(self.url, proxy=None) as first:
            self.assertFalse((await receive(first))["data"]["active"])
            self.frame(0., 0)
            self.assertTrue((await receive(first))["data"]["active"])
            self.observe(ex_mode, 1000)
            original = await receive(first)
            with patch.object(self.server, "_wake", wraps=self.server._wake) as wake:
                for step in range(1, 13):
                    self.frame(step / 10, step)
                    self.observe(ex_mode, 1000 + step * 100)
                wake.assert_not_called()

            async with connect(self.url, proxy=None) as other:
                fresh = await receive(other)
            await first.send('{"type":"request_snapshot"}')
            self.assertEqual(await receive(first), fresh)
            self.assertEqual(fresh["play_id"], original["play_id"])
            self.assertGreater(fresh["sequence"], original["sequence"])
            self.assertEqual(original["data"]["observed_at_ms"], 1000)
            self.assertEqual(fresh["data"]["observed_at_ms"], 2200)
            self.assertEqual((fresh["data"]["score"], fresh["data"]["ex_score"]),
                             (None, 0) if ex_mode else (5000, 10))
            self.assertEqual(fresh["data"]["score_valid"], not ex_mode)
            self.assertTrue(fresh["data"]["ex_score_valid"])

            # Keep the first subscriber connected. Only the last OCR read
            # defines the deadline, not later connection or snapshot times.
            expired = None
            for age in (.999, 1., 1.001, 1.3):
                self.clock = 1.2 + age
                async with connect(self.url, proxy=None) as other:
                    at_boundary = await receive(other)
                if age < 1:
                    self.assertEqual(at_boundary, fresh)
                else:
                    self.assertEqual(at_boundary["sequence"], fresh["sequence"] + 1)
                    self.assertTrue(at_boundary["data"]["active"])
                    for key in ("score", "ex_score", "observed_at_ms"):
                        self.assertIsNone(at_boundary["data"][key])
                    if expired is not None:
                        self.assertEqual(at_boundary, expired)
                    expired = at_boundary

    async def test_equal_normal_updates_only_snapshots(self):
        await self.assert_snapshot(False)

    async def test_equal_ex_zero_updates_only_snapshots(self):
        await self.assert_snapshot(True)

    async def test_slow_peer_keeps_order_and_cannot_replace_newer_snapshot_on_expiry(self):
        reached = threading.Event()
        reached_snapshot = threading.Event()
        original_send = WebSocketPeer.send
        original_snapshot = self.server._snapshot
        slow_port = None
        gate = None

        def snapshot(peer, client):
            original_snapshot(peer, client)
            if peer.remote_address[1] == slow_port:
                reached_snapshot.set()

        async def send(peer, wire):
            nonlocal gate
            event = json.loads(wire)
            if (peer.remote_address[1] == slow_port and event["data"]["active"]
                    and event["data"]["observed_at_ms"] is None and gate is None):
                gate = asyncio.Event()
                reached.set()
                await gate.wait()
            await original_send(peer, wire)

        with (patch.object(WebSocketPeer, "send", send),
              patch.object(self.server, "_snapshot", snapshot)):
            async with connect(self.url, proxy=None) as fast, connect(self.url, proxy=None) as slow:
                await receive(fast)
                await receive(slow)
                slow_port = slow.local_address[1]
                self.frame(0., 0)
                self.assertTrue((await receive(fast))["data"]["active"])
                self.assertTrue(await asyncio.to_thread(reached.wait, 1))
                self.observe(True, 1000)
                original = await receive(fast)
                self.frame(.5, 1)
                self.observe(True, 1500)
                await slow.send('{"type":"request_snapshot"}')
                self.assertTrue(await asyncio.to_thread(reached_snapshot.wait, 1))

                # The queued broadcast has expired but the later snapshot
                # has not. Its sequence and contents must not be overwritten
                # when the queued old broadcast is finally drained.
                self.clock = 1.2
                self.server._loop.call_soon_threadsafe(gate.set)
                starting, invalidated, newer = [await receive(slow) for _ in range(3)]
                self.assertLess(starting["sequence"], invalidated["sequence"])
                self.assertEqual(invalidated["sequence"], original["sequence"] + 1)
                self.assertLess(invalidated["sequence"], newer["sequence"])
                self.assertIsNone(invalidated["data"]["ex_score"])
                self.assertEqual(newer["data"]["ex_score"], 0)
                self.assertEqual(newer["data"]["observed_at_ms"], 1500)
                for event in (starting, invalidated, newer):
                    self.assertEqual(event["play_id"], original["play_id"])
                async with connect(self.url, proxy=None) as other:
                    self.assertEqual(await receive(other), newer)

    async def test_game_loop_reads_once_for_two_peers_and_not_without_subscribers(self):
        source = Path(__file__).resolve().parents[1] / "sdvx_helper.pyw"
        method = next(node for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                      if isinstance(node, ast.FunctionDef) and node.name == "_read_developer_play")
        namespace = dict(monotonic=lambda: self.clock, time_ns=lambda: 1_000_000_000)
        exec(compile(ast.Module([method], type_ignores=[]), str(source), "exec"), namespace)
        run = namespace[method.name]
        win = Mock()
        win._developer_play_reader.read.return_value = SimpleNamespace(
            score_display="ex_score", score=None, ex_score=0,
        )
        self.frame(0., 0)
        run(win, self.state, True, self.clock)
        win._developer_play_reader.read.assert_not_called()
        async with connect(self.url, proxy=None) as first, connect(self.url, proxy=None) as second:
            self.assertTrue((await receive(first))["data"]["active"])
            await receive(second)
            self.frame(.1, 1)
            run(win, self.state, True, self.clock)
            published = await receive(first)
            self.assertEqual(await receive(second), published)
            win._developer_play_reader.read.assert_called_once()
            fresh = self.state.frame(True, (1, 1), sampled_at=self.clock)
            self.assertFalse(fresh)
            run(win, self.state, fresh, self.clock)
            win._developer_play_reader.read.assert_called_once()
            self.frame(.2, 2)
            run(win, self.state, True, self.clock)
            self.assertEqual(win._developer_play_reader.read.call_count, 2)
        async with asyncio.timeout(3):
            while self.server.play_generation() is not None:
                await asyncio.sleep(.01)
        async with connect(self.url, proxy=None) as new_generation:
            initial = await receive(new_generation)
            self.assertGreater(initial["sequence"], published["sequence"])
            self.assertEqual(initial["play_id"], published["play_id"])
            self.assertIsNone(initial["data"]["ex_score"])
            self.assertIsNone(initial["data"]["observed_at_ms"])
            self.assertEqual(win._developer_play_reader.read.call_count, 2)
