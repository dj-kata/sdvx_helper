"""Explicitly enabled local score evidence. Never reads the capture source itself."""
from dataclasses import asdict
from itertools import chain
import json
import logging
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread

from src.play_score_reader import FRAME_SIZE, HUD_ORIGIN, HUD_SIZE, digit_distances, digit_hash64

log = logging.getLogger(__name__)
_MAX_ROWS = 12_000
_ROW_CAPS = {"before": 16, "missing": 32, "after": 16, "control": 20}
_QUEUE_SIZE = 64
_MIN_IMAGE_SPACING = {"before": 8, "missing": 5, "after": 8, "control": 25}


def _digits(hud, field, start):
    """Run candidate inspection on the exact corrected OCR pixels, not a recapture."""
    x, y = HUD_ORIGIN
    if field is None:
        return []
    slots = chain.from_iterable(((group, slot, rect) for slot, rect in enumerate(group.rects))
                                for group in field.groups)
    result = []
    for idx, (group, slot, rect) in enumerate(slots):
        if idx < start:
            continue
        left, top, right, bottom = rect.box
        if not (x <= left and y <= top and right <= x+hud.width and bottom <= y+hud.height):
            continue
        digit = hud.crop((left-x, top-y, right-x, bottom-y)).convert("L")
        signature = digit_hash64(digit, group.luminance_threshold)
        distances = digit_distances(signature, group, slot)
        ranked = sorted((distance, n) for n, distance in enumerate(distances))
        low, high = digit.getextrema()
        dim = (group.dim_zero_threshold is not None and group.dim_zero_reference is not None
               and high <= group.luminance_threshold)
        result.append(dict(index=idx, box=rect.box,
                           dim_zero_distance=((digit_hash64(digit, group.dim_zero_threshold)
                                               ^ group.dim_zero_reference).bit_count() if dim else None),
                           top=[dict(digit=n, distance=d) for d, n in ranked[:2]],
                           distance_6=distances[6],
                           distance_8=distances[8],
                           luminance_min=low, luminance_max=high,
                           luminance_mean=round(sum(digit.tobytes()) / (digit.width * digit.height), 3)))
    return result


class LiveScoreDiagnostics:
    """Maintain a small bounded queue and write to an exclusive local directory."""

    def __init__(self, root, calibration):
        self.calibration = calibration
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.images = self.root / "live-hud"
        self.images.mkdir()  # Never append to or overwrite a previous diagnostic run.
        # Restrict EX evidence to the calibrated five slots inside the HUD.
        x, y = HUD_ORIGIN
        w, h = HUD_SIZE
        boxes = [r.box for g in calibration.ex_score.ex_score.groups for r in g.rects]
        self._ex_box = None
        if boxes and all(x <= l < r <= x+w and y <= t < b <= y+h for l, t, r, b in boxes):
            left, top, right, bottom = zip(*boxes)
            self._ex_box = (min(left)-x, min(top)-y, max(right)-x, max(bottom)-y)
        self._queue = Queue(maxsize=_QUEUE_SIZE)
        self._stop = Event()
        self._last = self._previous = None
        self._image_ids = set()
        self._counter = self._dropped = self._limit = 0
        self._image_counts = dict.fromkeys(_ROW_CAPS, 0)
        self._last_image = dict((kind, -100) for kind in _ROW_CAPS)
        self._writer = Thread(target=self._write, name="live-score-diagnostics", daemon=True)
        self._writer.start()

    def _offer(self, record):
        try:
            self._queue.put_nowait(record)
            return True
        except Full:
            self._dropped += 1
            return False

    def _image(self, kind, frame, hud):
        if (hud is None or frame in self._image_ids or self._image_counts[kind] >= _ROW_CAPS[kind]
                or frame - self._last_image[kind] < _MIN_IMAGE_SPACING[kind]):
            return
        if self._offer(("image", (kind, frame, hud))):
            self._image_counts[kind] += 1
            self._last_image[kind] = frame
            self._image_ids.add(frame)

    def capture(self, image, raw, state, *, token, observed_ms, sampled_at, read_finished_at,
                expired_before_handoff=False, normalization=None):
        if self._stop.is_set():
            return
        if self._counter >= _MAX_ROWS:
            self._limit += 1
            return
        self._counter += 1
        frame = self._counter
        hud = None
        if image is not None and image.size == FRAME_SIZE:
            x, y = HUD_ORIGIN
            w, h = HUD_SIZE
            hud = image.crop((x, y, x + w, y + h)).convert("RGB")

        event = state.get("event")
        if event is not None:
            # Allow explicit join to the receiver, but don't copy song names.
            event = {k: event[k] for k in ("session_id", "play_id", "sequence", "timestamp_ms", "type")} | {
                "data": {k: v for k, v in event["data"].items() if k != "music"}
            }
        raw_data = asdict(raw) if raw is not None else None
        row = dict(normalization=normalization, frame=frame, frame_token=token, observed_at_ms=observed_ms,
                   sampled_at=sampled_at, read_finished_at=read_finished_at,
                   expired_before_handoff=expired_before_handoff,
                   calibration_sha256=self.calibration.sha256,
                   raw=raw_data, guard_before=state.get("before"), guard_after=state.get("after"),
                   session_id=state.get("session_id"), play_id=state.get("play_id"),
                   event=event, snapshot_only=state.get("snapshot_only", False))
        if not self._offer(("frame", (row, hud))):
            return

        if raw is None or raw.score_display not in ("score", "ex_score") or hud is None or not state:
            self._last = self._previous = None
            return
        if raw.score_display == "ex_score":
            if self._ex_box is None:
                self._last = self._previous = None
                return
            hud = hud.crop(self._ex_box)
            missing = raw.ex_score is None
        else:
            missing = state["after"][1][0] is None
        context = (state["play_id"], token[0] if token else None, raw.score_display)
        previous = self._previous if self._last == context else None
        if missing:
            if previous and not previous[2]:
                self._image("before", previous[0], previous[1])
            self._image("missing", frame, hud)
        else:
            if previous and previous[2]:
                self._image("after", frame, hud)
            self._image("control", frame, hud)
        self._last = context
        self._previous = (frame, hud, missing)

    def _write(self):
        try:
            with (self.root / "live-score.jsonl").open("x", encoding="utf-8", newline="\n") as out:
                def emit(record):
                    out.write(json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n")

                emit(dict(kind="header", version=1, calibration_sha256=self.calibration.sha256,
                          max_rows=_MAX_ROWS, image_caps=_ROW_CAPS))
                while not self._stop.is_set() or not self._queue.empty():
                    try:
                        kind, obj = self._queue.get(timeout=0.1)
                    except Empty:
                        out.flush()
                        continue
                    if kind == "frame":
                        row, hud = obj
                        raw = row["raw"]
                        row["lower_digits"] = (_digits(hud, self.calibration.score.score, 4)
                                               if hud is not None and raw and raw["score_display"] == "score"
                                               else [])
                        if hud is not None and raw and raw["score_display"] == "ex_score":
                            row["ex_digits"] = _digits(hud, self.calibration.ex_score.ex_score, 0)
                            row["ex_box_in_hud"] = self._ex_box
                        emit(dict(kind="frame", **row))
                    else:
                        reason, frame, hud = obj
                        path = self.images / f"{frame:06d}.png"
                        with path.open("xb") as output:
                            hud.save(output, format="PNG")
                        emit(dict(kind="hud", frame=frame, reason=reason,
                                  file=f"live-hud/{path.name}"))
                emit(dict(kind="end", captured=self._counter, queued_drops=self._dropped,
                          row_limit_drops=self._limit, image_counts=self._image_counts))
        except Exception:
            self._stop.set()
            log.warning("ライブスコア診断の保存に失敗しました", exc_info=True)

    def close(self):
        self._stop.set()
        self._writer.join(timeout=4)
        if self._writer.is_alive():
            log.warning("ライブスコア診断の書き込みを終了まで確認できませんでした")
