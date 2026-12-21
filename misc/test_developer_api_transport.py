# SPDX-License-Identifier: Apache-2.0
# Adapted from dj-kata/inf_daken_counter_obsw at 4ca1d872e8505f29dfa3a81fe16325e6e596be4c.
"""Real loopback checks; no app, game, or OBS required."""
import asyncio
import json
import socket
import threading
import unittest
from unittest.mock import patch

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus
from stream_helper_core.websocket import WebSocketPeer

from src import developer_api_transport as api


def sample(topic, sequence=1, session='old'):
    return dict(version=1, type=topic, session_id=session, sequence=sequence,
                timestamp_ms=1, play_id=None, data={})


async def receive(ws):
    return json.loads(await asyncio.wait_for(ws.recv(), 2))


class DeveloperApiTransportTests(unittest.IsolatedAsyncioTestCase):
    async def stop(self, server):
        self.assertTrue(await asyncio.to_thread(server.stop, 5))
        self.assertIsNone(server.bound_port)

    async def new(self, initial=(), port=0, expect_error=False):
        server = api.DeveloperApiServer(port)
        self.addAsyncCleanup(self.stop, server)
        server.start(initial)
        async with asyncio.timeout(3):
            while not (server.bound_port or server.start_error):
                await asyncio.sleep(0.01)
        self.assertEqual(bool(server.start_error), expect_error)
        self.assertEqual(bool(server.bound_port), not expect_error)
        return server

    def url(self, server, target='/api/v1'):
        return f'ws://127.0.0.1:{server.bound_port}{target}'

    async def test_snapshot_partial_replay_and_transient_result(self):
        initial = [(topic, sample(topic)) for topic in api.TOPICS]
        server = await self.new(initial)
        async with connect(self.url(server)) as ws:
            self.assertEqual([await receive(ws) for _ in initial], [x[1] for x in initial])
        target = self.url(server, '/api/v1?topics=result')
        async with connect(target) as ws:
            snapshot = await receive(ws)
            transition = sample('result', 2)
            self.assertTrue(server.submit('result', transition, ordered=True, event_only=True))
            self.assertEqual(await receive(ws), transition)
            await ws.send('{"type":"request_snapshot"}')
            self.assertEqual(await receive(ws), snapshot)
            await ws.send('{"type":"request_snapshot"}')
            with self.assertRaises(ConnectionClosed):
                await receive(ws)
        async with connect(target) as ws:
            self.assertEqual(await receive(ws), snapshot)

    async def test_bad_origin_targets_and_requests(self):
        server = await self.new([('screen', sample('screen'))])
        for origin in ('null', 'https://external.example', 'http://127.0.0.1'):
            with self.subTest(origin=origin), self.assertRaises(InvalidStatus):
                async with connect(self.url(server), origin=origin):
                    self.fail('Origin accepted')
        for path in ('/api/v2', '/api/v1?topics=', '/api/v1?topics=screen,nope',
                     '/api/v1?topics=play&topics=screen', '/api/v1?topics=result,',
                     '/api/v1?topics=play,play'):
            async with connect(self.url(server, path)) as ws:
                with self.subTest(path=path), self.assertRaises(ConnectionClosed):
                    await receive(ws)
        for message in (b'{}', 'x' * 257, '{"type":"write"}',
                        '{"type":"request_snapshot","type":"request_snapshot"}'):
            async with connect(self.url(server)) as ws:
                await receive(ws)
                await ws.send(message)
                with self.assertRaises(ConnectionClosed):
                    await receive(ws)

    async def test_switch_gates_requests_and_cancels_delayed_old_send(self):
        reached = threading.Event()
        original_send = WebSocketPeer.send

        async def blocked(peer, wire):
            if json.loads(wire)['sequence'] == 2:
                reached.set()
                await asyncio.sleep(60)
            await original_send(peer, wire)

        server = await self.new([('play', sample('play'))])
        url = self.url(server, '/api/v1?topics=play')
        with patch.object(WebSocketPeer, 'send', blocked):
            async with connect(url) as old:
                self.assertEqual(await receive(old), sample('play'))
                server.submit('play', sample('play', 2))
                self.assertTrue(await asyncio.to_thread(reached.wait, 2))
                paused = server.pause()
                self.assertFalse(server.submit('play', sample('play', 3)))
                await asyncio.wait_for(asyncio.wrap_future(paused), 4)
                with self.assertRaises(ConnectionClosed):
                    await receive(old)
                async with connect(url) as denied:
                    with self.assertRaises(ConnectionClosed):
                        await receive(denied)
                new_state = sample('play', session='new')
                server.resume([('play', new_state)])
                async with connect(url) as new:
                    self.assertEqual(await receive(new), new_state)
                    await new.send('{"type":"request_snapshot"}')
                    self.assertEqual(await receive(new), new_state)

    async def test_only_subscribed_frames_encode_once_for_many_peers(self):
        encoded = []
        real_encode = api._encode

        def encode(data):
            encoded.append(data['type'])
            return real_encode(data)

        server = await self.new([('screen', sample('screen')), ('play', sample('play'))])
        url = self.url(server, '/api/v1?topics=play')
        with patch.object(api, '_encode', encode):
            async with connect(url) as a, connect(url) as b:
                self.assertEqual(await receive(a), await receive(b))
                server.submit('screen', sample('screen', 2))
                server.submit('play', sample('play', 2))
                self.assertEqual(await receive(a), await receive(b))
                self.assertEqual(encoded, ['play', 'play'])

    async def test_idle_topics_do_not_wake_loop_and_attach_gets_latest(self):
        server = await self.new()
        with patch.object(server, "_wake", wraps=server._wake) as wake:
            for n in range(1, 200):
                self.assertTrue(server.submit("play", sample("play", n)))
            wake.assert_not_called()
        async with connect(self.url(server, "/api/v1?topics=play")) as peer:
            self.assertEqual((await receive(peer))["sequence"], 199)
            with patch.object(server, "_wake", wraps=server._wake) as wake:
                self.assertTrue(server.submit("result", sample("result")))
                wake.assert_not_called()
            self.assertTrue(server.submit("play", sample("play", 200)))
            self.assertEqual((await receive(peer))["sequence"], 200)

    async def test_slow_peer_does_not_block_fast_peer(self):
        original_send = WebSocketPeer.send
        delayed = threading.Event()
        slow_port = None

        async def send(peer, wire):
            if peer.remote_address[1] == slow_port:
                delayed.set()
                await asyncio.Event().wait()
            await original_send(peer, wire)

        server = await self.new([('play', sample('play'))])
        url = self.url(server, '/api/v1?topics=play')
        with patch.object(WebSocketPeer, 'send', send):
            async with connect(url) as fast, connect(url) as slow:
                await receive(fast)
                await receive(slow)
                slow_port = slow.local_address[1]
                server.submit('play', sample('play', 2), ordered=True)
                self.assertEqual((await receive(fast))['sequence'], 2)
                self.assertTrue(await asyncio.to_thread(delayed.wait, 2))
                for n in range(3, api._QUEUE_LIMIT + 6):
                    self.assertTrue(server.submit('play', sample('play', n), ordered=True))
                    self.assertEqual((await receive(fast))['sequence'], n)
                await asyncio.wait_for(slow.wait_closed(), 4)
                self.assertEqual(slow.close_code, 1013)

    async def test_conflict_stop_during_startup_and_port_reuse(self):
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            await self.new(port=busy.getsockname()[1], expect_error=True)
        server = await self.new()
        port = server.bound_port
        await self.stop(server)
        restarted = await self.new(port=port)
        self.assertEqual(restarted.bound_port, port)
        pending = api.DeveloperApiServer(0)
        pending.start()
        await self.stop(pending)
