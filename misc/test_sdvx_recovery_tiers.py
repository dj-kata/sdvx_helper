"""R10 regressions for multi-level misreads, independent of the OCR profile."""
import unittest

from misc.test_sdvx_after_burst import Timeline


class RecoveryTierTests(unittest.TestCase):
    def test_many_lower_tiers_do_not_replace_the_pre_jump_floor(self):
        for mode, field, step, base, offset in (
            ("score", "score", 1000, 1_000_000, 600_000),
            ("score", "ex_score", 1, 150, 1500),
            ("ex_score", "ex_score", 1, 150, 1500),
        ):
            for levels in (2, 5, 10):
                with self.subTest(mode=mode, field=field, levels=levels):
                    play = Timeline(mode)
                    def play_value(value):
                        other = 250 + play.index if mode == "score" else None
                        n, e = (value, other) if field == "score" else (other, value)
                        d = play.sample(n, e)["data"]
                        self.assertEqual(d["ex_score" if field == "score" else "score"], other)
                        return d[field]
                    for value in (base, base + step, base + 2*step):
                        self.assertEqual(play_value(value), value)
                    for x in range(levels, 0, -1):
                        tier = [base + offset*x + step*i for i in range(7)]
                        actual = [play_value(value) for value in tier]
                        self.assertEqual(actual[:2], [None, None])
                        self.assertEqual(actual[2:], tier[2:])
                    # Never replace the floor with values below the last trusted trajectory.
                    for x in (base-3*step, base-2*step, base-step):
                        self.assertIsNone(play_value(x))
                    tail = [base + step*(80+i) for i in range(100)]
                    actual = [play_value(value) for value in tail]
                    self.assertEqual(actual, [None, None]+tail[2:])
                    # Rejoining the initial range does establish a new floor.
                    for x in (tail[0]-2*step, tail[0]-step, tail[0]):
                        self.assertIsNone(play_value(x))

    def test_ambiguous_lower_series_after_real_jump_and_after_a_gap(self):
        play = Timeline("ex_score")
        out = lambda value: play.sample(None, value)["data"]["ex_score"]
        for x in (150,151,152):
            self.assertEqual(out(x), x)
        self.assertEqual([out(x) for x in (4153,4154,4155,4156)], [None,None,4155,4156])
        # Neither a flat low read nor evidence straddling a short drop/reconnect suffices.
        self.assertEqual([out(x) for x in (2157,2157,2157,2158)], [None]*4)
        play.state.frame(False, now=play.index/10)
        play.index += 1
        play.generation += 1
        self.assertEqual([out(x) for x in (2159,2160,2161)], [None,None,2161])
        # Value-only logic cannot rule out 2161; it must not become the floor.
        self.assertEqual([out(x) for x in (150,149,148)], [None]*3)
        self.assertEqual([out(x) for x in (4165,4166,4167)], [4165,4166,4167])
        first = play.messages[-1]["play_id"]
        play.sample(None, None, mode="select")
        self.assertEqual(out(0), 0)
        self.assertNotEqual(play.messages[-1]["play_id"], first)


if __name__ == "__main__":
    unittest.main()
