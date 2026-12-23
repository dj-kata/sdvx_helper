"""Offline comparison for local SDVX play captures; never launches the app.

Example:
    python misc/verify_play_scores.py --images samples --expected samples/expected.csv

An optional --calibration JSON contains version=1, min_mode_margin, and modes
with both "score" and "ex_score". Each mode has:
  marker: rect [x,y,width,height], reference (16 hex digits from average_hash64),
          max_distance, min_contrast and optional min_mean_luminance
  score and ex_score: max_value, groups (left-to-right list of font groups)
  modes.ex_score.score: set to null when normal score is absent from the HUD
  each group: rects (left-to-right [x,y,width,height] slots), references (ten
              16-digit hex hashes from digit_hash64, indexed 0–9),
              luminance_threshold, blank_max_luminance, max_distance, min_margin
              and optional dim_zero {threshold, reference} for fixed-width gray
              leading zero glyphs (blank slots are not zeroes)
Coordinates are on already corrected 1080×1920 play frames. Calibrate on plays
different from those used for evaluation; this tool doesn't train on the CSV.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from dataclasses import asdict, dataclass
import json
import logging
import math
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from PIL import Image


_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.developer_api_state import DeveloperApiState  # noqa: E402
from src.play_score_reader import (  # noqa: E402
    MODES,
    NORMAL_MAX,
    PlayScoreCalibration,
    PlayScoreReader,
    PlayScoreReading,
)


_COLUMNS = ("file", "play_id", "elapsed_ms", "score_display", "score", "ex_score")


@dataclass(frozen=True)
class ExpectedFrame:
    file: str
    play_id: str
    elapsed_ms: int
    score_display: str | None
    score: int | None
    ex_score: int | None


def _numeric(cell, name, line):
    if cell == "" and name != "elapsed_ms":
        return None
    if not cell or not cell.isascii() or not cell.isdecimal() or len(cell) > 16:
        raise ValueError(f"CSV line {line}: {name} must be a nonnegative integer")
    value = int(cell)
    if name == "score" and value > NORMAL_MAX:
        raise ValueError(f"CSV line {line}: score exceeds {NORMAL_MAX}")
    return value


def read_expected(path: Path) -> list[ExpectedFrame]:
    records = []
    previous = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if (
            reader.fieldnames is None
            or len(reader.fieldnames) != len(_COLUMNS)
            or set(reader.fieldnames) != set(_COLUMNS)
        ):
            raise ValueError(f"CSV columns must be: {','.join(_COLUMNS)}")
        for row in reader:
            line = reader.line_num
            if None in row or None in row.values():
                raise ValueError(f"CSV line {line}: wrong number of columns")
            file = row["file"].strip()
            play_id = row["play_id"].strip()
            if not file or not play_id:
                raise ValueError(f"CSV line {line}: file and play_id are required")
            display = row["score_display"].strip() or None
            if display is not None and display not in MODES:
                raise ValueError(f"CSV line {line}: unsupported score_display")
            elapsed = _numeric(row["elapsed_ms"].strip(), "elapsed_ms", line)
            score = _numeric(row["score"].strip(), "score", line)
            ex_score = _numeric(row["ex_score"].strip(), "ex_score", line)
            if display is None and (score is not None or ex_score is not None):
                raise ValueError(f"CSV line {line}: a score requires score_display")
            if elapsed < previous.get(play_id, 0):
                raise ValueError(f"CSV line {line}: elapsed_ms regressed for {play_id}")
            previous[play_id] = elapsed
            records.append(ExpectedFrame(file, play_id, elapsed, display, score, ex_score))
    if not records:
        raise ValueError("CSV has no evaluation frames")
    return records


@contextmanager
def production_normalizer():
    """Reuse ScreenReader orientation, black-bar correction and screen detection.

    ScreenReader loads relative resources and creates loggers on import; put
    both in an isolated directory before importing it. No SongDatabase is made.
    """
    previous_directory = Path.cwd()
    with TemporaryDirectory(prefix="sdvx-verify-play-") as tmp:
        workspace = Path(tmp).resolve()
        shutil.copytree(_ROOT / "resources", workspace / "resources")
        try:
            os.chdir(workspace)
            from src.classes import detect_mode
            from src.screen_reader import ScreenReader

            current_play = None
            screen = None

            def normalize(image, play_id):
                nonlocal current_play, screen
                if screen is None or current_play != play_id:
                    screen = ScreenReader(None)
                    current_play = play_id
                screen.update_screen(image)
                mode = screen.detect_screen()
                if screen.get_orientation() is None:
                    return None, "orientation-unknown"
                if mode != detect_mode.play:
                    return None, f"not-play:{mode.name}"
                return screen.corrected_screen, "play"

            yield normalize
        finally:
            # Windows cannot remove temporary logs while handlers hold them open.
            log_path = workspace / "log"
            for logger in list(logging.Logger.manager.loggerDict.values()):
                if not isinstance(logger, logging.Logger):
                    continue
                for handler in tuple(logger.handlers):
                    if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename).is_relative_to(log_path):
                        logger.removeHandler(handler)
                        handler.close()
            os.chdir(previous_directory)


def compare(expected: ExpectedFrame, reading: PlayScoreReading) -> tuple[str, bool]:
    wanted = (expected.score_display, expected.score, expected.ex_score)
    actual = (reading.score_display, reading.score, reading.ex_score)
    mode_swap = expected.score_display in MODES and reading.score_display in MODES and wanted[0] != actual[0]
    # A single visible value delivered in the hidden field is also a swap.
    value_swap = expected.score != expected.ex_score and actual[1:] == (expected.ex_score, expected.score)
    if any(got is not None and got != want for want, got in zip(wanted, actual)):
        return "incorrect", mode_swap or value_swap
    if wanted != actual:
        return "missing", False
    return "correct", False


def timing_summary(timings):
    if not timings:
        return None
    values = sorted(timings)

    def percentile(fraction):
        return round(values[max(0, math.ceil(len(values) * fraction) - 1)], 3)

    return {
        "p50_ms": percentile(0.5),
        "p95_ms": percentile(0.95),
        "p99_ms": percentile(0.99),
        "max_ms": round(values[-1], 3),
    }


class ReplaySink:
    """Capture only the latest play event from the production state machine."""

    def __init__(self):
        self.latest = None

    def play_generation(self):
        return 1

    def submit(self, topic, event, **options):
        if topic == "play":
            self.latest = event["data"]
        return True


def _empty_counts():
    return {"tested": 0, "correct": 0, "incorrect": 0, "missing": 0, "swapped": 0,
            "input_errors": 0, "correct_pairs": 0, "correct_with_primary": 0}


def _count_result(counts, expected, reading):
    status, swapped = compare(expected, reading)
    counts[status] += 1
    counts["swapped"] += int(swapped)
    if status == "correct":
        counts["correct_pairs"] += int(reading.valid)
        mode = expected.score_display
        # Require a real primary value (including 0) and an exact match of
        # all expected fields. A mode label alone is insufficient.
        if mode in MODES and getattr(expected, mode) is not None:
            counts["correct_with_primary"] += 1
    return status, swapped


def evaluate(images: Path, expected_frames, reader: PlayScoreReader, normalize, emit=print) -> bool:
    # Resolve both sides of the containment check (e.g. Windows temp paths
    # may use short names, and library callers can supply a relative root).
    images = images.resolve()
    by_mode = {mode: _empty_counts() for mode in (*MODES, "unknown")}
    published_by_mode = {mode: _empty_counts() for mode in by_mode}
    plays = {}
    normalization_ms = []
    ocr_ms = []

    for expected in expected_frames:
        context = by_mode[expected.score_display or "unknown"]
        published = published_by_mode[expected.score_display or "unknown"]
        context["tested"] += 1
        published["tested"] += 1
        report = {"kind": "frame", "expected": asdict(expected)}
        try:
            path = (images / expected.file).resolve()
            if not path.is_relative_to(images):
                raise ValueError("image path must be inside --images")
            with Image.open(path) as source:
                started = perf_counter_ns()
                image = source if source.mode == "RGB" else source.convert("RGB")
                corrected, normalization_reason = normalize(image, expected.play_id)
                normalization_elapsed = (perf_counter_ns() - started) / 1_000_000
                normalization_ms.append(normalization_elapsed)
                report["normalization_ms"] = round(normalization_elapsed, 3)
                if corrected is None:
                    reading = PlayScoreReading(mode_reason=normalization_reason)
                    report["ocr_ms"] = None
                else:
                    started = perf_counter_ns()
                    reading = reader.read(corrected)
                    elapsed = (perf_counter_ns() - started) / 1_000_000
                    ocr_ms.append(elapsed)
                    report["ocr_ms"] = round(elapsed, 3)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            context["input_errors"] += 1
            published["input_errors"] += 1
            report.update(status="input-error", reason=type(error).__name__)
            emit(json.dumps(report, ensure_ascii=False))
            continue
        status, swapped = _count_result(context, expected, reading)
        if expected.play_id not in plays:
            plays[expected.play_id] = DeveloperApiState(ReplaySink())
        state = plays[expected.play_id]
        t = expected.elapsed_ms / 1000.0
        state.frame(True, now=t)
        if normalization_reason.startswith("not-play:"):
            state.transition("init", now=t)
        else:
            state.transition("play", now=t)
            state.observe_live(reading, expected.elapsed_ms, 1, now=t)
        data = state.transport.latest
        keys = ("score_display", "score", "ex_score")
        delivered = PlayScoreReading(**{key: data[key] if data else None for key in keys})
        delivered_status, delivered_swapped = _count_result(published, expected, delivered)
        report.update(
            actual={
                "score_display": reading.score_display,
                "score": reading.score,
                "ex_score": reading.ex_score,
            },
            published={key: getattr(delivered, key) for key in keys},
            published_status=delivered_status,
            published_swapped=delivered_swapped,
            mode_reason=reading.mode_reason,
            marker_distances=dict(reading.marker_distances),
            digit_issues=[asdict(issue) for issue in reading.digit_issues],
            status=status,
            swapped=swapped,
        )
        emit(json.dumps(report, ensure_ascii=False))

    accepted = all(
        all(not row["incorrect"] and not row["input_errors"] for row in group.values())
        and all(group[mode]["correct_with_primary"] > 0 for mode in MODES)
        for group in (by_mode, published_by_mode)
    )
    for group in (by_mode, published_by_mode):
        for row in group.values():
            row["accuracy"] = row["correct"] / row["tested"] if row["tested"] else None
    emit(json.dumps({
        "kind": "summary",
        "by_expected_mode": by_mode,
        "published_by_expected_mode": published_by_mode,
        "normalization": timing_summary(normalization_ms),
        "ocr": timing_summary(ocr_ms),
        "accepted": accepted,
        "acceptance_rule": "no errors or incorrect values and at least one exact match with a non-null main score per mode for both OCR and playback. Missing frames count in accuracy.",
        "scope": "supplied dataset only; synthetic success does not verify real captures",
    }, ensure_ascii=False))
    return accepted


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Compare SDVX play-score recognition to a CSV")
    parser.add_argument("--images", required=True, type=Path, help="local capture folder")
    parser.add_argument("--expected", required=True, type=Path, help="ground-truth CSV")
    parser.add_argument("--calibration", type=Path, help="local two-mode JSON calibration; omitted uses the production default")
    args = parser.parse_args(argv)
    try:
        images = args.images.resolve(strict=True)
        if not images.is_dir():
            raise ValueError("--images must be a directory")
        expected = read_expected(args.expected)
        calibration = PlayScoreCalibration.from_json(args.calibration) if args.calibration else None
        with production_normalizer() as normalize:
            return 0 if evaluate(images, expected, PlayScoreReader(calibration), normalize) else 1
    except (OSError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
