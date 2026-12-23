"""Two distinct animation stages, using synthetic readings and a fictional chart."""
import asyncio
import json
import unittest

from websockets.asyncio.client import connect

from misc.test_sdvx_late_completion import Episode, save_via_app
from misc.test_sdvx_live_api import reading
from src.classes import clear_lamp
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer


def stages(e, *, first=2500, second=3800, finish=8000, echoes=(4200, 4200),
           spacing=100, second_blank=True):
    e.row.score = 10_000_000
    e.row.lamp = clear_lamp.puc
    blank = reading(None, None, None)
    e.go(0, "init")
    e.go(first, "play", blank)
    for i, value in enumerate(echoes):
        e.go(first + 150 + i * spacing, "play", reading("ex_score", None, value))
    e.go(first + 1100, "init", fill=blank)
    e.go(second, "play", blank if second_blank else None)
    e.go(finish, "init", fill=blank if second_blank else None)


def recognize(e, pending):
    e.pending(pending)
    row = e.row
    e.s.observe_result_identity(row.title, row.difficulty, row.score, row.lamp)


class PucTests(unittest.TestCase):
    def test_both_limits_apply_to_settlement(self):
        for finish in (8000, 10000):
            for delta in (-1, 0, 1):
                with self.subTest(finish=finish, delta=delta):
                    e = Episode(mode="ex_score")
                    stages(e, finish=finish)
                    recognize(e, 15369)
                    self.assertIsNone(e.sink.last("result")["play_id"])
                    e.save(finish + 10000 + delta)
                    self.assertEqual(e.confirmed()[0]["play_id"], e.pid if delta <= 0 else None)

    def test_shorter_two_stage_completion_and_echo_cutoff(self):
        for spacing in (499, 500, 501):
            e = Episode(mode="ex_score")
            stages(e, spacing=spacing)
            recognize(e, 11600)
            e.save(12000)
            self.assertEqual(e.confirmed()[0]["play_id"], e.pid if spacing <= 500 else None)

    def test_no_rescue_on_incomplete_or_inconsistent_animation(self):
        for options in (dict(echoes=()), dict(echoes=(4200,)), dict(echoes=(4200, 0)),
                        dict(echoes=(4199, 4200)), dict(echoes=(4200, 99999)),
                        dict(first=1900), dict(first=4000, second=5300),
                        dict(second=4600), dict(second_blank=False), dict(finish=10001)):
            with self.subTest(options=options):
                e = Episode(mode="ex_score")
                stages(e, **options)
                recognize(e, 15369)
                e.save(15627)
                self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_cancellation_and_result_requirements(self):
        for reason in ("no_decision", "select", "detect", "generation", "source", "outage",
                       "extra", "unready", "non_puc", "crash", "score", "ex", "level",
                       "no_read", "fallback", "rejected", "late_generation", "other_chart"):
            with self.subTest(reason=reason):
                e = Episode(mode="ex_score", chart=reason != "no_decision", direct=reason != "source")
                stages(e)
                if reason in ("select", "detect"):
                    e.go(8100, reason)
                    e.s.selection(e.row.title, e.row.difficulty, e.row.level, reason)
                    e.go(8200, "init")
                elif reason == "source":
                    e.token_gen += 1
                elif reason == "generation":
                    e.sink.generation += 1
                elif reason == "outage":
                    e.step(10000, "init")
                elif reason == "extra":
                    e.go(8200, "play")
                    e.go(8300, "init")
                elif reason == "unready":
                    e.s.frame(False, now=8.1)
                elif reason in ("non_puc", "crash"):
                    e.row.lamp = clear_lamp.uc if reason == "non_puc" else clear_lamp.played
                elif reason == "score":
                    e.row.score -= 1
                elif reason == "ex":
                    e.row.exscore -= 1
                elif reason == "level":
                    e.row.level += 1
                elif reason == "other_chart":
                    e.row.title = "Second chart"
                if reason == "no_read":
                    e.pending(15369)
                else:
                    recognize(e, 15369)
                if reason == "late_generation":
                    e.sink.generation += 1
                e.save(15627, full=reason != "fallback", added=reason != "rejected")
                self.assertEqual([m["play_id"] for m in e.confirmed()],
                                 [] if reason == "rejected" else [None])

    def test_explicit_new_play_with_identical_result_does_not_claim_old_id(self):
        e = Episode(mode="ex_score")
        stages(e)
        e.go(8100, "select")
        e.go(8300, "detect")
        e.s.selection(e.row.title, e.row.difficulty, e.row.level, "detect")
        e.go(12000, "play", reading("ex_score", None, e.row.exscore))
        new = e.s._play_id
        self.assertNotEqual(new, e.pid)
        recognize(e, 15369)
        e.save(15627)
        self.assertEqual([m["play_id"] for m in e.confirmed()], [new])

    def test_retry_does_not_rescue_aborted_play(self):
        e = Episode(mode="ex_score")
        e.go(0, "init")
        e.go(2500, "play", reading(None, None, None))
        for i, value in enumerate((0, 4, 8)):
            e.go(2700 + 100*i, "play", reading("ex_score", None, value))
        self.assertNotEqual(e.pid, e.s._play_id)
        self.assertIsNone(e.s._completion)
        self.assertFalse(e.confirmed())


class PucWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_saved_event_and_no_republished_values(self):
        await self.check_wire(puc=True)

    async def test_ordinary_no_decision_before_deadline(self):
        await self.check_wire(puc=False)

    async def check_wire(self, *, puc):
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
                    e = Episode(server, state=state, mode="ex_score" if puc else "score", chart=puc)
                    if puc:
                        stages(e)
                    else:
                        e.depart(return_ms=193, second_init=4347)
                    e.pending(15369 if puc else 9851)
                    e.go(15627 if puc else 10268, e.row.detect_mode.name)
                    off = save_via_app(e, enabled=False)
                    on = save_via_app(e, enabled=True)
                    self.assertEqual(off, on)
                    self.assertEqual(len(on[0]), 1)
                    e.go(e.time + 100, "init")
                    retired = False
                    results = []
                    while True:
                        event = json.loads(await peer.recv())
                        data = event["data"]
                        if event["type"] == "play":
                            if retired:
                                self.assertFalse(data["active"])
                                self.assertIsNone(data["ex_score"])
                            retired |= not data["active"]
                        elif data["status"] == "inactive":
                            break
                        else:
                            results.append((data["status"], event["play_id"]))
                    self.assertTrue(retired)
                    self.assertEqual(results, [("pending", None if puc else e.pid), ("confirmed", e.pid)])
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
