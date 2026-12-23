"""Regression tests for R19, independent of OCR thresholds and game data."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from websockets.asyncio.client import connect

from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


def observation(mode):
    return SimpleNamespace(score_display=mode, score=0 if mode == "score" else None, ex_score=0)


class Sink:
    def __init__(self):
        self.play = None

    def play_generation(self):
        return 1

    def submit(self, topic, event, **options):
        if topic == "play":
            self.play = event
        return True


class LiveExpiryTests(unittest.TestCase):
    def test_frame_does_not_renew_score_or_end_play_at_observation_deadline(self):
        for mode in ("score", "ex_score"):
            for t in (.999, 1., 1.001):
                with self.subTest(mode=mode, t=t):
                    sink = Sink()
                    state = DeveloperApiState(sink)
                    state.frame(True, (1, 1), now=0)
                    state.transition("play", now=0)
                    state.observe_live(observation(mode), 123, 1, sampled_at=0, now=.125)
                    first = sink.play
                    state.frame(True, (1, 2), now=t)
                    self.assertTrue(sink.play["data"]["active"])
                    self.assertEqual(sink.play["play_id"], first["play_id"])
                    self.assertEqual(sink.play["data"]["observed_at_ms"], 123 if t < 1 else None)
                    self.assertEqual(sink.play["data"]["ex_score"], 0 if t < 1 else None)
                    state.observe_live(observation(mode), 234, 1, sampled_at=t, now=t)
                    self.assertEqual(sink.play["play_id"], first["play_id"])
                    self.assertEqual(sink.play["data"]["ex_score"], 0)
                    self.assertEqual(sink.play["data"]["score"], 0 if mode == "score" else None)


class LiveSnapshotExpiryTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_and_new_peer_read_no_expired_score_while_gui_is_paused(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        clock = [0.]
        with (
            patch("src.developer_api_state.monotonic", side_effect=lambda: clock[0]),
            patch("src.developer_api_transport.monotonic", side_effect=lambda: clock[0]),
        ):
            server.start(state.initial())
            try:
                async with asyncio.timeout(5):
                    while server.bound_port is None:
                        self.assertFalse(server.start_error)
                        await asyncio.sleep(.01)
                    url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play"

                    async def read(peer):
                        return json.loads(await peer.recv())

                    async with connect(url, proxy=None) as receiver:
                        await read(receiver)
                        state.frame(True, (1, 1), now=0)
                        state.transition("play", now=0)
                        await read(receiver)
                        generation = server.play_generation()
                        state.observe_live(observation("ex_score"), 1000, generation, now=0)
                        original = await read(receiver)
                        self.assertEqual(original["data"]["ex_score"], 0)
                        clock[0] = .999
                        async with connect(url, proxy=None) as other:
                            self.assertEqual(await read(other), original)
                        clock[0] = 1.
                        await receiver.send('{"type":"request_snapshot"}')
                        cleared = await read(receiver)
                        self.assertEqual(cleared["sequence"], original["sequence"] + 1)
                        self.assertTrue(cleared["data"]["active"])
                        self.assertIsNone(cleared["data"]["ex_score"])
                        self.assertIsNone(cleared["data"]["observed_at_ms"])
                        async with connect(url, proxy=None) as other:
                            self.assertEqual(await read(other), cleared)
                        clock[0] = 1.001
                        state.frame(True, (1, 2), now=clock[0])
                        state.observe_live(observation("ex_score"), 2001, generation, now=clock[0])
                        frame = await read(receiver)
                        while frame["data"]["ex_score"] is None:
                            frame = await read(receiver)
                        self.assertEqual(frame["play_id"], original["play_id"])
                        self.assertEqual(frame["data"]["ex_score"], 0)
                        self.assertIsNone(frame["data"]["score"])
            finally:
                self.assertTrue(await asyncio.to_thread(server.stop, 3))
