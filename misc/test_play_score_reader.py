"""Synthetic tests only; no fixtures here calibrate SDVX's actual screen."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from misc.verify_play_scores import ExpectedFrame, evaluate, read_expected
from src.play_score_reader import (
    FRAME_SIZE,
    NORMAL_MAX,
    DigitGroup,
    Marker,
    ModeLayout,
    PlayScoreCalibration,
    PlayScoreReader,
    ScoreField,
    average_hash64,
    digit_hash64,
)
from src.screen_layout import Rect


_MARKER = Rect(0, 0, 8, 8)
_NORMAL_BITS = 0xFFFFFFFF00000000
_EX_BITS = 0x00000000FFFFFFFF
_SEGMENTS = {
    "a": [(x, 0) for x in range(2, 6)],
    "b": [(6, y) for y in range(1, 4)],
    "c": [(6, y) for y in range(4, 7)],
    "d": [(x, 7) for x in range(2, 6)],
    "e": [(1, y) for y in range(4, 7)],
    "f": [(1, y) for y in range(1, 4)],
    "g": [(x, 4) for x in range(2, 6)],
}
_PATTERNS = ("abcdef", "bc", "abged", "abgcd", "fgbc", "afgcd", "afgecd", "abc", "abcdefg", "abfgcd")


def _glyph(digit):
    tile = Image.new("L", (8, 8))
    for segment in _PATTERNS[int(digit)]:
        for pixel in _SEGMENTS[segment]:
            tile.putpixel(pixel, 255)
    return tile


def _bits_tile(bits):
    return Image.frombytes("L", (8, 8), bytes(
        255 if bits & (1 << (63 - index)) else 0 for index in range(64)
    ))


def synthetic_calibration():
    def layout(bits, score_y, ex_y):
        references = tuple(digit_hash64(_glyph(digit), 100) for digit in range(10))

        def field(y, count, maximum):
            boxes = tuple(Rect(20 + index * 9, y, 8, 8) for index in range(count))
            # The normal field uses two groups, mimicking a per-font boundary.
            groups = (boxes[:4], boxes[4:]) if count == 8 else (boxes,)
            return ScoreField(tuple(
                DigitGroup(group, references, 100, 15, 2, 1) for group in groups
            ), maximum)

        return ModeLayout(
            Marker(_MARKER, bits, 4, 40),
            field(score_y, 8, NORMAL_MAX),
            field(ex_y, 5, 8_500),
        )

    return PlayScoreCalibration(
        layout(_NORMAL_BITS, 16, 26),
        layout(_EX_BITS, 52, 42),
        4,
    )


def synthetic_frame(calibration, mode, score, ex_score):
    frame = Image.new("L", FRAME_SIZE)
    layout = getattr(calibration, mode)
    frame.paste(_bits_tile(layout.marker.reference), (_MARKER.x, _MARKER.y))
    for field, value in ((layout.score, score), (layout.ex_score, ex_score)):
        rects = _field_rects(field)
        value = value.rjust(len(rects))
        for rect, digit in zip(rects, value):
            if digit != " ":
                frame.paste(_glyph(digit), (rect.x, rect.y))
    return frame


def _field_rects(field):
    return tuple(rect for group in field.groups for rect in group.rects)


def synthetic_json(calibration):
    def rect_value(rect):
        return [rect.x, rect.y, rect.w, rect.h]

    def data(layout):
        def field(field):
            return {
                "groups": [{
                    "rects": [rect_value(rect) for rect in group.rects],
                    "references": [f"{ref:016x}" for ref in group.references],
                    "luminance_threshold": group.luminance_threshold,
                    "blank_max_luminance": group.blank_max_luminance,
                    "max_distance": group.max_distance,
                    "min_margin": group.min_margin,
                } for group in field.groups],
                "max_value": field.max_value,
            }

        return {
            "marker": {
                "rect": rect_value(layout.marker.rect),
                "reference": f"{layout.marker.reference:016x}",
                "max_distance": layout.marker.max_distance,
                "min_contrast": layout.marker.min_contrast,
            },
            "score": field(layout.score),
            "ex_score": field(layout.ex_score),
        }

    return {
        "version": 1,
        "modes": {"score": data(calibration.score), "ex_score": data(calibration.ex_score)},
        "min_mode_margin": calibration.min_mode_margin,
    }


class PlayScoreReaderTests(unittest.TestCase):
    def setUp(self):
        self.calibration = synthetic_calibration()
        self.reader = PlayScoreReader(self.calibration)

    def frame(self, mode="score", score="6123456", ex_score="3456"):
        return synthetic_frame(self.calibration, mode, score, ex_score)

    def test_both_modes_report_the_same_metrics_with_distinct_layouts(self):
        for mode in ("score", "ex_score"):
            with self.subTest(mode=mode):
                frame = self.frame(mode)
                with patch.object(frame, "copy", side_effect=AssertionError("full-frame copy")), patch.object(
                    frame, "convert", side_effect=AssertionError("full-frame conversion")
                ):
                    result = self.reader.read(frame)
                self.assertEqual((result.score_display, result.score, result.ex_score), (mode, 6_123_456, 3456))
                self.assertTrue(result.valid)

    def test_default_and_invalid_size_never_crop_or_publish(self):
        frame = self.frame()
        reader = PlayScoreReader()
        self.assertFalse(reader.calibrated)
        with patch.object(frame, "crop", side_effect=AssertionError("uncalibrated crop")):
            self.assertEqual(reader.read(frame).mode_reason, "uncalibrated")
            self.assertFalse(reader.read(frame).valid)
        landscaped = Image.new("RGB", FRAME_SIZE[::-1])
        self.assertEqual(self.reader.read(landscaped).mode_reason, "invalid-frame")
        self.assertEqual(self.reader.read(None).mode_reason, "invalid-frame")

    def test_absent_and_unrelated_markers_do_not_infer_mode_from_digits(self):
        self.assertTrue(self.reader.calibrated)
        frame = self.frame()
        frame.paste(0, _MARKER.box)
        unknown = self.reader.read(frame)
        self.assertIsNone(unknown.score_display)
        self.assertIsNone(unknown.score)
        self.assertIsNone(unknown.ex_score)
        self.assertEqual(unknown.mode_reason, "markers-unreadable")

        frame.paste(_bits_tile(0xAA55AA55AA55AA55), (_MARKER.x, _MARKER.y))
        unknown = self.reader.read(frame)
        self.assertEqual(unknown.mode_reason, "markers-no-match")
        self.assertIsNone(unknown.score_display)
        self.assertFalse(unknown.valid)

    def test_competing_markers_reject_then_same_score_recovers(self):
        frame = self.frame()
        calibration = replace(
            self.calibration,
            score=replace(self.calibration.score, marker=replace(self.calibration.score.marker, max_distance=40)),
            ex_score=replace(self.calibration.ex_score, marker=replace(self.calibration.ex_score.marker, max_distance=40)),
        )
        reader = PlayScoreReader(calibration)
        initial = reader.read(frame)
        frame.paste(_bits_tile(0xAA55AA55AA55AA55), (_MARKER.x, _MARKER.y))
        missed = reader.read(frame)
        self.assertEqual(dict(missed.marker_distances), {"score": 32, "ex_score": 32})
        self.assertEqual(missed.mode_reason, "markers-ambiguous")
        self.assertIsNone(missed.score_display)
        self.assertFalse(missed.score_valid or missed.ex_score_valid)
        self.assertEqual(initial, reader.read(self.frame()))

    def test_leading_blanks_do_not_turn_zero_or_two_missing_fields_into_zero(self):
        result = self.reader.read(self.frame(score="0", ex_score=""))
        self.assertEqual((result.score, result.ex_score), (0, None))
        self.assertTrue(result.score_valid)
        self.assertFalse(result.ex_score_valid or result.valid)
        self.assertEqual(result.digit_issues[0].reason, "all-blank")

        result = self.reader.read(self.frame("ex_score", score="", ex_score="0"))
        self.assertEqual((result.score, result.ex_score), (None, 0))
        self.assertFalse(result.score_valid or result.valid)
        self.assertTrue(result.ex_score_valid)

        result = self.reader.read(self.frame(score="", ex_score=""))
        self.assertIsNone(result.score)
        self.assertIsNone(result.ex_score)
        self.assertEqual(len(result.digit_issues), 2)

    def test_blank_after_digit_and_weak_drawn_digit_fail_only_affected_field(self):
        result = self.reader.read(self.frame(score="12 4"))
        self.assertEqual((result.score, result.ex_score), (None, 3456))
        self.assertEqual(result.digit_issues[0].reason, "blank-after-digit")

        frame = self.frame(score="123")
        first_visible = _field_rects(self.calibration.score.score)[-3]
        frame.paste(_glyph("1").point(lambda value: value // 4), (first_visible.x, first_visible.y))
        result = self.reader.read(frame)
        self.assertEqual((result.score, result.ex_score), (None, 3456))
        self.assertEqual(result.digit_issues[0].reason, "no-glyph-contrast")

    def test_recognizes_5_and_8_and_rejects_low_confidence(self):
        frame = self.frame(score="5858", ex_score="5058")
        result = self.reader.read(frame)
        self.assertEqual((result.score, result.ex_score), (5858, 5058))
        area = _field_rects(self.calibration.score.ex_score)[-1]
        frame.paste(_bits_tile(0xAA55AA55AA55AA55), (area.x, area.y))
        result = self.reader.read(frame)
        self.assertEqual((result.score, result.ex_score), (5858, None))
        self.assertEqual(result.digit_issues[0].reason, "low-match")

    def test_best_distance_needs_a_margin_from_runner_up(self):
        base = self.calibration.score.score
        group = base.groups[-1]
        original = group.references[5]
        one_pixel = original ^ (1 << 60)
        another_pixel = original ^ (1 << 59)
        references = list(group.references)
        references[5] = one_pixel
        references[8] = another_pixel
        layout = replace(self.calibration.score, score=replace(
            base, groups=(*base.groups[:-1], replace(group, references=tuple(references))),
        ))
        reader = PlayScoreReader(replace(self.calibration, score=layout))
        result = reader.read(self.frame(score="5"))
        self.assertEqual((result.score, result.ex_score), (None, 3456))
        issue = result.digit_issues[0]
        self.assertEqual((issue.reason, issue.best_distance, issue.next_distance), ("ambiguous-digit", 1, 1))

    def test_caps_normal_and_ex_independently(self):
        result = self.reader.read(self.frame(score="10000000", ex_score="8501"))
        self.assertEqual((result.score, result.ex_score), (NORMAL_MAX, None))
        self.assertEqual(result.digit_issues[0].field, "ex_score")
        result = self.reader.read(self.frame(score="10000001", ex_score="8500"))
        self.assertEqual((result.score, result.ex_score), (None, 8500))
        self.assertEqual(result.digit_issues[0].field, "score")

    def test_loads_two_validated_modes_and_rejects_bad_json(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "calibration.json"
            value = synthetic_json(self.calibration)
            path.write_text(json.dumps(value), encoding="utf-8")
            parsed = PlayScoreCalibration.from_json(path)
            self.assertEqual(parsed, self.calibration)
            self.assertTrue(PlayScoreReader(parsed).read(self.frame()).valid)

            saved_mode = value["modes"].pop("ex_score")
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "modes.*keys"):
                PlayScoreCalibration.from_json(path)

            value["modes"]["ex_score"] = saved_mode
            saved_mode["marker"]["rect"] = [1079, 0, 4, 8]
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "width"):
                PlayScoreCalibration.from_json(path)

            path.write_text('{"version":1,"version":1}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                PlayScoreCalibration.from_json(path)
            path.write_bytes(b" " * 65_537)
            with self.assertRaisesRegex(ValueError, "exceeds"):
                PlayScoreCalibration.from_json(path)

    def test_marker_reference_bit_order_matches_crop(self):
        self.assertEqual(average_hash64(_bits_tile(_NORMAL_BITS)), _NORMAL_BITS)
        self.assertEqual(average_hash64(_bits_tile(_EX_BITS)), _EX_BITS)


class PlayScoreVerifierTests(unittest.TestCase):
    def test_verifier_uses_the_same_canonical_root_as_the_image(self):
        with TemporaryDirectory() as temporary:
            images = Path(temporary)
            (images / "nested").mkdir()
            # A lexical alias reproduces the discrepancy seen when Windows
            # resolves a temp folder to its long or canonical directory name.
            root_alias = images / "nested" / ".."
            calibration = synthetic_calibration()
            expected = [
                ExpectedFrame("normal.png", "n", 0, "score", 0, 0),
                ExpectedFrame("ex.png", "e", 0, "ex_score", 5, 8),
            ]
            synthetic_frame(calibration, "score", "0", "0").save(images / "normal.png")
            synthetic_frame(calibration, "ex_score", "5", "8").save(images / "ex.png")
            outputs = []
            self.assertTrue(evaluate(root_alias, expected, PlayScoreReader(calibration),
                                     lambda frame, _: (frame, "play"), outputs.append))
            reports = list(map(json.loads, outputs))
            self.assertEqual([r["status"] for r in reports[:-1]], ["correct", "correct"])
            self.assertEqual([r["published_status"] for r in reports[:-1]], ["correct", "correct"])
            self.assertTrue(reports[-1]["accepted"])

    def test_keeps_missing_in_denominator_and_does_not_pass_all_missing(self):
        with TemporaryDirectory() as temporary:
            images = Path(temporary)
            calibration = synthetic_calibration()
            frames = [
                ExpectedFrame("normal.png", "n", 0, "score", 0, 0),
                ExpectedFrame("missed.png", "n", 1, "score", 10, 3),
                ExpectedFrame("ex.png", "e", 0, "ex_score", 5, 8),
            ]
            synthetic_frame(calibration, "score", "0", "0").save(images / "normal.png")
            Image.new("L", FRAME_SIZE).save(images / "missed.png")
            synthetic_frame(calibration, "ex_score", "5", "8").save(images / "ex.png")

            def normalize(frame, _):
                return frame, "play"

            outputs = []
            self.assertTrue(evaluate(images, frames, PlayScoreReader(calibration), normalize, outputs.append))
            summary = json.loads(outputs[-1])
            self.assertEqual(summary["by_expected_mode"]["score"]["accuracy"], 0.5)
            self.assertEqual(summary["by_expected_mode"]["score"]["missing"], 1)
            self.assertFalse(evaluate(images, frames, PlayScoreReader(), normalize, lambda _: None))

    def test_recognizes_mode_and_value_swaps_as_incorrect(self):
        with TemporaryDirectory() as temporary:
            images = Path(temporary)
            calibration = synthetic_calibration()
            frames = [
                ExpectedFrame("mode.png", "a", 0, "score", 5, 8),
                ExpectedFrame("fields.png", "b", 0, "ex_score", 5, 8),
            ]
            synthetic_frame(calibration, "ex_score", "5", "8").save(images / "mode.png")
            synthetic_frame(calibration, "ex_score", "8", "5").save(images / "fields.png")
            outputs = []
            self.assertFalse(evaluate(
                images, frames, PlayScoreReader(calibration), lambda frame, _: (frame, "play"),
                outputs.append,
            ))
            self.assertEqual([json.loads(line)["swapped"] for line in outputs[:-1]], [True, True])

    def test_reports_raw_and_published_values_separately(self):
        with TemporaryDirectory() as temporary:
            images = Path(temporary)
            calibration = synthetic_calibration()
            frames = [
                ExpectedFrame("first.png", "n", 0, "score", 5000000, 2000),
                ExpectedFrame("wrong.png", "n", 100, "ex_score", 5001000, 2001),
                ExpectedFrame("resumed.png", "n", 200, "ex_score", 5002000, 2002),
            ]
            synthetic_frame(calibration, "score", "5000000", "2000").save(images / "first.png")
            synthetic_frame(calibration, "ex_score", "1", "1").save(images / "wrong.png")
            synthetic_frame(calibration, "ex_score", "5002000", "2002").save(images / "resumed.png")
            output = []
            self.assertFalse(evaluate(images, frames, PlayScoreReader(calibration),
                                      lambda frame, _: (frame, "play"), output.append))
            report = [json.loads(line) for line in output]
            self.assertEqual((report[1]["status"], report[1]["published_status"]),
                             ("incorrect", "missing"))
            self.assertEqual(report[2]["published_status"], "correct")
            self.assertEqual(report[-1]["published_by_expected_mode"]["ex_score"]["missing"], 1)

    def test_expected_csv_keeps_zero_and_blank_distinct(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "expected.csv"
            path.write_text(
                "file,play_id,elapsed_ms,score_display,score,ex_score\n"
                "a.png,one,0,score,0,\n"
                "b.png,one,5,score,,0\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(row.score, row.ex_score) for row in read_expected(path)],
                [(0, None), (None, 0)],
            )


if __name__ == "__main__":
    unittest.main()
