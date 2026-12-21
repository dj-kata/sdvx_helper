"""Print SDVX Helper API v1 events. Requires Python 3.12 and websockets >=16."""

import argparse
import asyncio
import json
import time

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

TOPICS = ("screen", "select", "play", "result")
STALE_SECONDS = 5
SCORE_FIELDS = ("score", "ex_score")


class View:
    """Example consumer state, without network or UI dependencies."""

    def __init__(self):
        self.session = None
        self.last_sequence = {}
        self.confirmations = set()
        self.finalized_plays = set()
        self.live = {}
        self.live_play_id = None
        self.deadline = 0.0

    def clear_live(self):
        self.live_play_id = None
        self.live = {}

    def expire(self, now):
        if self.live and now >= self.deadline:
            self.clear_live()
            return True
        return False

    def update(self, event, seen_on_connection, *, now, wall_ms):
        """Apply a state update; return a label or None for an ignored replay."""
        topic = event["type"]
        if event["version"] != 1 or topic not in TOPICS:
            return None
        session = event["session_id"]
        if session != self.session:
            self.__init__()
            self.session = session
            seen_on_connection.clear()

        sequence = event["sequence"]
        previous = self.last_sequence.get(topic, 0)
        if sequence <= previous and topic in seen_on_connection:
            return None
        # The first snapshot of each topic can restore displayed state even if
        # we already saw its envelope before reconnecting.
        seen_on_connection.add(topic)
        self.last_sequence[topic] = max(sequence, previous)

        data = event["data"]
        play_id = event["play_id"]
        if topic == "screen" and not data["capture_ready"]:
            self.clear_live()
        elif topic == "play":
            self.clear_live()
            observed = data["observed_at_ms"]
            if (
                data["active"] and play_id is not None
                and play_id not in self.finalized_plays and observed is not None
            ):
                age = max(0, wall_ms - observed) / 1000
                if age < STALE_SECONDS:
                    self.live = {
                        field: data[field] for field in SCORE_FIELDS
                        if data[f"{field}_valid"] and data[field] is not None
                    }
                    if self.live:
                        self.live_play_id = play_id
                        self.deadline = now + STALE_SECONDS - age
        elif topic == "result" and data["status"] == "confirmed":
            if play_id is not None:
                self.finalized_plays.add(play_id)
                if play_id == self.live_play_id:
                    self.clear_live()

            # The outer sequence may change on redisplay. The original
            # confirmation_sequence is the idempotency key within this session.
            identity = (session, data["confirmation_sequence"])
            if identity in self.confirmations:
                return "confirmed snapshot (not counted again)"
            self.confirmations.add(identity)
            return "confirmed"

        return topic


async def receive(port, topics, request_snapshot):
    uri = f"ws://127.0.0.1:{port}/api/v1?topics={','.join(topics)}"
    view = View()
    while True:
        try:
            # No Origin header or system proxy on this loopback connection.
            async with connect(uri, proxy=None, open_timeout=3) as ws:
                seen = set()
                if request_snapshot:
                    await ws.send('{"type":"request_snapshot"}')
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=1)
                    except TimeoutError:
                        if view.expire(time.monotonic()):
                            print("Live score expired.", flush=True)
                        continue
                    now = time.monotonic()
                    if view.expire(now):
                        print("Live score expired.", flush=True)
                    event = json.loads(raw)
                    label = view.update(event, seen, now=now, wall_ms=time.time_ns() // 1_000_000)
                    if label:
                        data = event["data"]
                        if event["type"] == "play":
                            data = {**data, "displayed_scores": view.live}
                        print(label, event["play_id"], json.dumps(data, ensure_ascii=False), flush=True)
        except (OSError, TimeoutError, WebSocketException) as exc:
            view.clear_live()
            print(f"Disconnected ({type(exc).__name__}); clear the display and retry.", flush=True)
            await asyncio.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--topics", nargs="+", choices=TOPICS, default=TOPICS)
    parser.add_argument("--request-snapshot", action="store_true",
                        help="also request one snapshot after connecting")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if len(set(args.topics)) != len(args.topics):
        parser.error("--topics must not contain duplicates")
    try:
        asyncio.run(receive(args.port, args.topics, args.request_snapshot))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
