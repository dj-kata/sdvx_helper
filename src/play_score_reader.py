"""Recognition of live SDVX scores from one corrected capture, without temporal state.

The legacy arena reader (dj-kata/sdvx_arena@0ca96597b79bb940a298ace8ee4efad73b45583e,
detect_core.py) supplies candidate geometry for normal-main only. It does not
calibrate either mode's independent marker or provide EX-main geometry. No
unverified coordinates, references, or thresholds are enabled by default.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Literal

from PIL import Image

from src.screen_layout import Rect


ScoreDisplay = Literal["score", "ex_score"]
FRAME_SIZE = (1080, 1920)
NORMAL_MAX = 10_000_000
MODES: tuple[ScoreDisplay, ScoreDisplay] = ("score", "ex_score")
_MAX_CALIBRATION_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class DigitIssue:
    field: ScoreDisplay
    index: int | None
    reason: str
    best_distance: int | None = None
    next_distance: int | None = None


@dataclass(frozen=True, slots=True)
class PlayScoreReading:
    score_display: ScoreDisplay | None = None
    score: int | None = None
    ex_score: int | None = None
    mode_reason: str = "uncalibrated"
    marker_distances: tuple[tuple[ScoreDisplay, int | None], ...] = ()
    digit_issues: tuple[DigitIssue, ...] = ()

    @property
    def score_valid(self) -> bool:
        return self.score is not None

    @property
    def ex_score_valid(self) -> bool:
        return self.ex_score is not None

    @property
    def valid(self) -> bool:
        return self.score_valid and self.ex_score_valid


@dataclass(frozen=True, slots=True)
class Marker:
    rect: Rect
    reference: int
    max_distance: int
    min_contrast: int


@dataclass(frozen=True, slots=True)
class DigitGroup:
    rects: tuple[Rect, ...]
    references: tuple[int, ...]  # 0 through 9 in order, for this font and size
    luminance_threshold: int
    blank_max_luminance: int
    max_distance: int
    min_margin: int


@dataclass(frozen=True, slots=True)
class ScoreField:
    groups: tuple[DigitGroup, ...]  # left-to-right, including font changes
    max_value: int


@dataclass(frozen=True, slots=True)
class ModeLayout:
    marker: Marker
    score: ScoreField | None  # None when the EX display omits the normal score
    ex_score: ScoreField


@dataclass(frozen=True, slots=True)
class PlayScoreCalibration:
    score: ModeLayout
    ex_score: ModeLayout
    min_mode_margin: int

    @classmethod
    def from_json(cls, path: str | Path) -> PlayScoreCalibration:
        """Load both positively identified modes from a local calibration JSON."""
        with Path(path).open("rb") as source:
            text = source.read(_MAX_CALIBRATION_BYTES + 1)
        if len(text) > _MAX_CALIBRATION_BYTES:
            raise ValueError("play-score calibration exceeds 64 KiB")
        cfg = json.loads(text.decode("utf-8-sig"), object_pairs_hook=_unique_members)
        root = _object(cfg, ("version", "min_mode_margin", "modes"), "calibration")
        if type(root["version"]) is not int or root["version"] != 1:
            raise ValueError("calibration.version must be 1")
        modes = _object(root["modes"], MODES, "calibration.modes")
        layouts = {}
        for mode in MODES:
            context = f"modes.{mode}"
            fields = _object(modes[mode], ("marker", "score", "ex_score"), context)
            layout = ModeLayout(
                _marker(fields["marker"], f"{context}.marker"),
                None if mode == "ex_score" and fields["score"] is None
                else _field(fields["score"], f"{context}.score", normal=True),
                _field(fields["ex_score"], f"{context}.ex_score", normal=False),
            )
            slots = [layout.marker.rect]
            for field in (layout.score, layout.ex_score):
                if field is None:
                    continue
                for group in field.groups:
                    for slot in group.rects:
                        if any(_overlaps(slot, earlier) for earlier in slots):
                            raise ValueError(f"{context}: marker and digit slots must not overlap")
                        slots.append(slot)
            layouts[mode] = layout
        return cls(
            layouts["score"],
            layouts["ex_score"],
            _integer(root["min_mode_margin"], 1, 64, "min_mode_margin"),
        )


def _object(value, fields, context):
    if not isinstance(value, dict) or value.keys() != set(fields):
        raise ValueError(f"{context} must have exactly these keys: {', '.join(fields)}")
    return value


def _unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate calibration key: {key}")
        result[key] = value
    return result


def _integer(value, low, high, context):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{context} must be an integer from {low} to {high}")
    return value


def _rect(value, context):
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError(f"{context} must be [x, y, width, height]")
    width, height = FRAME_SIZE
    x = _integer(value[0], 0, width - 1, f"{context}.x")
    y = _integer(value[1], 0, height - 1, f"{context}.y")
    w = _integer(value[2], 1, width - x, f"{context}.width")
    h = _integer(value[3], 1, height - y, f"{context}.height")
    if w * h > 100_000:
        raise ValueError(f"{context} must be a small capture region")
    return Rect(x, y, w, h)


def _overlaps(a: Rect, b: Rect) -> bool:
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


def _hash_value(value, context):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-fA-F]{16}", value) is None:
        raise ValueError(f"{context} must be a 16-digit hexadecimal average hash")
    return int(value, 16)


def _marker(value, context):
    raw = _object(value, ("rect", "reference", "max_distance", "min_contrast"), context)
    return Marker(
        _rect(raw["rect"], f"{context}.rect"),
        _hash_value(raw["reference"], f"{context}.reference"),
        _integer(raw["max_distance"], 0, 63, f"{context}.max_distance"),
        _integer(raw["min_contrast"], 1, 255, f"{context}.min_contrast"),
    )


def _field(value, context, *, normal):
    raw = _object(value, ("groups", "max_value"), context)
    if not isinstance(raw["groups"], list) or not raw["groups"]:
        raise ValueError(f"{context}.groups must be non-empty")
    groups = tuple(
        _group(row, f"{context}.groups[{index}]")
        for index, row in enumerate(raw["groups"])
    )
    digits = sum(len(group.rects) for group in groups)
    if digits > 12:
        raise ValueError(f"{context} has too many digit slots")
    maximum = _integer(raw["max_value"], 0, 10**digits - 1, f"{context}.max_value")
    if normal and maximum != NORMAL_MAX:
        raise ValueError(f"{context}.max_value must be {NORMAL_MAX}")
    return ScoreField(groups, maximum)


def _group(value, context):
    keys = (
        "rects", "references", "luminance_threshold", "blank_max_luminance",
        "max_distance", "min_margin",
    )
    raw = _object(value, keys, context)
    if not isinstance(raw["rects"], list) or not raw["rects"]:
        raise ValueError(f"{context}.rects must be non-empty")
    if not isinstance(raw["references"], list) or len(raw["references"]) != 10:
        raise ValueError(f"{context}.references must contain 10 digit hashes")
    references = tuple(
        _hash_value(ref, f"{context}.references[{digit}]")
        for digit, ref in enumerate(raw["references"])
    )
    if len(set(references)) != 10 or 0 in references or (1 << 64) - 1 in references:
        raise ValueError(f"{context}.references must distinguish all ten digits")
    threshold = _integer(raw["luminance_threshold"], 1, 254, f"{context}.luminance_threshold")
    return DigitGroup(
        tuple(_rect(rect, f"{context}.rects[{index}]") for index, rect in enumerate(raw["rects"])),
        references,
        threshold,
        _integer(raw["blank_max_luminance"], 0, threshold, f"{context}.blank_max_luminance"),
        _integer(raw["max_distance"], 0, 63, f"{context}.max_distance"),
        _integer(raw["min_margin"], 1, 64, f"{context}.min_margin"),
    )


def average_hash64(image: Image.Image) -> int:
    """Produce ImageHash-compatible 8×8 aHash bits from a grayscale crop."""
    values = image.convert("L").resize((8, 8), Image.Resampling.LANCZOS).tobytes()
    total = sum(values)
    result = 0
    for pixel in values:
        result = (result << 1) | (pixel * 64 > total)
    return result


@lru_cache(maxsize=16)
def _threshold_table(threshold: int) -> tuple[int, ...]:
    return tuple(255 if n > threshold else 0 for n in range(256))


def digit_hash64(image: Image.Image, luminance_threshold: int) -> int:
    """Hash one small slot after the same binary threshold used at runtime."""
    return average_hash64(image.convert("L").point(_threshold_table(luminance_threshold)))


class PlayScoreReader:
    """Read already-upright 1080×1920 play captures without copying a full frame.

    Call only after the application's existing play-screen/orientation checks.
    Pass an independently calibrated layout for each display mode to opt in.
    """

    def __init__(self, calibration: PlayScoreCalibration | None = None):
        self.calibration = calibration

    @property
    def calibrated(self) -> bool:
        return self.calibration is not None

    def read(self, frame: Image.Image | None) -> PlayScoreReading:
        if frame is None or frame.size != FRAME_SIZE:
            return PlayScoreReading(mode_reason="invalid-frame")
        if self.calibration is None:
            return PlayScoreReading()
        calibration = self.calibration
        modes = (("score", calibration.score), ("ex_score", calibration.ex_score))
        distances = tuple(
            (mode, _marker_distance(frame, layout.marker)) for mode, layout in modes
        )
        ranked = sorted(
            (distance, i)
            for i, (_, distance) in enumerate(distances)
            if distance is not None
        )
        if not ranked:
            return PlayScoreReading(mode_reason="markers-unreadable", marker_distances=distances)
        distance, index = ranked[0]
        mode, layout = modes[index]
        if distance > layout.marker.max_distance:
            return PlayScoreReading(mode_reason="markers-no-match", marker_distances=distances)
        if len(ranked) > 1 and ranked[1][0] - distance < calibration.min_mode_margin:
            return PlayScoreReading(mode_reason="markers-ambiguous", marker_distances=distances)
        if layout.score is None:
            score, score_issues = None, []
        else:
            score, score_issues = _read_field(frame, "score", layout.score, NORMAL_MAX)
        ex_score, ex_issues = _read_field(frame, "ex_score", layout.ex_score)
        return PlayScoreReading(
            score_display=mode,
            score=score,
            ex_score=ex_score,
            mode_reason="matched-marker",
            marker_distances=distances,
            digit_issues=(*score_issues, *ex_issues),
        )


def _marker_distance(frame: Image.Image, marker: Marker) -> int | None:
    crop = frame.crop(marker.rect.box).convert("L")
    dark, light = crop.getextrema()
    if light - dark < marker.min_contrast:
        return None
    return (average_hash64(crop) ^ marker.reference).bit_count()


def _read_field(frame, name: ScoreDisplay, field: ScoreField, upper_limit=None):
    digits = []
    issues = []
    index = 0
    for group in field.groups:
        for rect in group.rects:
            crop = frame.crop(rect.box).convert("L")
            darkest, brightest = crop.getextrema()
            if brightest <= group.blank_max_luminance:
                if digits:
                    issues.append(DigitIssue(name, index, "blank-after-digit"))
            elif brightest <= group.luminance_threshold or darkest > group.luminance_threshold:
                issues.append(DigitIssue(name, index, "no-glyph-contrast"))
            else:
                signature = digit_hash64(crop, group.luminance_threshold)
                (distance, digit), (next_distance, _) = sorted(
                    ((signature ^ ref).bit_count(), value)
                    for value, ref in enumerate(group.references)
                )[:2]
                if distance > group.max_distance:
                    issues.append(DigitIssue(name, index, "low-match", distance, next_distance))
                elif next_distance - distance < group.min_margin:
                    issues.append(DigitIssue(name, index, "ambiguous-digit", distance, next_distance))
                else:
                    digits.append(str(digit))
            index += 1

    if issues:
        return None, issues
    if not digits:
        return None, [DigitIssue(name, None, "all-blank")]
    number = int("".join(digits))
    maximum = field.max_value if upper_limit is None else min(field.max_value, upper_limit)
    if number > maximum:
        return None, [DigitIssue(name, None, "out-of-range")]
    return number, []
