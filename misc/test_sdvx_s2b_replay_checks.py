"""Isolated strict-gate tests. The real capture is not a CI fixture."""
import argparse
from collections import Counter
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from misc import replay_s2b_calibration as cli
from misc.s2b_replay_checks import Interval, Signal, StreamHealth, phase_at, phase_plan

NONE = (None, None, None)


class StreamHealthTests(unittest.TestCase):
    def test_hidden_normal_and_zero_are_not_an_ex_loss(self):
        intervals = [Interval("visible", 0, 40), Interval("fade", 40, 70),
                     Interval("visible", 70, 100)]
        health = StreamHealth("ex_score", intervals)
        health.observe(0, "visible", True, [("ex_score", None, 0)] * 3)
        health.observe(20, "visible", False, [NONE] * 3)  # unavailable capture
        health.observe(50, "fade", True, [NONE] * 3)
        health.observe(80, "visible", True, [("ex_score", None, 1)] * 3)
        report = health.summary()
        self.assertTrue(report["passed"])
        self.assertEqual(report["visible_images"], 2)
        self.assertNotIn("score", report["layers"]["wire"]["fields"])
        self.assertEqual(report["layers"]["wire"]["fields"]["ex_score"]["present"], 2)

    def test_unlabelled_regression_loss_and_disappearing_mode_fail_per_layer(self):
        health = StreamHealth("score", [Interval("visible", 0, 1000)])
        health.observe(0, "visible", True, [("score", 0, 0)] * 3)
        health.observe(100, "visible", True, [("score", 1_000_000, 100)] * 3)
        health.observe(195, "visible", True, [("score", 10, 101), ("score", None, 101), NONE])
        health.observe(320, "visible", True, [("score", 20, 102), ("score", None, 102), NONE])
        health.observe(465, "visible", True, [("score", 30, 103)] * 3)
        report = health.summary()
        self.assertFalse(report["passed"])
        self.assertIn("raw:score:regression", report["failures"])
        self.assertIn("wire:mode_missing", report["failures"])
        self.assertIn("wire:ex_score:missing", report["failures"])
        score = report["layers"]["guard"]["fields"]["score"]
        self.assertEqual((score["longest_missing_ticks"], score["longest_missing_ms"]), (2, 270))

    def test_capture_loss_closes_the_observable_missing_spell(self):
        signal = Signal()
        signal.observe(None, 100)
        signal.break_gap(225)
        signal.observe(None, 610)
        signal.observe(1, 720)
        self.assertEqual(signal.longest_missing_ticks, 1)
        self.assertEqual(signal.longest_missing_ms, 125)

    def test_intervals_not_point_labels_control_phase_end(self):
        intervals = [Interval("visible", 0, 100), Interval("fade", 100, 200),
                     Interval("visible", 200, 300)]
        self.assertEqual(phase_at(intervals, 101, None), "fade")
        self.assertEqual(phase_at(intervals, 200, None), "visible")
        self.assertEqual(phase_at(intervals, 300, None), "unclassified")
        self.assertEqual(phase_at(None, 101, None), "unclassified")
        self.assertEqual(phase_at(None, 101, {"phase": "fade"}), "fade")

    def test_strict_fails_for_play_images_outside_plan_and_hidden_scores(self):
        health = StreamHealth("ex_score", [Interval("visible", 0, 100)])
        health.observe(1, "visible", True, [("ex_score", 0, 0)] * 3)
        health.observe(101, "unclassified", True, [("ex_score", None, 2)] * 3)
        report = health.summary()
        self.assertIn("unclassified-play-images", report["failures"])
        self.assertIn("wire:hidden_score_leaks", report["failures"])

    def test_reject_overlapping_intervals(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "phases.json"
            path.write_text(json.dumps({"score": [
                dict(phase="visible", start_ms=0, end_ms=100),
                dict(phase="fade", start_ms=99, end_ms=200),
            ]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                phase_plan(path, ("score",))

    def test_labels_can_pass_while_cli_strict_exits_one(self):
        labels = [{"observed_display": mode, "tick": 1} for mode in ("score", "ex")]
        fake = dict(counts=Counter(), label_check={"passed": True},
                    continuous_check={"passed": False, "failures": ["raw:score:regression"]})
        with (patch.object(cli, "read_jsonl", return_value=labels),
              patch.object(cli, "phase_plan", return_value={"score": [], "ex": []}),
              patch.object(cli, "replay", return_value=fake),
              redirect_stdout(StringIO())):
            args = argparse.Namespace(capture=Path("."), calibration=cli.DEFAULT_CALIBRATION, strict=False, labels=None)
            self.assertEqual(asyncio.run(cli.run(args)), 0)
            args.strict = True
            self.assertEqual(asyncio.run(cli.run(args)), 1)


if __name__ == "__main__":
    unittest.main()
