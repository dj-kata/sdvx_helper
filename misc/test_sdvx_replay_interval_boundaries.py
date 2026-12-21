"""R11 strict metrics are independent of visible annotation segmentation."""
import unittest

from misc.s2b_replay_checks import Interval, StreamHealth, phase_at

LAYERS = ("raw", "guard", "wire")


class IntervalBoundaryTests(unittest.TestCase):
    def test_adjacent_visible_rows_have_identical_metrics_and_verdict(self):
        for vals in ((1_200_000, 1_150_000, 1_151_000), (None, None, 1_151_000), (0, 1, 2)):
            with self.subTest(values=vals):
                results = []
                for plan in ([Interval("visible", 0, 300)], [
                    Interval("visible", 0, 100), Interval("visible", 100, 200),
                    Interval("visible", 200, 300),
                ]):
                    stream = StreamHealth("score", plan)
                    for i, value in enumerate(vals):
                        stream.observe(i*100, phase_at(plan, i*100, None), True,
                                       [("score", value, 200+i)]*3)
                    results.append(stream.summary())
                self.assertEqual(*results)
                report = results[0]
                self.assertEqual(report["passed"], vals[0] == 0)
                for layer in LAYERS:
                    field = report["layers"][layer]["fields"]["score"]
                    self.assertEqual(field["regressions"], vals[0] == 1_200_000)
                    self.assertEqual(field["longest_missing_ticks"], 2 if vals[0] is None else 0)
                    self.assertEqual(field["longest_missing_ms"], 200 if vals[0] is None else 0)

    def test_real_fade_or_gap_breaks_the_visible_interval(self):
        for barrier in ([], [Interval("fade", 100, 300)]):
            with self.subTest(barrier=barrier):
                plan = [Interval("visible", 0, 100), *barrier, Interval("visible", 300, 600)]
                stream = StreamHealth("score", plan)
                for t, score in [(0, 200), (300, 10), (400, None), (500, 20)]:
                    stream.observe(t, phase_at(plan, t, None), True, [("score", score, 1)]*3)
                fields = stream.summary()["layers"]["wire"]["fields"]
                self.assertEqual(fields["score"]["regressions"], 0)
                self.assertEqual(fields["score"]["longest_missing_ms"], 100)

    def test_unavailable_capture_closes_missing_duration_even_in_merged_phase(self):
        plan = [Interval("visible", 0, 100), Interval("visible", 100, 800)]
        stream = StreamHealth("score", plan)
        stream.observe(0, "visible", True, [("score", None, 0)]*3)
        stream.observe(100, "visible", False, [(None, None, None)]*3)
        stream.observe(500, "visible", True, [("score", None, 1)]*3)
        stream.observe(610, "visible", True, [("score", 10, 2)]*3)
        score = stream.summary()["layers"]["wire"]["fields"]["score"]
        self.assertEqual(score["longest_missing_ticks"], 1)
        self.assertEqual(score["longest_missing_ms"], 110)


if __name__ == "__main__":
    unittest.main()
