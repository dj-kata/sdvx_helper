"""Synthetic recognition contracts; does not measure real-play accuracy."""

from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from PIL import Image

from misc.test_play_score_reader import _bits_tile, _glyph, synthetic_calibration, synthetic_frame
from src.play_score_reader import (
    FRAME_SIZE, HUD_ORIGIN, HUD_SIZE, PlayScoreCalibration, PlayScoreReader, digit_distances, digit_hash64,
)


def fixed_digits(field):
    return replace(field, groups=tuple(replace(
        group, dim_zero_threshold=30, dim_zero_reference=digit_hash64(_glyph(0), 30)
    ) for group in field.groups))


class FixedDigitTests(unittest.TestCase):
    def setUp(self):
        legacy = synthetic_calibration()
        self.calibration = replace(
            legacy,
            score=replace(legacy.score, marker=replace(legacy.score.marker, min_mean_luminance=100),
                          score=fixed_digits(legacy.score.score), ex_score=fixed_digits(legacy.score.ex_score)),
            ex_score=replace(legacy.ex_score, score=None, ex_score=fixed_digits(legacy.ex_score.ex_score)),
        )
        self.reader = PlayScoreReader(self.calibration)

    def frame(self, mode="score", score="00000000", ex="00000", brightness=255):
        frame = Image.new("L", FRAME_SIZE)
        layout = getattr(self.calibration, mode)
        marker = _bits_tile(layout.marker.reference).point(lambda px: min(px, brightness))
        frame.paste(marker, layout.marker.rect.box[:2])
        for field, value in ((layout.score, score), (layout.ex_score, ex)):
            if field is None:
                continue
            seen = False
            slots = [rect for group in field.groups for rect in group.rects]
            for rect, digit in zip(slots, value, strict=True):
                if digit == " ":
                    continue
                seen |= digit != "0"
                glyph = _glyph(digit)
                if not seen:
                    glyph = glyph.point(lambda px: min(px, 80))
                frame.paste(glyph, rect.box[:2])
        return frame

    def test_dim_zero_is_a_digit_but_a_missing_slot_is_not(self):
        zero = self.reader.read(self.frame())
        self.assertEqual((zero.score, zero.ex_score), (0, 0))
        missing = self.reader.read(self.frame(score=" 0000123", ex="00200"))
        self.assertEqual((missing.score, missing.ex_score), (None, 200))

    def test_missing_secondary_keeps_normal_score(self):
        result = self.reader.read(self.frame(score="01234000", ex="     "))
        self.assertEqual((result.score_display, result.score, result.ex_score), ("score", 1234000, None))

    def test_dim_zero_after_significant_digit_is_not_published(self):
        frame = self.frame(score="00103456")
        rect = self.calibration.score.score.groups[0].rects[3]
        frame.paste(_glyph(0).point(lambda px: min(px, 80)), rect.box[:2])
        reading = self.reader.read(frame)
        self.assertEqual((reading.score, reading.ex_score), (None, 0))

    def test_ex_zero_is_valid_and_normal_not_read(self):
        frame = self.frame("ex_score")
        reading = self.reader.read(frame)
        self.assertEqual((reading.score_display, reading.score, reading.ex_score), ("ex_score", None, 0))
        self.assertTrue(reading.ex_score_valid)
        self.assertFalse(reading.score_valid or reading.valid)

    def test_fade_rejects_constellation_with_equal_hash_and_valid_digits(self):
        live = self.frame(score="01234000", ex="00200")
        fade = self.frame(score="01234000", ex="00200", brightness=120)
        self.assertEqual(self.reader.read(live).score, 1234000)
        reading = self.reader.read(fade)
        self.assertEqual((reading.score_display, reading.score, reading.ex_score), (None, None, None))

    def test_normal_field_accepts_structural_maximum_and_rejects_overflow(self):
        self.assertEqual(self.reader.read(self.frame(score="10000000")).score, 10_000_000)
        self.assertIsNone(self.reader.read(self.frame(score="10000001")).score)


class TrialProfileTests(unittest.TestCase):
    def test_trial_profile_is_opt_in_and_all_slots_are_in_capture_hud(self):
        path = Path(__file__).parent / "calibration/s2b-r9.json"
        profile = PlayScoreCalibration.from_json(path)
        self.assertFalse(PlayScoreReader().calibrated)
        self.assertIsNone(profile.ex_score.score)
        for mode in (profile.score, profile.ex_score):
            boxes = [mode.marker.rect]
            for field in (mode.score, mode.ex_score):
                if field is not None:
                    boxes.extend(rect for group in field.groups for rect in group.rects)
            for left, top, right, bottom in (rect.box for rect in boxes):
                self.assertGreaterEqual(left, HUD_ORIGIN[0])
                self.assertGreaterEqual(top, HUD_ORIGIN[1])
                self.assertLessEqual(right, HUD_ORIGIN[0] + HUD_SIZE[0])
                self.assertLessEqual(bottom, HUD_ORIGIN[1] + HUD_SIZE[1])


class SlotAlternateTests(unittest.TestCase):
    root = Path(__file__).parent / "calibration"

    def test_new_profile_only_adds_the_four_small_eight_variants(self):
        old = json.loads((self.root / "s2b-r9.json").read_bytes())
        new = json.loads((self.root / "s2b-r26.json").read_bytes())
        variants = new["modes"]["score"]["score"]["groups"][1].pop("alternate_eights")
        self.assertEqual(len(variants), 4)
        self.assertEqual(new, old)
        old_profile = PlayScoreCalibration.from_json(self.root / "s2b-r9.json")
        profile = PlayScoreCalibration.from_json(self.root / "s2b-r26.json")
        before = old_profile.score.score.groups[1]
        after = profile.score.score.groups[1]
        for slot, signature in enumerate(after.alternate_eights):
            with self.subTest(slot=slot):
                self.assertGreater(digit_distances(signature, before, slot)[8], 0)
                distances = digit_distances(signature, after, slot)
                self.assertEqual(distances[8], 0)
                self.assertGreaterEqual(min(distances[:8] + distances[9:]), after.min_margin)
        # The hundreds variant is not considered for the thousands glyph,
        # and never changes any non-eight distance.
        signature = after.alternate_eights[1]
        self.assertNotEqual(digit_distances(signature, after, 0)[8], 0)
        self.assertEqual(digit_distances(signature, after, 0)[:8],
                         digit_distances(signature, before, 0)[:8])

    def test_config_rejects_invalid_or_cross_digit_alternates(self):
        for values in ([], ["bad"] * 4, ["0000000000000000"] * 4,
                       ["007c407c7e437e1c"] * 4):
            with self.subTest(values=values), TemporaryDirectory() as tmp:
                profile = json.loads((self.root / "s2b-r26.json").read_bytes())
                group = profile["modes"]["score"]["score"]["groups"][1]
                group["alternate_eights"] = values
                path = Path(tmp) / "profile.json"
                path.write_text(json.dumps(profile), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "alternate_eights"):
                    PlayScoreCalibration.from_json(path)

    def test_nearest_template_is_per_distinct_digit_and_a_real_tie_stays_ambiguous(self):
        cal = synthetic_calibration()
        field = cal.score.score
        large, small = field.groups
        target = small.references[8]
        # Basic glyph is exactly 8; a nearby alternate of the same digit
        # must not compete against 8 when determining the runner-up.
        alternate = target ^ 1
        small = replace(small, min_margin=2, alternate_eights=(alternate, None, None, None))
        new = replace(cal, score=replace(cal.score, score=replace(field, groups=(large, small))))
        frame = synthetic_frame(new, "score", "01238401", "12345")
        self.assertEqual(PlayScoreReader(new).read(frame).score, 1_238_401)
        # Equal distances to distinct digits must still be rejected.
        ambiguous = replace(small, alternate_eights=(small.references[6] ^ 3, None, None, None))
        strict = replace(cal, score=replace(cal.score, score=replace(field, groups=(large, ambiguous))))
        frame.paste(_bits_tile(small.references[6] ^ 1), ambiguous.rects[0].box[:2])
        reading = PlayScoreReader(strict).read(frame)
        self.assertIsNone(reading.score)
        self.assertEqual((reading.digit_issues[0].index, reading.digit_issues[0].reason),
                         (4, "ambiguous-digit"))


if __name__ == "__main__":
    unittest.main()
