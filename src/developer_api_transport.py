# SPDX-License-Identifier: Apache-2.0
# dj-kata/inf_daken_counter_obsw @ 4ca1d872e8505f29dfa3a81fe16325e6e596be4c
# SDVX Helper changes: live observations are scoped to subscription generations.
"""Private loopback listener and bounded state delivery for the developer API."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import Future
from time import monotonic, time_ns
from dataclasses import dataclass, field
import json
import logging
import threading
from urllib.parse import parse_qs

from stream_helper_core.websocket import WebSocketServer

from src.developer_api_state import TOPICS

_QUEUE_LIMIT = 32
_CLIENT_LIMIT = 32
_SEND_TIMEOUT = 2.0
_SNAPSHOT_INTERVAL = 0.5
_log = logging.getLogger(__name__)


def _topics(path):
    endpoint, sep, query = path.partition('?')
    if endpoint != '/api/v1' or len(path) > 256:
        raise ValueError('Invalid endpoint')
    if not sep or not query:
        return TOPICS
    values = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
    if set(values) != {'topics'} or len(values['topics']) != 1:
        raise ValueError('Invalid subscription')
    topics = values['topics'][0].split(',')
    if any(topic not in TOPICS for topic in topics) or len(topics) != len(set(topics)):
        raise ValueError('Invalid topics')
    return tuple(topics)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


@dataclass(slots=True)
class _Frame:
    topic: str
    value: dict
    ordered: bool = False
    event_only: bool = False
    wire: str | None = None
    live_generation: int | None = None
    live_deadline: float | None = None
    invalidated: _Frame | None = None

    def expired(self):
        return self.live_deadline is not None and monotonic() >= self.live_deadline

    def encoded(self):
        if self.wire is None:
            self.wire = _encode(self.value)
        return self.wire


def _enqueue(queue, frame, ordered):
    # Only intermediate states share a slot. Removing and re-appending keeps
    # every retained state behind any transitions that preceded it.
    if not frame.event_only:
        queue.pop(frame.topic, None)
    if len(queue) >= _QUEUE_LIMIT:
        return False
    queue[object() if ordered else frame.topic] = frame
    return True


@dataclass(slots=True)
class _Client:
    topics: tuple[str, ...]
    epoch: int
    queue: OrderedDict = field(default_factory=OrderedDict)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    next_snapshot: float = 0.0


class DeveloperApiServer:
    """One optional asyncio thread. Only an owned, unencoded envelope crosses from Qt.

    Core WebSocketServer owns socket lifecycle and Origin checks. Core's
    StatePublisher only exposes an encoded snapshot cache: it encodes on the
    calling thread and replays every published key. This adapter retains raw
    states and allows transient result notifications that are never replayed.
    """

    def __init__(self, port):
        self.port = port
        self.bound_port = None
        self.start_error = None
        self._lock = threading.Lock()
        self._accepting = False
        self._closing = False
        self._epoch = 0
        self._ingress = OrderedDict()
        self._idle_frames = {}
        self._play_snapshot = None
        self._active_topics = frozenset()
        self._reserved_topics = frozenset()
        self._overflow = None
        self._scheduled = False
        self._thread = None
        self._loop = None
        self._stop_signal = None
        self._clients = {}
        self._latest = {}
        self._play_generation = 0
        self._closing_peers = set()

    def start(self, initial=()):
        """Start without waiting for a bind. Create a new instance after stop."""
        with self._lock:
            if self._thread is not None or self._closing:
                return
            self._seed(initial)
            self._thread = threading.Thread(target=self._run, name='developer-api', daemon=True)
            self._thread.start()

    def stop(self, timeout=0):
        with self._lock:
            if not self._closing:
                self._closing = True
                self._invalidate()
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(self._stop_signal.set)
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _invalidate(self):
        self._accepting = False
        self._epoch += 1
        self._play_generation += 1
        self._ingress.clear()
        self._idle_frames.clear()
        self._play_snapshot = None
        self._overflow = None

    def pause(self):
        """Gate old work immediately; wait for the returned future before resuming."""
        with self._lock:
            self._invalidate()
            if self._loop is not None:
                return asyncio.run_coroutine_threadsafe(self._quiesce(), self._loop)
        done = Future()
        done.set_result(None)
        return done

    def _seed(self, initial):
        for topic, envelope in initial:
            if topic not in TOPICS:
                raise ValueError('Unknown developer API topic')
            self._idle_frames[topic] = _Frame(topic, envelope)
        self._accepting = True

    def resume(self, initial=()):
        with self._lock:
            if not self._closing:
                self._seed(initial)

    def _wake(self):
        if self._loop is not None and not self._scheduled:
            self._scheduled = True
            self._loop.call_soon_threadsafe(self._drain, True)

    def play_generation(self):
        """Only an active play subscription can authorize new score OCR."""
        with self._lock:
            return self._play_generation if self._accepting and "play" in self._active_topics else None

    def submit(self, topic, envelope, *, ordered=False, event_only=False, live_generation=None,
               live_deadline=None, snapshot_only=False):
        if topic not in TOPICS:
            raise ValueError('Unknown developer API topic')
        if snapshot_only and (topic != 'play' or live_generation is None or live_deadline is None
                              or ordered or event_only):
            raise ValueError('Invalid live snapshot')
        frame = _Frame(topic, envelope, ordered or event_only, event_only,
                       live_generation=live_generation, live_deadline=live_deadline)
        with self._lock:
            if not self._accepting:
                return False
            if live_generation is not None and (topic != "play" or "play" not in self._active_topics
                                                or live_generation != self._play_generation):
                return False
            if snapshot_only:
                # Retain one immutable envelope. Equal values must not wake
                # the loop, consume a delivery slot, or reprioritize a queue.
                self._play_snapshot = frame
                return True
            if topic == "play":
                self._play_snapshot = None
            if topic not in self._active_topics:
                if not event_only:
                    self._idle_frames[topic] = frame
                return True
            if self._overflow is not None:
                if not event_only:
                    self._overflow[topic] = frame
                return False
            accepted = _enqueue(self._ingress, frame, frame.ordered)
            if not accepted:
                self._overflow = {f.topic: f for f in self._ingress.values() if not f.event_only}
                if not event_only:
                    self._overflow[topic] = frame
                self._ingress.clear()
            self._wake()
            return accepted

    def _run(self):
        try:
            asyncio.run(self._serve())
        except (OSError, RuntimeError) as exc:
            self.start_error = str(exc)
        except Exception:
            _log.exception('Developer API listener failed')
            self.start_error = 'Developer API listener failed'
        finally:
            with self._lock:
                self._invalidate()

    async def _serve(self):
        stop_signal = asyncio.Event()
        with self._lock:
            if self._closing:
                return
            self._loop = asyncio.get_running_loop()
            self._stop_signal = stop_signal
        server = WebSocketServer(self.port, host='127.0.0.1', origins=(None,),
                                 on_connect=self._connect, on_disconnect=self._disconnect,
                                 on_message=self._request)
        try:
            await server.start()
            self.bound_port = server.bound_port
            self._drain()
            await stop_signal.wait()
        finally:
            with self._lock:
                self._loop = None
                self._invalidate()
            try:
                await self._quiesce()
            finally:
                await server.stop()
                self.bound_port = None

    def _drain(self, scheduled=False):
        with self._lock:
            if scheduled:
                self._scheduled = False
            if not self._accepting:
                return
            epoch = self._epoch
            batch, self._ingress = self._ingress, OrderedDict()
            idle, self._idle_frames = self._idle_frames, {}
            overflow, self._overflow = self._overflow, None
            snapshot, self._play_snapshot = self._play_snapshot, None
        for frame in idle.values():
            self._retain(frame)
        if snapshot is not None and snapshot.live_generation == self.play_generation():
            self._retain(snapshot)
        if overflow is not None:
            for frame in overflow.values():
                self._retain(frame)
            for peer in tuple(self._clients):
                self._retire(peer, 1013, 'resynchronize')
            return
        for frame in batch.values():
            if frame.live_generation is not None and frame.live_generation != self.play_generation():
                continue
            if not frame.event_only:
                self._retain(frame)
            for peer, client in tuple(self._clients.items()):
                if client.epoch == epoch and frame.topic in client.topics:
                    self._offer(peer, client, frame, frame.ordered)

    def _retain(self, frame):
        prior = self._latest.get(frame.topic)
        if prior is None or prior.value["sequence"] < frame.value["sequence"]:
            self._latest[frame.topic] = frame

    def _offer(self, peer, client, frame, ordered=False):
        if _enqueue(client.queue, frame, ordered):
            client.ready.set()
        else:
            self._retire(peer, 1013, 'resynchronize')

    def _is_current(self, epoch):
        with self._lock:
            return self._accepting and self._epoch == epoch

    async def _connect(self, peer):
        try:
            selected = _topics(peer.path)
        except ValueError:
            await peer.close(1008, 'invalid subscription')
            return
        with self._lock:
            accepting, epoch = self._accepting, self._epoch
        if not accepting or len(self._clients) + len(self._closing_peers) >= _CLIENT_LIMIT:
            await peer.close(1013, 'temporarily unavailable')
            return
        # Reserve topics before draining: a producer racing with initial sync
        # will enqueue an update rather than leave it in a dormant slot.
        with self._lock:
            if self._accepting and self._epoch == epoch:
                self._reserved_topics = frozenset(selected)
                self._active_topics = self._active_topics | self._reserved_topics
        self._drain()
        client = _Client(selected, epoch)
        self._clients[peer] = client
        self._reserved_topics = frozenset()
        self._snapshot(peer, client)
        client.task = asyncio.create_task(self._send(peer, client))

    def _snapshot(self, peer, client):
        for topic in client.topics:
            if self._clients.get(peer) is not client:
                break
            frame = self._latest.get(topic)
            if frame is not None:
                if frame.expired() or (frame.live_generation is not None
                                       and frame.live_generation != self.play_generation()):
                    frame = self._invalidate_play_frame(frame)
                self._offer(peer, client, frame)

    def _invalidate_play_frame(self, frame):
        # Reuse one invalidation per observation, including across slow
        # subscribers. The producer reserves the intervening sequence.
        if frame.invalidated is None:
            value = frame.value
            data = dict(value["data"], score_display=None, score=None, ex_score=None,
                        score_valid=False, ex_score_valid=False, valid=False, observed_at_ms=None)
            frame.invalidated = _Frame("play", dict(value, data=data, sequence=value["sequence"] + 1,
                                                     timestamp_ms=time_ns() // 1_000_000))
            self._retain(frame.invalidated)
        return frame.invalidated

    async def _request(self, peer, message):
        client = self._clients.get(peer)
        if client is None or not self._is_current(client.epoch):
            return
        try:
            if not isinstance(message, str) or len(message) > 256:
                raise ValueError
            request = json.loads(message, object_pairs_hook=tuple)
            if request != (('type', 'request_snapshot'),):
                raise ValueError
        except (ValueError, RecursionError):
            self._retire(peer, 1008, 'invalid request')
            return
        now = asyncio.get_running_loop().time()
        if now < client.next_snapshot:
            self._retire(peer, 1008, 'snapshot rate limit')
            return
        client.next_snapshot = now + _SNAPSHOT_INTERVAL
        self._drain()
        self._snapshot(peer, client)

    async def _send(self, peer, client):
        try:
            while self._is_current(client.epoch) and self._clients.get(peer) is client:
                await client.ready.wait()
                client.ready.clear()
                while client.queue and self._is_current(client.epoch):
                    _, frame = client.queue.popitem(last=False)
                    if frame.expired() or (frame.live_generation is not None
                                           and frame.live_generation != self.play_generation()):
                        frame = self._invalidate_play_frame(frame)
                    wire = frame.encoded()
                    if not self._is_current(client.epoch):
                        return
                    async with asyncio.timeout(_SEND_TIMEOUT):
                        await peer.send(wire)
        except Exception:
            self._retire(peer, 1013, 'delivery unavailable')

    def _remove(self, peer):
        client = self._clients.pop(peer, None)
        if client is None:
            return None
        client.queue.clear()
        with self._lock:
            was_playing = "play" in self._active_topics
            self._active_topics = self._reserved_topics | frozenset(
                key for remaining in self._clients.values() for key in remaining.topics
            )
            if was_playing and "play" not in self._active_topics:
                self._play_generation += 1
                self._play_snapshot = None
        if client.task is not None and client.task is not asyncio.current_task():
            client.task.cancel()
            return client.task
        return None

    async def _disconnect(self, peer):
        task = self._remove(peer)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    def _retire(self, peer, code, reason):
        task = self._remove(peer)

        async def close():
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
            await peer.close(code, reason)

        closer = asyncio.create_task(close())
        self._closing_peers.add(closer)
        closer.add_done_callback(self._closing_peers.discard)

    async def _quiesce(self):
        self._latest.clear()
        for peer in tuple(self._clients):
            self._retire(peer, 1001, 'session ended')
        if self._closing_peers:
            await asyncio.gather(*tuple(self._closing_peers), return_exceptions=True)
