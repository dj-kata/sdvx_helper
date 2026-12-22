"""Run from a trusted sdvx_helper checkout (#60 or integration).
python -B /path/to/check_r31_repeated_jump.py -v

Synthetic OCR input and a recording transport. No images, GUI, DB or sockets.
The assertions inspect events and snapshot updates, never private guard fields.
"""
from types import SimpleNamespace
import unittest

from src.developer_api_state import DeveloperApiState


class Timeline:
    def __init__(self, initial=(9_000_000, 4_000), display="score"):
        self.out = []
        self.display = display
        self.generation = self.capture_generation = 1
        self.api = DeveloperApiState(self)
        self.ms = -1
        self.step(0, "play", initial)
        first = self.plays()[-1]
        assert first["play_id"] and first["data"]["active"]
        assert (first["data"]["score"], first["data"]["ex_score"]) == initial
        self.pid = first["play_id"]

    def play_generation(self):
        return self.generation

    def submit(self, topic, event, **kwargs):
        self.out.append((self.ms, topic, event, bool(kwargs.get("snapshot_only"))))

    def step(self, ms, mode, values=None):
        assert self.ms < ms
        self.ms = ms
        now = ms / 1000
        assert self.api.frame(True, (self.capture_generation, ms), sampled_at=now, now=now)
        self.api.transition(mode, now=now)
        if values is not None:
            score, ex = values
            reading = SimpleNamespace(score_display=self.display, score=score, ex_score=ex)
            self.api.observe_live(reading, 100_000 + ms, self.generation, sampled_at=now, now=now)

    def leave(self):
        self.step(100, "init")
        assert not self.plays()[-1]["data"]["active"]

    def plays(self):
        return [event for _, topic, event, _ in self.out if topic == "play"]

    def reactivated(self):
        return [(ms, e["data"]["score"], e["data"]["ex_score"], snap)
                for ms, topic, e, snap in self.out
                if ms > 100 and topic == "play" and e["data"]["active"]]

    def pending_after(self, ms):
        for at in range(self.ms + 100, ms, 100):
            self.step(at, "init")
        self.step(ms, "result_exscore" if self.display == "ex_score" else "result")
        return [e["play_id"] for _, topic, e, _ in self.out
                if topic == "result" and e["data"]["status"] == "pending"]


def plateau(before=(9_000_000, 4_000), after=(9_000_000, 9_000),
            display="score", last=721):
    run = Timeline(before, display)
    run.leave()
    for ms in range(421, last + 1, 100):
        run.step(ms, "play", after)
    return run


class TerminalReturn(unittest.TestCase):
    def test_repeated_false_secondary_ex(self):
        self.assertEqual(plateau().reactivated(), [])

    def test_repeated_false_primary_score(self):
        run = plateau((6_000_000, 4_000), (9_000_000, 4_000), last=821)
        self.assertEqual(run.reactivated(), [])

    def test_repeated_false_ex_only(self):
        run = plateau((None, 4_000), (None, 9_000), "ex_score")
        self.assertEqual(run.reactivated(), [])

    def test_no_deadline_renewal_by_repeated_jump(self):
        run = plateau()
        # First exit 100 ms. After the plateau the next init is at 821 ms.
        # At 10,101 ms the first deadline has expired by 1 ms.
        self.assertEqual(run.pending_after(10_101), [None])

    def test_positive_deadline_inclusive(self):
        run = plateau()
        self.assertEqual(run.pending_after(10_100), [run.pid])

    def test_single_rejected_jump_control(self):
        run = plateau(last=421)
        self.assertEqual(run.reactivated(), [])
        self.assertEqual(run.pending_after(10_101), [None])

    def test_uninterrupted_r9_control(self):
        run = Timeline()
        for ms in range(421, 1_222, 100):
            run.step(ms, "play", (9_000_000, 9_000))
        self.assertTrue(run.plays()[-1]["data"]["active"])
        self.assertFalse(any(e["data"]["ex_score"] == 9_000 for e in run.plays()))
        self.assertEqual(run.plays()[-1]["data"]["score"], 9_000_000)

    def test_recovery_in_original_range(self):
        run = plateau(last=621)
        self.assertEqual(run.reactivated(), [])
        run.step(721, "play", (9_000_000, 4_001))
        last = run.plays()[-1]
        self.assertEqual((last["play_id"], last["data"]["active"], last["data"]["ex_score"]),
                         (run.pid, True, 4_001))

    def test_valid_growth_in_other_field(self):
        run = plateau(after=(9_001_000, 9_000), last=421)
        last = run.plays()[-1]
        self.assertEqual((last["play_id"], last["data"]["active"], last["data"]["score"],
                          last["data"]["ex_score"]), (run.pid, True, 9_001_000, None))

    def test_valid_resume_must_not_release_other_fields_held_jump(self):
        run = plateau(last=621)
        self.assertEqual(run.reactivated(), [])
        for ms, score in ((721, 9_001_000), (821, 9_002_000)):
            run.step(ms, "play", (score, 9_000))
            last = run.plays()[-1]
            self.assertEqual((last["play_id"], last["data"]["active"], last["data"]["score"]),
                             (run.pid, True, score))
        self.assertFalse(any(e["data"]["ex_score"] == 9_000 for e in run.plays()),
                         run.reactivated())

    def test_quick_retry_control(self):
        run = Timeline()
        run.leave()
        for ms, values in ((421, (0, 0)), (521, (1_000, 2)), (621, (2_000, 4))):
            run.step(ms, "play", values)
        self.assertEqual(min(t[0] for t in run.reactivated()), 621)
        last = run.plays()[-1]
        self.assertTrue(last["play_id"] and last["play_id"] != run.pid)
        self.assertEqual(last["data"]["ex_score"], 4)

    def test_coherent_growth_counts_each_frame_once(self):
        run = plateau(last=421)
        run.step(521, "play", (9_000_000, 9_001))
        # Duplicate sample must not count toward the third distinct reading.
        run.api.observe_live(SimpleNamespace(score_display="score", score=9_000_000, ex_score=9002),
                             100521, 1, sampled_at=.521, now=.522)
        self.assertEqual(run.reactivated(), [])
        run.step(621, "play", (9_000_000, 9_002))
        self.assertEqual(run.reactivated()[-1][:3], (621, 9_000_000, 9_002))
        self.assertEqual(run.plays()[-1]["play_id"], run.pid)

    def test_short_missing_and_mode_subscription_changes_restart_streak_not_allowance(self):
        for change in ("missing", "display", "subscription", "screen"):
            with self.subTest(change=change):
                run = plateau(last=421)
                run.step(521, "play", (9_000_000, 9_001))
                if change == "missing":
                    run.step(621, "play", (None, None))
                elif change == "display":
                    run.display = "ex_score"
                elif change == "subscription":
                    run.generation += 1
                else:
                    run.step(621, "init")
                # Still outside frozen 3368 allowance, despite time passing.
                # Two samples after interruption are insufficient, third works.
                for ms, ex in ((721, 9_002), (821, 9_003)):
                    run.step(ms, "play", (None if run.display == "ex_score" else 9_000_000, ex))
                    self.assertEqual(run.reactivated(), [])
                run.step(921, "play", (None if run.display == "ex_score" else 9_000_000, 9_004))
                self.assertEqual(run.plays()[-1]["play_id"], run.pid)
                self.assertEqual(run.plays()[-1]["data"]["ex_score"], 9004)

    def test_new_chart_or_capture_generation_does_not_inherit_rejected_evidence(self):
        for change in ("select", "source"):
            with self.subTest(change=change):
                run = plateau(last=421)
                run.step(521, "play", (9_000_000, 9001))
                if change == "select":
                    run.step(621, "select")
                    run.step(721, "detect")
                else:
                    run.capture_generation += 1
                run.step(821, "play", (1000, 1))
                self.assertNotEqual(run.plays()[-1]["play_id"], run.pid)
                self.assertEqual(run.plays()[-1]["data"]["ex_score"], 1)

    def test_valid_other_field_resume_preserves_unfinished_growth_count(self):
        run = plateau(last=421)
        run.step(521, "play", (9_001_000, 9001))
        self.assertTrue(run.plays()[-1]["data"]["active"])
        self.assertIsNone(run.plays()[-1]["data"]["ex_score"])
        # The next distinct frame is the third, not the fourth or a reset.
        run.step(621, "play", (9_002_000, 9002))
        self.assertEqual(run.plays()[-1]["data"]["ex_score"], 9002)

    def test_rejected_continuation_does_not_change_accepted_plateau_timestamp(self):
        run = plateau(last=621)
        self.assertEqual(run.api._accepted, [(9_000_000, 0), (4000, 0)])
        self.assertEqual(run.api._play_gap[2], .1)
        self.assertEqual(run.api._suspect[1][3], 3368)

    def test_retry_evidence_does_not_cross_subscription_or_display_change(self):
        for change in ("subscription", "mode"):
            with self.subTest(change=change):
                run = Timeline()
                run.leave()
                run.step(421, "play", (0, 0))
                run.step(521, "play", (1000, 2))
                if change == "subscription":
                    run.generation += 1
                else:
                    run.display = "ex_score"
                run.step(621, "play", (None if run.display == "ex_score" else 2000, 4))
                self.assertEqual(run.reactivated(), [])
                run.step(721, "play", (0, 0))
                run.step(821, "play", (1000, 2))
                run.step(921, "play", (2000, 4))
                self.assertNotEqual(run.plays()[-1]["play_id"], run.pid)


class TerminalReturnWire(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_jump_never_leaks_to_wire_or_reconnect_snapshot(self):
        import asyncio
        import json
        from websockets.asyncio.client import connect
        from src.developer_api_transport import DeveloperApiServer

        server = DeveloperApiServer(0)
        api = DeveloperApiState(server)
        server.start(api.initial())

        async def recv(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 3))

        async def until(peer, predicate):
            seen = []
            async with asyncio.timeout(5):
                while True:
                    e = await recv(peer)
                    seen.append(e)
                    if predicate(e):
                        return seen

        def step(ms, mode, values=None):
            t = ms / 1000
            self.assertTrue(api.frame(True, (1, ms), sampled_at=t, now=t))
            api.transition(mode, now=t)
            if values is not None:
                api.observe_live(SimpleNamespace(score_display="score", score=values[0], ex_score=values[1]),
                                 100000 + ms, server.play_generation(), sampled_at=t, now=t)

        try:
            async with asyncio.timeout(5):
                while not server.bound_port:
                    await asyncio.sleep(.01)
            url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play"
            async with connect(url, proxy=None) as peer:
                await recv(peer)
                generation = server.play_generation()
                step(0, "play", (9_000_000, 4000))
                first = (await until(peer, lambda e: e["data"]["ex_score"] == 4000))[-1]
                pid = first["play_id"]
                step(100, "init")
                for ms in (421, 521, 621, 721):
                    step(ms, "play", (9_000_000, 9000))
                inactive = (await until(peer, lambda e: not e["data"]["active"]))[-1]
                self.assertEqual(inactive["play_id"], pid)
                # Explicit snapshot from another connection, while the same
                # generation is still subscribed, must not reveal a trial.
                async with connect(url, proxy=None) as snapshot_peer:
                    snapshot = await recv(snapshot_peer)
                    self.assertFalse(snapshot["data"]["active"])
                    self.assertIsNone(snapshot["data"]["ex_score"])
            async with asyncio.timeout(5):
                while server.play_generation() is not None:
                    await asyncio.sleep(.01)

            async with connect(url, proxy=None) as peer:
                snapshot = await recv(peer)
                self.assertNotEqual(server.play_generation(), generation)
                self.assertFalse(snapshot["data"]["active"])
                self.assertIsNone(snapshot["data"]["ex_score"])
                step(821, "play", (9_001_000, 9000))
                step(921, "play", (9_002_000, 9000))
                events = await until(peer, lambda e: e["data"]["score"] == 9_002_000)
                self.assertTrue(all(e["data"]["ex_score"] is None for e in events))
                self.assertEqual(events[-1]["play_id"], pid)
                async with connect(url, proxy=None) as snapshot_peer:
                    snapshot = await recv(snapshot_peer)
                    self.assertTrue(snapshot["data"]["active"])
                    self.assertEqual(snapshot["data"]["score"], 9_002_000)
                    self.assertIsNone(snapshot["data"]["ex_score"])
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))


if __name__ == "__main__":
    unittest.main(verbosity=2)
