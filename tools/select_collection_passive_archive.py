"""Explicit bounded passive right-list recording, never route authorization.

Keep only five important normalized right-list crops plus small diagnostic row
witnesses. No disk I/O on the acquisition path. A stopped route stays stopped;
quiet pixels are a recording milestone, not a movement/capture verdict.
"""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
from time import perf_counter
from zipfile import ZipFile

from PIL import Image

from tools import select_collection_capture as cap
from tools.select_collection_jackets import evaluate_rows

ROI = (568, 675, 1056, 1460)
ROW_OFFSETS = dict(above=-174, selected=0, below=174, two_below=348)
STAGES = ("source", "first_change", "first_conflict", "stable_after", "last")
MAX_FRAMES = len(STAGES)
JACKET_STAGES = ("source", "stable_after", "last")


@dataclass(frozen=True)
class Recorded:
    sequence: int
    at: float
    polled_at: float
    processed_at: float
    phase: str
    status: str
    pixels: Image.Image | None
    rows: dict
    old_pair_result: dict | None


def right_roi(image, geometry, region):
    """Exact existing normalization for the pinned geometry; no position correction."""
    if geometry is None or not isinstance(image, Image.Image):
        return None
    size, box, flip, angle = geometry
    image = cap.apply_region(image, region)
    if image.size != size or angle not in cap.TURN or box != cap.centered(size, angle in (90, 270)):
        return None
    return cap.normalized_rgb(cap.oriented_pixels(image, flip), geometry).crop(ROI)


def normalized(roi):
    if roi is None:
        return None
    image = Image.new("RGB", cap.SIZE)
    image.paste(roi, ROI[:2])
    return image


def row_witnesses(roi):
    if roi is None:
        return {name: None for name in ROW_OFFSETS}
    image = normalized(roi)
    return {name: cap._list_row_evidence(image, offset, require_title=False)
            for name, offset in ROW_OFFSETS.items()}


def quiet(a, b):
    # Diagnostic-only: at least three independently structured rows and
    # the selected row, same set of rows, no change in their artwork.
    present = {name for name, row in a.items() if row is not None}
    return (len(present) >= 3 and "selected" in present
            and present == {name for name, row in b.items() if row is not None}
            and all(a[name].same_art(b[name]) for name in present))


class PollTiming:
    """Wall-clock diagnostics only. Never feed these values to the route."""
    def __init__(self, archive):
        self.archive = archive
        self.previous = perf_counter()

    def acquired(self, sample):
        sequence = getattr(sample, "sequence", None)
        self.row = dict(sequence=sequence if type(sequence) is int else None)
        if len(self.archive.poll_timings) < 101:
            self.archive.poll_timings.append(self.row)
        else:
            self.archive.omitted_timings += 1
        self.mark("poll_ms")

    def mark(self, name):
        now = perf_counter()
        self.row[name] = round((now - self.previous) * 1000, 3)
        self.previous = now


class PassiveArchive:
    """Archive first events and the latest actual observation, not a video."""
    def __init__(self, path):
        self.path = Path(path)
        self.geometry = self.region = self.run_id = self.generation = None
        self.frames = {}
        self.jackets = None
        self.poll_timings = []
        self.omitted_timings = 0
        self.total = self.missing = self.omitted = 0
        self.old_end = self.record_end = self.start_at = self.deadline = None
        self.old_reason = self.record_reason = None
        self.last_sequence = self.last_at = None
        self.first_gap = None
        self.changed = self.departed = False
        self.stable_first = self.stable_previous = None
        self.stable_at = self.stable_prev_at = None
        self.stable_count = 0

    def start(self, sample, geometry, region, run_id, processed_at):
        self.geometry, self.region, self.run_id = geometry, region, run_id
        self.generation = sample.generation
        self.note(sample, processed_at, phase="source", status="source")

    def _reset_quiet(self, frame):
        self.stable_first = self.stable_previous = frame.rows
        self.stable_at = self.stable_prev_at = frame.at
        self.stable_count = 1

    def note(self, sample, polled_at, *, phase, status, conflict=False, old_pairs=None, processed_at=None):
        if (sample is None or not sample.sender_new or sample.generation != self.generation
                or type(sample.sequence) is not int or not isfinite(sample.at)
                or not isfinite(polled_at) or not 0 <= polled_at-sample.at <= .35):
            self.missing += 1
            return
        if self.last_sequence is not None:
            if (sample.sequence, sample.at) == (self.last_sequence, self.last_at):
                return
            if sample.sequence <= self.last_sequence or sample.at <= self.last_at:
                self.missing += 1
                return
            if sample.at-self.last_at > .35:
                self.first_gap = self.first_gap or dict(sequence=sample.sequence, at=sample.at)
                self.stable_first = self.stable_previous = None
        self.last_sequence, self.last_at = sample.sequence, sample.at
        self.total += 1
        try:
            pixels = right_roi(sample.image, self.geometry, self.region)
            rows = row_witnesses(pixels)
        except (ValueError, TypeError, AttributeError, OSError):
            pixels, rows = None, row_witnesses(None)
        if pixels is None:
            self.missing += 1
        if processed_at is None or not isfinite(processed_at):
            processed_at = polled_at
        frame = Recorded(sample.sequence, sample.at, polled_at, processed_at, phase, status,
                         pixels, rows, old_pairs)
        if phase == "source":
            self.frames["source"] = frame
        else:
            source = self.frames.get("source")
            # This is only the first visible difference, not a move proof.
            changed = (source is not None and pixels is not None and source.pixels is not None
                       and source.pixels.tobytes() != pixels.tobytes())
            if not self.changed and changed:
                self.changed = True
                self.frames["first_change"] = frame
            if conflict and "first_conflict" not in self.frames:
                self.frames["first_conflict"] = frame
            if (source is not None and pixels is not None and (status in ("candidate", "destination", "contradiction", "skip", "mixed_titles")
                    or not quiet(source.rows, frame.rows))):
                self.departed = True
            if self.departed and pixels is not None:
                if (self.stable_previous is not None
                        and 0 < frame.at-self.stable_prev_at <= .35
                        and quiet(self.stable_previous, frame.rows)
                        and quiet(self.stable_first, frame.rows)):
                    self.stable_previous, self.stable_prev_at = frame.rows, frame.at
                    self.stable_count += 1
                    if ("stable_after" not in self.frames and self.stable_count >= 3
                            and frame.at-self.stable_at >= .2):
                        self.frames["stable_after"] = frame
                else:
                    self._reset_quiet(frame)
            else:
                self.stable_first = self.stable_previous = None
            self.frames["last"] = frame
        self.omitted = max(0, self.total-len({value.sequence for value in self.frames.values()}))
        assert len(self.frames) <= MAX_FRAMES

    def conclusion(self, *, start, deadline, old_end, old_reason, record_end, record_reason):
        self.start_at, self.deadline = start, deadline
        self.old_end, self.old_reason = old_end, old_reason
        self.record_end, self.record_reason = record_end, record_reason

    def select_jackets(self, comparison):
        """After disarm, join existing pixels by publication, never by song or proximity."""
        self.jackets = {}
        from tools.select_collection_e import PassivePixels
        if not comparison.passive:
            return
        source = comparison.first_source
        w = comparison.witness
        frame = self.frames.get("source")
        if (frame and w and (self.generation, frame.sequence, frame.at) == (w.generation, w.sequence, w.at)
                and source and source.geometry == self.geometry and source.parts):
            image = source.parts.get("jacket")
            if image is not None and image.mode == "RGB" and image.size == (384, 384):
                self.jackets[frame.sequence] = image.tobytes()
        wanted = {(f.sequence, f.at) for stage in ("stable_after", "last")
                  if (f := self.frames.get(stage)) is not None}
        for entry in (*comparison.frames, *comparison.post_frames):
            sm = entry.sample
            if (sm.generation == self.generation and (sm.sequence, sm.at) in wanted
                    and isinstance(entry.image, PassivePixels) and entry.image.geometry == self.geometry):
                self.jackets[sm.sequence] = entry.image.jacket_rgb

    def _write_jackets(self, out):
        from tools.select_collection_e import _sharpness
        diagnostics, written = {}, {}
        for stage in JACKET_STAGES:
            frame = self.frames.get(stage)
            if frame is None:
                diagnostics[stage] = {"status": "stage_missing"}
                continue
            seq = frame.sequence
            item = diagnostics[stage] = dict(sequence=seq, acquisition_at=frame.at)
            if seq in written:
                item.update(status="same_acquisition", same_as=written[seq])
                continue
            rgb = self.jackets.get(seq)
            if rgb is None or len(rgb) != 384*384*3:
                item["status"] = "pixels_missing"
                continue
            try:
                image = Image.frombytes("RGB", (384, 384), rgb)
                center = image.crop(cap._RECAPTURE_CENTER)
                ready, metrics = _sharpness(center)
                buf = BytesIO()
                image.save(buf, "PNG")
            except (ValueError, TypeError, RuntimeError, OSError, ArithmeticError):
                item["status"] = "diagnostic_failed"
                continue
            path = stage + "/jacket.png"
            out.writestr(path, buf.getvalue())
            written[seq] = stage
            item.update(status="saved", file=path, center_rgb_sha256=sha256(center.tobytes()).hexdigest(),
                        quality_ready=bool(ready), quality=metrics)
        return diagnostics

    def finish(self):
        if not self.frames:
            return False
        from tools import select_propose as proposal
        path = proposal.safe_path(self.path, missing=True)
        source = self.frames.get("source")
        frames = []
        with ZipFile(path, "x") as out:
            for stage in STAGES:
                frame = self.frames.get(stage)
                if frame is None:
                    continue
                data = dict(stage=stage, sequence=frame.sequence, acquisition_at=frame.at,
                            polled_at=frame.polled_at, processed_at=frame.processed_at, phase=frame.phase, status=frame.status,
                            raw_roi=frame.pixels is not None, old_pair_result=frame.old_pair_result,
                            rows={k: v is not None for k, v in frame.rows.items()})
                if source is not None and frame is not source and source.pixels is not None and frame.pixels is not None:
                    # Original fixed-lattice comparisons are informative even
                    # when the shifted frame is not correctly aligned. Never
                    # reinterpret these values as a route authorization.
                    data["fixed_grid"] = evaluate_rows(source.rows, frame.rows, include_text=True).as_dict()
                    try:
                        from tools.select_collection_e import down_row_assessment
                        data["shift_diagnostic"] = down_row_assessment(normalized(source.pixels), normalized(frame.pixels))
                    except (ImportError, AttributeError, TypeError, ValueError, RuntimeError):
                        data["shift_diagnostic"] = {"status": "not_evaluated"}
                frames.append(data)
                if frame.pixels is not None:
                    buf = BytesIO()
                    frame.pixels.save(buf, "PNG")
                    out.writestr(f"{stage}/right-list.png", buf.getvalue())
            manifest = dict(schema=1, diagnostic_only=True, operation_id=self.run_id,
                            automatic_inputs=0, geometry=self.geometry,
                            capture_region=self.region, normalized_size=cap.SIZE,
                            right_roi=ROI, pitch=174, row_offsets=ROW_OFFSETS,
                            started_at=self.start_at, deadline=self.deadline,
                            a_ended_at=self.old_end, a_stop_reason=self.old_reason,
                            record_ended_at=self.record_end, record_stop_reason=self.record_reason,
                            poll_timings=self.poll_timings, omitted_timings=self.omitted_timings,
                            publications_seen=self.total, missing=self.missing, omitted_by_stage_limit=self.omitted,
                            first_gap=self.first_gap, stable_after_is_not_move_confirmation=True,
                            max_saved_stages=MAX_FRAMES, frames=frames)
            if self.jackets is not None:
                manifest["jacket_diagnostics"] = self._write_jackets(out)
            out.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2))
        return True
