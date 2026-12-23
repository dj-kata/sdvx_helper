"""S2b regression checks for captions with no normal-score field."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from misc.test_play_score_reader import synthetic_calibration, synthetic_frame, synthetic_json
from misc.verify_play_scores import ExpectedFrame, ReplaySink, compare, evaluate
from src.developer_api_state import DeveloperApiState
from src.play_score_reader import PlayScoreCalibration, PlayScoreReader, PlayScoreReading


class ExOnlyTests(unittest.TestCase):
    def make_reader(self):
        base = synthetic_calibration()
        config = synthetic_json(base)
        config["modes"]["ex_score"]["score"] = None
        with TemporaryDirectory() as temp:
            path = Path(temp) / "fixture.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            return base, PlayScoreReader(PlayScoreCalibration.from_json(path))

    def test_layout_can_explicitly_disable_hidden_score(self):
        # Deliberately place a readable number in the old, now hidden slot.
        base, reader = self.make_reader()
        for value in (0, 348):
            result = reader.read(synthetic_frame(base, "ex_score", "7654321", str(value)))
            self.assertEqual((result.score_display, result.score, result.ex_score),
                             ("ex_score", None, value))
            self.assertFalse(result.score_valid or result.valid)
            self.assertTrue(result.ex_score_valid)
            self.assertFalse(result.digit_issues)

    def test_primary_field_cannot_be_disabled(self):
        for mode in ("score", "ex_score"):
            with self.subTest(mode=mode), TemporaryDirectory() as temp:
                config = synthetic_json(synthetic_calibration())
                config["modes"][mode][mode] = None
                path = Path(temp) / "bad.json"
                path.write_text(json.dumps(config), encoding="utf-8")
                with self.assertRaises(ValueError):
                    PlayScoreCalibration.from_json(path)

    def _evaluate(self, ex_glyph, hidden_glyph="", include_normal=True,
                  expected_score=None, expected_ex=0):
        # Isolate the acceptance rule. The old two-field layout can also
        # return (None, 0) for a blank secondary area and a real EX zero.
        fixture = synthetic_calibration()
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            rows = []
            if include_normal:
                synthetic_frame(fixture, "score", "1234567", "1234").save(root / "n.png")
                rows.append(ExpectedFrame("n.png", "normal", 0, "score", 1234567, 1234))
            synthetic_frame(fixture, "ex_score", hidden_glyph, ex_glyph).save(root / "e.png")
            rows.append(ExpectedFrame("e.png", "ex", 0, "ex_score", expected_score, expected_ex))
            output = []
            ok = evaluate(root, rows, PlayScoreReader(fixture),
                          lambda image, _: (image, "play"), output.append)
            return ok, json.loads(output[-1])

    def test_two_modes_with_visible_scores_pass(self):
        ok, report = self._evaluate("00000")
        for group in ("by_expected_mode", "published_by_expected_mode"):
            for mode in ("score", "ex_score"):
                self.assertEqual(report[group][mode]["correct"], 1)
        self.assertTrue(ok, report.get("acceptance_rule"))

    def test_fake_normal_zero_is_incorrect(self):
        ok, report = self._evaluate("00000", "0")
        self.assertFalse(ok)
        for group in ("by_expected_mode", "published_by_expected_mode"):
            self.assertEqual(report[group]["ex_score"]["incorrect"], 1)

    def test_missing_all_ex_values_cannot_pass(self):
        ok, report = self._evaluate("")
        self.assertFalse(ok)
        for group in ("by_expected_mode", "published_by_expected_mode"):
            self.assertEqual(report[group]["ex_score"]["missing"], 1)

    def test_correct_label_without_digits_is_insufficient(self):
        ok, report = self._evaluate("", expected_ex=None)
        self.assertFalse(ok)
        self.assertEqual(report["by_expected_mode"]["ex_score"]["correct"], 1)

    def test_only_secondary_value_is_insufficient(self):
        ok, report = self._evaluate("", "123", expected_score=123, expected_ex=None)
        self.assertFalse(ok)
        self.assertEqual(report["by_expected_mode"]["ex_score"]["correct"], 1)

    def test_ex_only_dataset_does_not_pass_joint_verification(self):
        self.assertFalse(self._evaluate("0", include_normal=False)[0])

    def test_single_value_in_hidden_field_is_a_swap_even_at_zero(self):
        expected = ExpectedFrame("e.png", "ex", 0, "ex_score", None, 0)
        self.assertEqual(compare(expected, PlayScoreReading("ex_score", 0, None)),
                         ("incorrect", True))

    def test_transition_to_ex_zero_clears_normal_only(self):
        sink = ReplaySink()
        state = DeveloperApiState(sink)
        state.frame(True, now=0.0)
        state.transition("play", now=0.0)
        state.observe_live(PlayScoreReading("score", 100, None), 1000, 1, now=0.0)
        self.assertEqual(sink.latest["score"], 100)
        state.frame(True, now=0.1)
        state.observe_live(PlayScoreReading("ex_score", None, 0), 1100, 1, now=0.1)
        expected = dict(active=True, score_display="ex_score", score=None,
                        ex_score=0, score_valid=False, ex_score_valid=True,
                        valid=False, observed_at_ms=1100)
        self.assertEqual({k: sink.latest[k] for k in expected}, expected)

    def test_reader_and_replay_cover_carries_missing_digits_and_restart(self):
        base, reader = self.make_reader()
        sink = ReplaySink()
        state = DeveloperApiState(sink)
        state.frame(True, now=0)
        state.transition("play", now=0)
        for i, glyph in enumerate(("00099", "00100", "00101", "")):
            t = i * .1
            state.frame(True, now=t)
            reading = reader.read(synthetic_frame(base, "ex_score", "7654321", glyph))
            self.assertEqual((reading.score_display, reading.score, reading.ex_score),
                             ("ex_score", None, int(glyph) if glyph else None))
            state.observe_live(reading, 1000 + i * 100, 1, now=t)
            self.assertEqual(sink.latest["ex_score"], reading.ex_score)
        self.assertIsNone(sink.latest["observed_at_ms"])
        self.assertFalse(sink.latest["valid"] or sink.latest["score_valid"] or sink.latest["ex_score_valid"])
        state.frame(False, now=.5)
        self.assertIsNone(sink.latest["score_display"])
        state.frame(True, now=3)
        state.transition("play", now=3)
        state.observe_live(reader.read(synthetic_frame(base, "ex_score", "7654321", "00000")), 4000, 1, now=3)
        self.assertEqual((sink.latest["score"], sink.latest["ex_score"]), (None, 0))

    def test_repeated_implausible_high_values_do_not_become_valid(self):
        for mode, values in (
            ("ex_score", [(None, 150), *[(None, 9150)] * 4, (None, 153)]),
            ("score", [(1_000_000, 150), *[(9_000_000, 151)] * 4, (1_010_000, 153)]),
        ):
            with self.subTest(mode=mode):
                sink = ReplaySink()
                state = DeveloperApiState(sink)
                for i, (score, ex_score) in enumerate(values):
                    t = i / 10
                    state.frame(True, now=t)
                    state.transition("play", now=t)
                    state.observe_live(PlayScoreReading(mode, score, ex_score), 1000 + i * 100, 1, now=t)
                    field, value = ("ex_score", ex_score) if mode == "ex_score" else ("score", score)
                    self.assertEqual(sink.latest[field], value if i in (0, len(values)-1) else None)
                    if mode == "score":
                        self.assertEqual(sink.latest["ex_score"], ex_score)


if __name__ == "__main__":
    unittest.main(verbosity=2)
