"""Opt-in, bounded local evidence for a single diagnostic movement.

Only normalized collection crops, not whole screens or sender identities.
The polling thread retains references to its freshly created crop images.
Encoding and file I/O are deferred until after the input adapter is disarmed.
"""
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from PIL import Image

from tools import select_collection_capture as cap

STAGES = ("source", "first_provisional", "first_valid", "first_difference",
          "first_stationary_failure", "first_rejected", "last")


class FieldArchive:
    """At most seven actual frames; no retry, timing or recognition authority."""

    def __init__(self, path):
        self.path = Path(path)
        self.frames = {}

    def note(self, stage, sample, ob):
        if stage not in STAGES:
            return
        if stage != "last" and stage in self.frames:
            return
        seq = getattr(sample, "sequence", None)
        at = getattr(sample, "at", None)
        if type(seq) is not int or not isinstance(at, (int, float)) or not isfinite(at):
            return
        parts = getattr(ob, "parts", None)
        # Detector's crops are fresh, independent PIL images. Never retain
        # the source framebuffer and never make another acquisition here.
        if (not isinstance(parts, dict) or not all(
                isinstance(parts.get(k), Image.Image)
                and parts[k].mode == "RGB"
                and parts[k].size == (box[2]-box[0], box[3]-box[1])
                for k, box in cap.BOXES.items())):
            parts = None
        else:
            parts = {k: parts[k] for k in cap.BOXES}
        self.frames[stage] = (seq, at, parts)

    def finish(self):
        if not self.frames:
            return False
        # Do not overwrite an existing archive; reject unsafe path components
        # before writing, as for the rest of the collector's local output.
        from tools import select_propose as proposal
        path = proposal.safe_path(self.path, missing=True)
        origin = self.frames.get("source")
        entries = []
        with ZipFile(path, "x") as out:
            for stage in STAGES:
                frame = self.frames.get(stage)
                if frame is None:
                    continue
                seq, at, parts = frame
                entries.append(dict(stage=stage, sequence=seq, at=at,
                                    ms=None if origin is None else round((at-origin[1])*1000),
                                    crops=parts is not None))
                if parts is None:
                    continue
                for name, image in parts.items():
                    buf = BytesIO()
                    image.save(buf, "PNG")
                    out.writestr(f"{stage}/{name}.png", buf.getvalue())
            out.writestr("manifest.json", json.dumps(dict(schema=1, frames=entries),
                                                    allow_nan=False, indent=2))
        return True


class FieldPollingTrace:
    """Bounded numeric timing evidence; emit only after the single operation."""

    LIMIT = 64

    def __init__(self):
        self.rows = []
        self.omitted = 0

    def note(self, *, operation, sample, pre_send_at, status,
             poll_start, poll_end, wait_start, requested, wait_end, switching,
             processing_end=None, terminal=False, recognition_ms=None,
             arrival_ms=None, recognition_reused=False, panel_ocr_reused=False):
        if len(self.rows) >= self.LIMIT:
            self.omitted += 1
            if not terminal:
                return
            # Keep the last acquisition that actually made the stop/complete
            # decision even when the earlier diagnostic buffer filled up.
            self.rows.pop()
        at = getattr(sample, "at", None)
        sequence = getattr(sample, "sequence", None)
        at = at if isinstance(at, (int, float)) and isfinite(at) else None
        def ms(seconds):
            return round(seconds*1000, 3)
        processing_end = processing_end if processing_end is not None else wait_start
        self.rows.append(dict(operation_id=operation, sequence=sequence if type(sequence) is int else None,
                              after_pre_send_ms=ms(at-pre_send_at) if at is not None else None,
                              status=status, switching=bool(switching),
                              terminal=bool(terminal),
                              recognition_ms=None if recognition_ms is None else round(recognition_ms, 3),
                              arrival_ms=None if arrival_ms is None else round(arrival_ms, 3),
                              recognition_reused=bool(recognition_reused),
                              panel_ocr_reused=bool(panel_ocr_reused),
                              poll_ms=ms(poll_end-poll_start),
                              processing_ms=ms(processing_end-poll_end),
                              before_wait_ms=None if wait_start is None else ms(wait_start-poll_end),
                              requested_wait_ms=None if requested is None else ms(max(0, requested)),
                              actual_wait_ms=None if wait_start is None or wait_end is None
                              else ms(wait_end-wait_start)))

    def finish(self, log):
        for row in self.rows:
            log("[MOVE_POLL] " + json.dumps(row, allow_nan=False))
        if self.omitted:
            log("[MOVE_POLL] " + json.dumps(dict(omitted=self.omitted)))
