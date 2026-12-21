"""Private, offline calibration replay. No capture fixtures are distributed here.

Run from the repository root: python -m misc.replay_s2b_calibration CAPTURE_FOLDER
Both provided layouts are supported; run them separately, never pool them.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
import lzma
from pathlib import Path
from time import perf_counter_ns

import numpy as np
from PIL import Image
from websockets.asyncio.client import connect

from misc.s2b_replay_checks import FIELDS, StreamHealth, phase_at, phase_plan
from misc.verify_play_scores import timing_summary
from src.developer_api_state import DeveloperApiState, FRAME_TIMEOUT
from src.developer_api_transport import DeveloperApiServer
from src.play_score_reader import FRAME_SIZE, HUD_ORIGIN, HUD_SIZE, PlayScoreCalibration, PlayScoreReader

DEFAULT_CALIBRATION = Path(__file__).parent / "calibration/s2b-r9.json"
SUPPORTED_MODES = {"ex": "ex_score", "score": "score"}
REPLAY_EPOCH_MS = 1_700_000_000_000
BOXES = {
    "hud": (0, 0, *HUD_SIZE),
    "header": (284, 27, 368, 49),
    "primary": (54, 72, 434, 126),
    "secondary": (184, 132, 382, 159),
}


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def open_capture(path):
    spec = json.loads((path / "regions.json").read_text(encoding="utf-8"))
    rows = read_jsonl(path / "frames.jsonl")
    if spec["format"] != "sdvx-hud-rgb-v1" or spec["axes"] != ["x", "frame", "y", "rgb"]:
        raise ValueError("unsupported capture layout")
    n = sum("hud" in row for row in rows)
    if n != spec["n_frames"]:
        raise ValueError("frame count mismatch")
    specs = spec["regions"]
    if set(specs) not in ({"hud"}, {"header", "primary", "secondary"}):
        raise ValueError("unsupported capture regions")
    arrays = {}
    for name, data in specs.items():
        x, y, right, bottom = BOXES[name]
        if tuple(data["box_ltrb"]) != BOXES[name]:
            raise ValueError(f"unexpected {name} dimensions")
        with lzma.open(path / (name + ".npy.xz"), "rb") as stream:
            array = np.load(stream, allow_pickle=False)
        if array.shape != (right - x, n, bottom - y, 3) or array.dtype != np.uint8:
            raise ValueError(f"unexpected {name} array")
        arrays[name] = np.ascontiguousarray(array.transpose(1, 2, 0, 3))
        if sha256(arrays[name]).hexdigest() != data["sha256_t_y_x_rgb"]:
            raise ValueError(f"incorrect {name} pixel digest")
    return spec, rows, arrays


def hud_at(arrays, index):
    if "hud" in arrays:
        return Image.fromarray(arrays["hud"][index])
    hud = Image.new("RGB", HUD_SIZE)
    for name, array in arrays.items():
        hud.paste(Image.fromarray(array[index]), BOXES[name][:2])
    return hud


def values(obj):
    if isinstance(obj, dict):
        return tuple(obj[name] for name in FIELDS)
    return tuple(getattr(obj, name, None) for name in FIELDS)


def expected(label):
    if label["phase"] == "fade":
        return None, None, None
    mode = SUPPORTED_MODES[label["observed_display"]]
    return (mode, *(None if label[key] is None else int(label[key])
                    for key in ("score_digits", "ex_score_digits")))


class ObservedServer(DeveloperApiServer):
    """Observe accepted play sends without replacing the real socket."""

    def __init__(self):
        super().__init__(0)
        self.last_play = None

    def submit(self, topic, envelope, **kwargs):
        accepted = super().submit(topic, envelope, **kwargs)
        if topic == "play" and not kwargs.get("snapshot_only"):
            if not accepted:
                raise RuntimeError("replay transport did not accept play state")
            self.last_play = envelope
        return accepted


async def replay(path, labels, reader, write, intervals=None):
    spec, rows, arrays = open_capture(path)
    session = json.loads((path / "session.json").read_text(encoding="utf-8"))
    play_id = session["play_id"]
    declared = SUPPORTED_MODES[spec["observed_display"]]
    health = StreamHealth(declared, intervals)
    server = ObservedServer()
    state = DeveloperApiState(server)
    server.start(state.initial())
    counts, reasons, issues = Counter(), Counter(), Counter()
    timings, failures = [], []
    index = 0
    labelled_ticks = set()
    try:
        async with asyncio.timeout(8):
            while server.bound_port is None:
                if server.start_error:
                    raise RuntimeError(server.start_error)
                await asyncio.sleep(.01)
        async with connect(f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play", proxy=None) as ws:
            wire = json.loads(await asyncio.wait_for(ws.recv(), 3))
            previous_values = (None, None)
            wire_during_fade = 0
            previous_ms = -1
            for tick, row in enumerate(rows, 1):
                if row["tick"] != tick or row["elapsed_ms"] <= previous_ms:
                    raise ValueError("unexpected tick or timestamp order")
                previous_ms = row["elapsed_ms"]
                label = labels.get(tick)
                phase = phase_at(intervals, row["elapsed_ms"], label)
                if label is not None and phase != label["phase"]:
                    raise ValueError(f"point label lies outside its phase interval at tick {tick}")
                is_fade = phase == "fade"
                reading = None
                if "hud" in row:
                    hud = hud_at(arrays, index)
                    index += 1
                    started = perf_counter_ns()
                    reading = reader.read_hud(hud)
                    timings.append((perf_counter_ns() - started) / 1_000_000)
                    reasons[reading.mode_reason] += 1
                    for issue in reading.digit_issues:
                        issues[f"{issue.field}:{issue.reason}"] += 1
                    if label and (fixture := path / "hud" / f"{tick:06}.webp").is_file():
                        with Image.open(fixture) as original:
                            if any(original.crop(BOXES[name]).convert("RGB").tobytes() != arrays[name][index-1].tobytes()
                                   for name in arrays):
                                raise ValueError(f"annotated WebP and replay pixels differ at {tick}")
                t = row["elapsed_ms"] / 1000
                sample_ms = row.get("source_ms")
                sample = sample_ms / 1000 if sample_ms is not None else None
                token = tuple(row["token"]) if row.get("token") else None
                # queue_full omits a play image despite a valid source token.
                # Preserve its gap but never re-read preceding pixels or fabricate a score.
                available = row["status"] in {"ok", "not_play"} and sample is not None
                fresh = state.frame(available, token, sampled_at=sample, now=t)
                if available:
                    state.transition(row["mode"], now=t)
                    if row["mode"] == "play" and fresh:
                        state.observe_live(reading if 0 <= t - sample < FRAME_TIMEOUT else None,
                                           REPLAY_EPOCH_MS + sample_ms, server.play_generation(), now=t, sampled_at=sample)
                raw = values(reading)
                kept = state._live_display, *state._live_values
                target = server.last_play
                while target is not None and wire["sequence"] < target["sequence"]:
                    event = json.loads(await asyncio.wait_for(ws.recv(), 3))
                    if event["type"] != "play" or event["sequence"] <= wire["sequence"]:
                        raise RuntimeError("invalid WebSocket play event order")
                    wire = event
                    counts["wire_events"] += 1
                    wire_during_fade += int(is_fade and any(v is not None for v in values(event["data"])[1:]))
                if target is not None and wire != target:
                    raise RuntimeError(f"WebSocket state did not match submitted payload at tick {tick}")
                delivered = values(wire["data"])
                evaluated = reading is not None and row["mode"] == "play"
                health.observe(row["elapsed_ms"], phase, evaluated, (raw, kept, delivered))
                counts["ticks"] += 1
                counts[f"status:{row['status']}"] += 1
                counts["out_of_play_ticks"] += row["status"] == "not_play"
                counts["uncaptured_play_ticks"] += row["mode"] == "play" and reading is None
                if reading is not None:
                    counts[f"{phase}_images"] += 1
                    if is_fade:
                        for layer, value in (("raw", raw), ("guard", kept), ("wire", delivered)):
                            counts[f"{layer}_fade_null"] += value == (None, None, None)
                    elif phase == "visible":
                        counts["mode_matched"] += raw[0] == declared
                        counts["mode_unknown"] += raw[0] is None
                        counts["mode_swapped"] += raw[0] not in (None, declared)
                        for i, field in enumerate(FIELDS[1:]):
                            counts[f"{field}_raw_present"] += raw[i+1] is not None
                            counts[f"{field}_hidden"] += field == "score" and declared == "ex_score" and raw[i+1] is None
                            counts[f"{field}_ocr_failed"] += (raw[0] == declared and
                                (field != "score" or declared == "score") and raw[i+1] is None)
                            counts[f"{field}_guard_rejected"] += raw[i+1] is not None and kept[i+1] is None
                            counts[f"{field}_wire_present"] += delivered[i+1] is not None
                            if raw[i+1] is not None:
                                last = previous_values[i]
                                counts[f"{field}_raw_regressions"] += last is not None and raw[i+1] < last
                        previous_values = tuple(new if new is not None else old
                                                for old, new in zip(previous_values, raw[1:]))
                counts["missing_tick_wire_null"] += reading is None and delivered == (None, None, None)
                record = dict(play_id=play_id, tick=tick, elapsed_ms=row["elapsed_ms"], source_ms=sample_ms,
                              status=row["status"], phase=phase, raw=raw, guard=kept, wire=delivered,
                              wire_sequence=wire["sequence"], digit_issues=[] if reading is None else
                              [asdict(issue) for issue in reading.digit_issues])
                if label is not None:
                    if reading is None:
                        raise ValueError(f"missing image for labelled tick {tick}")
                    labelled_ticks.add(tick)
                    # Test the absolute frame coordinate path used by the app,
                    # not just the relative crop path used in this replay.
                    frame = Image.new("RGB", FRAME_SIZE)
                    frame.paste(hud, HUD_ORIGIN)
                    if reader.read(frame) != reading:
                        raise RuntimeError(f"frame/HUD coordinate mismatch at tick {tick}")
                    wanted = expected(label)
                    record["expected"] = wanted
                    record["expected_digits"] = [label.get("score_digits"), label.get("ex_score_digits")]
                    for layer, value in (("raw", raw), ("guard", kept), ("wire", delivered)):
                        counts[f"{layer}_label_total:{label['phase']}"] += 1
                        counts[f"{layer}_label_matched:{label['phase']}"] += value == wanted
                        if value != wanted:
                            failures.append(dict(layer=layer, **record))
                if write is not None:
                    write(json.dumps(record, ensure_ascii=False) + "\n")
        if labelled_ticks != labels.keys():
            raise ValueError("not all labelled ticks were verified")
        counts["wire_nonnull_events_during_fade"] = wire_during_fade
    finally:
        if not await asyncio.to_thread(server.stop, 3):
            raise RuntimeError("replay server did not stop")
    label_totals = {kind: sum(label["phase"] == kind for label in labels.values())
                    for kind in ("visible", "fade")}
    label_check = dict(passed=bool(label_totals["visible"]) and not failures, counts=label_totals)
    return dict(scope="calibration-only", variant=spec["variant"], play_id=play_id,
                label_check=label_check, continuous_check=health.summary(wire_during_fade),
                observed_display=declared, session_display=session["display"], counts=counts,
                ocr_reasons=reasons, digit_issues=issues, labelled_mismatches=failures,
                ocr_timing=timing_summary(timings))


async def run(args, write=None):
    reader = PlayScoreReader(PlayScoreCalibration.from_json(args.calibration))
    labels = read_jsonl(args.labels or args.capture / "samples.jsonl")
    keys = [(label["observed_display"], label["tick"]) for label in labels]
    if len(keys) != len(set(keys)) or set(mode for mode, _ in keys) != SUPPORTED_MODES.keys():
        raise ValueError("labels must cover both modes with no duplicate ticks")
    strict = getattr(args, "strict", False)
    plans = phase_plan(getattr(args, "phases", None), SUPPORTED_MODES)
    if strict and not plans:
        raise ValueError("--strict requires --phases with explicit visible/fade intervals")
    ok = True
    for folder in SUPPORTED_MODES:
        by_tick = {lbl["tick"]: lbl for lbl in labels if lbl["observed_display"] == folder}
        summary = await replay(args.capture / folder, by_tick, reader, write, plans.get(folder))
        print(json.dumps(summary, ensure_ascii=False))
        counts = summary["counts"]
        ok &= summary["label_check"]["passed"] and not counts["mode_swapped"]
        images = sum(counts[f"{phase}_images"] for phase in ("visible", "fade", "unclassified"))
        ok &= counts["missing_tick_wire_null"] == counts["ticks"] - images
        ok &= counts["wire_fade_null"] == counts["fade_images"] and not counts["wire_nonnull_events_during_fade"]
        if strict:
            ok &= summary["continuous_check"]["passed"]
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path, help="extracted calibration capture root")
    parser.add_argument("--calibration", type=Path, default=DEFAULT_CALIBRATION)
    parser.add_argument("--labels", type=Path, help="use the more complete ROI pack labels with the full HUD pack")
    parser.add_argument("--phases", type=Path, help="JSON with half-open elapsed_ms intervals per play")
    parser.add_argument("--strict", action="store_true",
                        help="also fail on continuous defects in explicitly annotated phases")
    parser.add_argument("--frames-out", type=Path, help="optional new local JSONL file (contains private metadata)")
    args = parser.parse_args()
    try:
        if args.frames_out is None:
            return asyncio.run(run(args))
        with args.frames_out.open("x", encoding="utf-8") as out:
            return asyncio.run(run(args, out.write))
    except (OSError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
