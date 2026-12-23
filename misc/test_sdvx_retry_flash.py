"""Synthetic retry across a short unrecognized pending result."""
import asyncio
import json
import unittest

from websockets.asyncio.client import connect

from misc.test_sdvx_late_completion import Episode, save_via_app
from misc.test_sdvx_live_api import reading
from src.classes import clear_lamp
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


def retry(e, *, flash=225, start=4500, change="", growth=4000):
    # Begin a fresh decided attempt with a lower terminal score.
    e.go(-50, "detect")
    e.s.selection(e.row.title, e.row.difficulty, e.row.level, "detect")
    e.go(0, "play", reading("score", 210000, 100))
    old = e.s._play_id
    blank = reading(None, None, None)
    e.go(150, "play", blank)
    e.go(1500, "init")
    if flash:
        e.go(2600, "result_exscore")
        if change == "read":
            e.s.observe_result_identity(e.row.title, e.row.difficulty, 210000, clear_lamp.played)
        elif change == "rejected":
            e.save(2650, added=False)
        elif change == "handled":
            e.s.transition("result_exscore", now=2.6, handled=True)
        e.go(2600 + flash, "init")
    if change in ("select", "detect"):
        e.go(3500, change)
        e.go(3600, "init")
    elif change == "outage":
        e.step(5000, "init")
    elif change == "source":
        e.token_gen += 1
    elif change == "generation":
        e.sink.generation += 1
    elif change == "missing":
        e.s.frame(False, now=3)
    start += 1500
    zero = reading("score", 0, 0)
    first = reading("score", 6000, 4)
    e.go(start, "play", first if change == "no_zero" else zero)
    e.go(start + growth, "play", first, fill=zero)
    e.go(start + growth + 100, "play", first if change == "flat" else reading("score", 14000, 9))
    new = e.s._play_id
    if change == "late_generation":
        e.sink.generation += 1
    if change == "late_missing":
        e.s.frame(False, now=e.time / 1000 + .01)
    e.go(20000, "play", reading("score", e.row.score, e.row.exscore))
    e.go(20600, "init")
    e.go(20750, "play", blank)
    e.go(24750, "init", fill=blank)
    e.pending(32200)
    return old, new


class RetryTests(unittest.TestCase):
    def test_flash_and_normal_retry_only_link_new_id(self):
        for flash in (0, 225, 499):
            e = Episode()
            old, new = retry(e, flash=flash)
            self.assertNotEqual(new, old)
            self.assertIsNone(e.sink.last("result")["play_id"])
            self.assertFalse(e.confirmed())
            self.assertTrue(all(m["data"]["music"] is None for m in e.sink.messages
                                if m["type"] == "play" and m["play_id"] == new))
            e.s.observe_result_identity(e.row.title, e.row.difficulty, e.row.score, e.row.lamp)
            e.save(32500)
            e.save(32600)
            self.assertEqual([m["play_id"] for m in e.confirmed()], [new])

    def test_boundaries_and_invalidations(self):
        for options in (dict(flash=500), dict(start=8000, growth=1200),
                        dict(growth=5401), dict(start=3324),
                        *(dict(change=k) for k in ("read", "handled", "rejected", "outage", "source",
                          "generation", "select", "detect", "missing", "late_generation",
                          "late_missing", "no_zero", "flat"))):
            with self.subTest(options=options):
                e = Episode(direct=False)
                retry(e, **options)
                e.s.observe_result_identity(e.row.title, e.row.difficulty, e.row.score, e.row.lamp)
                e.save(32500)
                self.assertEqual([m["play_id"] for m in e.confirmed()], [None])

    def test_final_evidence(self):
        for field, value in (("title", "Other"), ("score", 9800001), ("exscore", 4201),
                             ("lamp", clear_lamp.played), ("level", 18), ("no_read", None),
                             ("fallback", None), ("failed", None)):
            with self.subTest(field=field):
                e = Episode()
                retry(e)
                if value is not None:
                    setattr(e.row, field, value)
                if field != "no_read":
                    e.s.observe_result_identity(e.row.title, e.row.difficulty, e.row.score, e.row.lamp)
                e.save(32500, added=field != "failed", full=field != "fallback")
                self.assertEqual([m["play_id"] for m in e.confirmed()], [] if field == "failed" else [None])


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite_once_and_wire(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        try:
            async with asyncio.timeout(10):
                while not server.bound_port:
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play,result"
                async with connect(url, proxy=None) as peer:
                    await peer.recv()
                    await peer.recv()
                    e = Episode(server, state=state)
                    old, new = retry(e)
                    e.go(32500, "result")
                    off = save_via_app(e, enabled=False)
                    on = save_via_app(e, enabled=True)
                    self.assertEqual(off, on)
                    self.assertEqual(len(on[0]), 1)
                    e.go(32700, "init")
                    results = []
                    retired = False
                    while len(results) < 5:
                        event = json.loads(await peer.recv())
                        pid, data = event["play_id"], event["data"]
                        if event["type"] == "result":
                            results.append((data["status"], pid))
                        elif pid == old:
                            if retired:
                                self.assertFalse(data["active"])
                                self.assertIsNone(data["score"])
                            retired |= not data["active"]
                        elif pid == new:
                            self.assertIsNone(data["music"])
                    self.assertTrue(retired)
                    self.assertEqual(results, [("pending", old), ("inactive", None),
                                               ("pending", None), ("confirmed", new), ("inactive", None)])
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
