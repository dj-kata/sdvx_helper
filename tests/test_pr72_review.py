"""Offline PR #72 review. Synthetic only. Run with the repository on PYTHONPATH.

The tests specify the expected behavior after R10/R11. The current draft
fails the two background checks and the chart-key check. If the final
evaluation API uses a different name for 'key', adjust that label here.
"""
from hashlib import sha256
import unittest

from PIL import Image, ImageDraw
from tools import select_propose_image as vision
from tools.benchmark_select_propose import stage_counts
from tools.demo_select_propose import draw_digit, difficulty_image


def badge(level, background, slot='exh'):
    # A numeric fixture using the repository's synthetic digit font.
    im = Image.new("RGB", (84, 72), background)
    draw = ImageDraw.Draw(im)
    draw_digit(draw, 20, 9, level // 10)
    draw_digit(draw, 45, 9, level % 10)
    # Distinct horizontal glyph patterns provide a separate slot cue.
    start = 9 if slot == 'exh' else 44
    for x in range(start, start + 30, 6):
        draw.rectangle((x, 52, x + 2, 61), fill="white")
    return im


class TestRightBadge(unittest.TestCase):
    def setUp(self):
        self.bg1 = (86, 40, 48)
        self.bg2 = (146, 87, 89)
        self.refs = {
            ("exh", lv): [vision._right_feature(badge(lv, bg))]
            for lv, bg in [(16, self.bg1), (18, self.bg2)]
        }
        self.refs[("adv", 12)] = [
            vision._right_feature(badge(12, (42, 38, 68), "adv"))
        ]

    def test_control_exact_labels(self):
        for level, bg in [(16, self.bg1), (18, self.bg2)]:
            self.assertEqual(vision.right_measure(
                badge(level, bg), self.refs, "exh", level)["status"], "match")
            self.assertEqual(vision.right_measure(
                badge(level, bg), self.refs, "exh", 34 - level)["status"], "conflict")

    def test_r10_no_false_match(self):
        detail = vision.right_measure(badge(16, self.bg2), self.refs, "exh", 18)
        self.assertIn(detail["status"], {"unverified", "conflict"}, detail)

    def test_r10_no_false_conflict(self):
        detail = vision.right_measure(badge(16, self.bg2), self.refs, "exh", 16)
        self.assertIn(detail["status"], {"unverified", "match"}, detail)

    def test_r10_same_background_different_level(self):
        # Level 16 and 18 have the same slot shape and same background.
        refs = {("exh", 16): [vision._right_feature(badge(16, self.bg2))],
                ("exh", 18): [vision._right_feature(badge(18, self.bg2))],
                ("adv", 12): self.refs[("adv", 12)]}
        result = vision.right_measure(badge(16, self.bg2), refs, "exh", 18)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["level_details"]["value"], 16)
        self.assertEqual(result["slot_details"]["value"], "exh")
        self.assertEqual(result["level_details"]["label_count"], 3)
        self.assertEqual(result["slot_details"]["label_count"], 2)

    def test_r10_same_level_different_slot_and_background(self):
        refs = {("exh", 16): [vision._right_feature(badge(16, self.bg1))],
                ("adv", 16): [vision._right_feature(badge(16, self.bg2, "adv"))],
                ("exh", 18): self.refs[("exh", 18)]}
        result = vision.right_measure(badge(16, self.bg2), refs, "adv", 16)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["slot_details"]["value"], "exh")
        self.assertEqual(result["level_details"]["value"], 16)
        self.assertEqual(result["level_details"]["label_count"], 2)

    def test_r10_missing_regions_are_independent(self):
        for box, detail in [
            ((15, 6, 67, 49), "level_details"),
            ((4, 50, 80, 64), "slot_details"),
        ]:
            with self.subTest(detail=detail):
                missing = badge(16, self.bg2)
                missing.paste(self.bg2, box)
                result = vision.right_measure(missing, self.refs, "exh", 16)
                self.assertEqual(result["status"], "unverified")
                self.assertIsNone(result[detail]["value"])
                self.assertEqual(result[detail]["reason"], "right_low_signal")
                # The surviving independent mismatch is still a conflict.
                if detail == "level_details":
                    expected_slot, expected_level = "adv", 16
                else:
                    expected_slot, expected_level = "exh", 18
                self.assertEqual(vision.right_measure(
                    missing, self.refs, expected_slot, expected_level)["status"], "conflict")

    def test_r10_low_contrast_unknown_and_tie(self):
        for fill in [(160, 160, 160), (255, 255, 255), (200, 80, 80)]:
            with self.subTest(fill=fill):
                missing = Image.new("RGB", (84, 72), fill)
                result = vision.right_measure(missing, self.refs, "exh", 16)
                self.assertEqual(result["status"], "unverified")
                self.assertIsNone(result["matched_slot"])
                self.assertIsNone(result["matched_level"])
        unknown = badge(16, self.bg2)
        unknown.paste("black", (15, 6, 67, 49))
        ImageDraw.Draw(unknown).rectangle((16, 7, 26, 48), fill="white")
        result = vision.right_measure(unknown, self.refs, "exh", 16)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["level_details"]["reason"], "right_uncertain")
        tied = dict(self.refs)
        tied[("adv", 16)] = self.refs[("exh", 16)]
        result = vision.right_measure(badge(16, self.bg2), tied, "exh", 16)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["slot_details"]["margin"], 0)

    def test_r10_insufficient_distinct_labels(self):
        # Two templates with different levels but the same slot do not
        # provide a runner-up slot. Conversely same level != two labels.
        for refs, detail in [
            ({k: v for k, v in self.refs.items() if k[0] == "exh"}, "slot_details"),
            ({("exh", 16): self.refs[("exh", 16)],
              ("adv", 16): [vision._right_feature(badge(16, self.bg2, "adv"))]},
             "level_details"),
        ]:
            with self.subTest(detail=detail):
                result = vision.right_measure(badge(16, self.bg2), refs, "exh", 16)
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result[detail]["label_count"], 1)
                self.assertEqual(result[detail]["reason"], "right_calibration_incomplete")

    def test_r10_append_variants_share_label_not_runner_up(self):
        refs = {
            ("APPEND", 17): [vision._right_feature(difficulty_image("APPEND", 17, variant=v))
                             for v in (0, 1)],
            ("APPEND", 18): [vision._right_feature(difficulty_image("APPEND", 18))],
            ("exh", 16): [vision._right_feature(difficulty_image("exh", 16))],
        }
        for variant in (0, 1):
            result = vision.right_measure(
                difficulty_image("APPEND", 17, (146, 87, 89), variant=variant),
                refs, "APPEND", 17)
            self.assertEqual(result["status"], "match", result)
            self.assertEqual(result["slot_details"]["label_count"], 2)
            self.assertEqual(result["slot_details"]["best_reference_count"], 3)
            self.assertEqual(result["level_details"]["best_reference_count"], 2)


class TestChartMetrics(unittest.TestCase):
    def counts(self, truth, proposed):
        key = lambda slot: sha256(("A" + slot).encode()).hexdigest()
        digest = sha256(b"synthetic").hexdigest()
        master = {"titles": {"A": ["A", "artist", 120, 6, 12, 16, 18]}}
        row = dict(source="chart_demo", digest=digest, levels=[6, 12, 16, 18],
                   status="direct", slot="APPEND", proposal_song="A",
                   proposal_key=key(proposed), candidate_tie=False, candidate_gap=12,
                   candidates=[dict(song="A", key=key(proposed), distance=2)])
        labels = {"chart_demo": dict(song="A", digest=digest, key=key(truth))}
        return stage_counts([row], master, labels)

    def test_control_same_key(self):
        self.assertEqual(self.counts("maximum", "maximum")["full_proposal"],
                         dict(correct=1, held=0, wrong=0))

    def test_r11_other_chart_same_song(self):
        counts = self.counts("exhaust", "maximum")
        self.assertEqual(counts["full_proposal"], dict(correct=0, held=0, wrong=1), counts)
        for key in ("distance_only", "with_gap", "with_levels"):
            self.assertEqual(counts[key], dict(correct=0, held=0, wrong=1), key)


if __name__ == "__main__":
    unittest.main(verbosity=2)
