"""Exercise continuous fresh frames, from the S2b repository root.

    python -B path/to/test_sdvx_sustained_jump.py
No user data or network required. Only the public state transitions are driven.
"""
import unittest
from src.developer_api_state import DeveloperApiState
from src.play_score_reader import PlayScoreReading


class Sink:
    def __init__(self):
        self.latest = None

    def play_generation(self):
        return 1

    def submit(self, topic, event, **options):
        if topic == "play":
            self.latest = event
        return True


class SustainedJumpTests(unittest.TestCase):
    def replay(self, field, values):
        sink = Sink()
        state = DeveloperApiState(sink)
        first_id = None
        result = []
        for i, value in enumerate(values):
            t = i / 10
            self.assertTrue(state.frame(True, (1, i), sampled_at=t, now=t))
            state.transition("play", now=t)
            reading = (PlayScoreReading("ex_score", None, value) if field == "ex_score"
                       else PlayScoreReading("score", value, 150+i))
            state.observe_live(reading, 10000+i*100, 1, now=t)
            event = sink.latest
            if i == 0:
                first_id = event["play_id"]
                self.assertIsNotNone(first_id)
            self.assertEqual(event["play_id"], first_id)
            data = event["data"]
            self.assertTrue(data["active"])
            self.assertEqual(data["score_display"], field)
            self.assertEqual(data[field+"_valid"], data[field] is not None)
            if field == "ex_score":
                self.assertIsNone(data["score"])
                self.assertFalse(data["valid"] or data["score_valid"])
                if data["ex_score"] is None:
                    self.assertIsNone(data["observed_at_ms"])
            else:
                self.assertEqual(data["ex_score"], 150+i)
                self.assertTrue(data["ex_score_valid"])
            result.append(data[field])
        return result

    def check_run(self, field, baseline, high, repeats, inc):
        tail = [baseline+i*inc for i in range(1,101)]
        got = self.replay(field, [baseline]+[high]*repeats+tail)
        during, recovery = got[1:1+repeats], got[1+repeats:]
        leaks = [i for i,v in enumerate(during,1) if v is not None]
        self.assertEqual(got[0],baseline)
        self.assertFalse(leaks, f"First leaked high at {leaks[0]*100 if leaks else 0} ms. "
                         f"Missing after correction {recovery.count(None)}/100")
        # All corrected samples are within the ordinary allowed increment.
        self.assertEqual(recovery, tail)

    def test_ex_four_equal_readings(self):
        self.check_run("ex_score",150,2150,4,1)

    def test_normal_four_equal_readings(self):
        self.check_run("score",1_000_000,2_000_000,4,1000)

    def test_ex_extend_existing_test(self):
        self.check_run("ex_score",150,9150,13,1)

    def test_normal_extend_existing_test(self):
        self.check_run("score",1_000_000,9_000_000,21,1000)

    def test_genuine_stable_score_remains_valid(self):
        for mode, stable in (("ex_score",0),("ex_score",150),("score",1_000_000)):
            self.assertEqual(self.replay(mode,[stable]*31),[stable]*31)

    def test_single_bad_read_then_correction(self):
        self.check_run("ex_score",150,2150,1,1)
        self.check_run("score",1_000_000,2_000_000,1,1000)

    def test_distinct_growth_confirms_jump(self):
        # A genuinely increasing run can clear the hold.
        self.assertEqual(self.replay("ex_score",[150,4150,4151,4152,4153]),
                         [150,None,None,4152,4153])

    def test_growth_after_repeats_needs_three_distinct_values(self):
        self.assertEqual(self.replay("ex_score",[150,2150,2150,2150,2151,2152]),
                         [150,None,None,None,None,2152])

    def test_oscillation_cannot_escape_the_original_allowance(self):
        vals = [150, *([2150, 2149] * 15), 151]
        self.assertEqual(self.replay("ex_score", vals), [150] + [None]*30 + [151])

    def test_repeated_within_limit_high_can_recover(self):
        for field, baseline, high, step in (
            ("ex_score", 150, 950, 1),
            ("score", 1_000_000, 1_400_000, 1000),
        ):
            with self.subTest(field=field):
                tail = [baseline+i*step for i in range(1,101)]
                result = self.replay(field, [baseline, high, high]+tail)
                self.assertEqual(result[3:], [None, None]+tail[2:])

    def test_first_repeated_high_has_no_corroborated_floor(self):
        self.assertEqual(self.replay("ex_score", [950,950,950,150,151,152]),
                         [950,950,950,None,None,152])

    def test_confirmed_floor_survives_a_normal_plateau(self):
        confirmed = [150,151,152]+[152]*10
        vals = confirmed + [50,51,52,151,152,153]
        self.assertEqual(self.replay("ex_score", vals), confirmed+[None]*4+[152,153])

    def test_hold_streak_restarts_across_capture_or_display_changes(self):
        for change in ("capture", "display", "subscription"):
            with self.subTest(change=change):
                sink = Sink()
                state = DeveloperApiState(sink)
                def frame(i, mode, value):
                    t = i/10
                    self.assertTrue(state.frame(True, (1,i), sampled_at=t, now=t))
                    state.transition("play", now=t)
                    state.observe_live(PlayScoreReading(mode, None, value),
                                       10000+i*100, sink.play_generation(), now=t)
                    return sink.latest["data"]["ex_score"]
                self.assertEqual(frame(0, "ex_score", 150), 150)
                self.assertIsNone(frame(1, "ex_score", 9150))
                self.assertIsNone(frame(2, "ex_score", 9151))
                if change == "capture":
                    state.frame(False, now=.25)
                elif change == "subscription":
                    sink.play_generation = lambda: 2
                again = "score" if change == "display" else "ex_score"
                self.assertIsNone(frame(3, again, 9152))
                self.assertEqual(frame(4, again, 151), 151)


if __name__ == "__main__":
    unittest.main(verbosity=2)
