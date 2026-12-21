"""Regression tests for the live guard, using synthetic ticks only."""
import unittest

from src.developer_api_state import DeveloperApiState
from src.play_score_reader import PlayScoreReading


class Timeline:
    def __init__(self, mode="score"):
        self.mode = mode
        self.generation = 1
        self.state = DeveloperApiState(self)
        self.messages = []
        self.index = 0

    def play_generation(self):
        return self.generation

    def submit(self, topic, envelope, **kwargs):
        if topic == "play":
            self.messages.append(envelope)
        return True

    def sample(self, normal, ex, mode=None):
        i = self.index
        self.index += 1
        t = i / 10
        assert self.state.frame(True, (1, i), sampled_at=t, now=t)
        self.state.transition(mode or "play", now=t)
        if mode is None:
            self.state.observe_live(PlayScoreReading(self.mode, normal, ex), 10_000+i*100,
                                    self.generation, now=t)
        return self.messages[-1] if self.messages else None


class AfterBurstTests(unittest.TestCase):
    def test_three_to_ten_frame_shift_recovers_without_affecting_other_field(self):
        for mode, field, start, offset, step in (
            ("score", "score", 1_000_000, 1_000_000, 1000),
            ("score", "ex_score", 150, 2000, 1),
            ("ex_score", "ex_score", 150, 2000, 1),
        ):
            for burst in (3, 4, 5, 10):
                with self.subTest(mode=mode, field=field, burst=burst):
                    play = Timeline(mode)
                    outputs = []
                    for i in range(burst + 12):
                        correct = start + i*step
                        sample = correct + (offset if 2 <= i < 2 + burst else 0)
                        unaffected = 500 + i
                        normal = sample if field == "score" else (1000 + i if mode == "score" else None)
                        ex = sample if field == "ex_score" else unaffected
                        d = play.sample(normal, ex)["data"]
                        other = "score" if field == "ex_score" else "ex_score"
                        self.assertEqual(d[other], normal if other == "score" else ex)
                        outputs.append(d[field])
                    tail = range(2+burst, len(outputs))
                    self.assertEqual(outputs[2:2+burst], [None, None]+
                                     [start+i*step+offset for i in range(4, 2+burst)])
                    self.assertEqual(outputs[2+burst:], [None, None]+[start+i*step for i in tail[2:]])

    def test_gap_below_floor_and_flat_repeat_do_not_count_as_fresh_evidence(self):
        play = Timeline("ex_score")
        out = lambda value: play.sample(None, value)["data"]["ex_score"]
        for x in [140, 150, 151, 152, 2153, 2154, 2155, 2156]:
            out(x)
        for x in [140, 141, 142, 143, 156, 157, None]:
            self.assertIsNone(out(x))
        for x in [158]*5 + [159]*3:
            self.assertIsNone(out(x))
        self.assertEqual(out(160), 160)
        # Recovery established a new floor: old values cannot take over again.
        for x in [151,152,153]:
            self.assertIsNone(out(x))

    def test_short_gap_breaks_count_but_not_initial_allowance(self):
        for gap in ("missing-digit", "missing-capture"):
            with self.subTest(gap=gap):
                play = Timeline("ex_score")
                out = lambda value: play.sample(None, value)["data"]["ex_score"]
                for x in (150, 151, 152):
                    self.assertEqual(out(x), x)
                self.assertIsNone(out(2153))
                if gap == "missing-digit":
                    self.assertIsNone(out(None))
                else:
                    play.state.frame(False, now=.4)
                    play.index += 1
                self.assertIsNone(out(2155))  # larger elapsed allowance must not let this through
                self.assertIsNone(out(2156))
                self.assertEqual(out(2157), 2157)
                self.assertIsNone(out(158))
                self.assertIsNone(out(159))
                self.assertEqual(out(160), 160)

    def test_genuine_jump_and_plateau_keep_current_publication_behavior(self):
        play = Timeline("ex_score")
        values = [150, 151, 2152, 2153, 2154, 2155] + [2155] * 12 + [2156]
        results = [play.sample(None, x)["data"]["ex_score"] for x in values]
        self.assertEqual(results, values[:2] + [None, None] + values[4:])

    def test_resubscribe_restarts_evidence_but_keeps_floor(self):
        play = Timeline("ex_score")
        first = play.sample(None, 150)
        for x in [151, 152, 2153, 2154, 2155, 2156, 156, 157]:
            play.sample(None, x)
        play.generation += 1
        for x in [100, 101, 102, 158, 159]:
            new = play.sample(None, x)
            self.assertEqual(first["play_id"], new["play_id"])
            self.assertIsNone(new["data"]["ex_score"])
        new = play.sample(None, 160)
        self.assertEqual(first["play_id"], new["play_id"])
        self.assertEqual(new["data"]["ex_score"], 160)

    def test_same_chart_new_play_restarts_at_zero(self):
        from types import SimpleNamespace
        play = Timeline()
        play.sample(None, None, mode="select")
        play.state.selection("Same chart", SimpleNamespace(name="exhaust"), 18)
        first = play.sample(100_000, 200)
        for score, ex in [(110_000, 210), (120_000, 220), (1_100_000, 230),
                          (1_101_000, 240), (1_102_000, 250), (1_103_000, 260)]:
            play.sample(score, ex)
        play.sample(None, None, mode="select")
        play.state.selection("Same chart", SimpleNamespace(name="exhaust"), 18)
        again = play.sample(0, 0)
        self.assertNotEqual(again["play_id"], first["play_id"])
        self.assertEqual(again["data"]["music"], first["data"]["music"])
        self.assertEqual((again["data"]["score"], again["data"]["ex_score"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
