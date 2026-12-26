"""Bounded first-selection diagnostics. Never supply evidence to the controller."""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
from uuid import uuid4
from zipfile import ZipFile

# Scope storage timing to just the first automatic record call. Manual
# collection and concurrent catalog users have no active measurement.
_recording = ContextVar("collection_recording", default=None)


def mark(stage):
    timing = _recording.get()
    if timing is not None:
        timing.mark(stage)


def _compare(a, b):
    """Post-run comparisons only. Null movement means no unique measurement."""
    if not a or not b or not a.parts or not b.parts:
        return None
    from tools import select_collection_capture as cap
    from tools.select_collection_marquee import translation
    from tools.select_collection_start import digit_failures
    old, new = (cap._collection_text_masks(item.parts, clipped_status=False) for item in (a, b))
    rows = {}
    for name in ("adjacent_above", "adjacent_below", "adjacent_two_below"):
        x, y = getattr(a, name, None), getattr(b, name, None)
        rows[name] = (None if x is None or y is None else bool(x.same_position(y)))
    return dict(slot_same=a.slot == b.slot, levels_same=a.levels == b.levels,
                geometry_same=a.geometry == b.geometry, rows=rows,
                center_same=a.parts["jacket"].crop(cap._RECAPTURE_CENTER).tobytes() ==
                            b.parts["jacket"].crop(cap._RECAPTURE_CENTER).tobytes(),
                badge_same=a.parts["difficulty"].tobytes() == b.parts["difficulty"].tobytes(),
                digit_failures=digit_failures(a, b),
                measured_dx=[translation(x, y) for x, y in zip(old, new)])


class StartTiming:
    """Keep a small window around the first save; defer comparisons and I/O."""
    def __init__(self, clock):
        self.clock = clock
        self.trial = uuid4().hex
        self.frames = deque(maxlen=10)
        self.saved_window = []
        self.current = None
        self.previous = self.anchor = self.previous_at = None
        self.anchor_frame = None
        self.generation = None
        self.epoch = 0
        self.saved = self.closed = False
        self.rejections = deque(maxlen=4)
        self.comparison_key = None
        self.comparison = None

    def mark(self, stage):
        if self.current is not None and not self.closed:
            self.current["times"][stage] = self.clock()

    def poll(self, sample, now, started, status, stage, *, processing_at=None):
        if self.closed:
            return
        generation = getattr(sample, "generation", None)
        if generation is not None and generation != self.generation:
            self.epoch += 1
            self.generation = generation
        at = getattr(sample, "at", None)
        if not isinstance(at, (float, int)) or not math.isfinite(at):
            at = None
        seq = getattr(sample, "sequence", None)
        self.current = dict(stage=stage, source=status,
                            generation=self.epoch if generation is not None else None,
                            sequence=seq if type(seq) is int else None, acquired=at,
                            age_ms=None if at is None else round(1000*(now-at), 3),
                            interval_ms=None if at is None or self.previous_at is None else
                            round(1000*(at-self.previous_at), 3),
                            tracking="not evaluated", panes=None,
                            times=dict(poll_start=started, poll_end=now))
        if stage == "save_checkpoint" and processing_at is not None:
            self.current.update(processing_age_ms=None if at is None else round(1000*(processing_at-at), 3),
                                queue_wait_ms=round(1000*(processing_at-now), 3))
            if status in ("stale", "unconfirmed", "disconnected", "cached"):
                self.current["reason_code"] = {
                    "stale": "stale_frame", "unconfirmed": "sender_unconfirmed",
                    "disconnected": "disconnected", "cached": "cached_frame",
                }[status]
        # Retain evidence only across uninterrupted re-polls of this
        # publication. The raw sender identity never enters the trace.
        if (status != "cached" or None in self._publication()
                or self._publication() != self.comparison_key):
            self.comparison = None
        self.frames.append((self.current, self.previous, None))

    def observed(self, ob):
        if not self.closed:
            self.mark("recognition_end")
            self.current["kind"] = ob.kind
            self.frames[-1] = (self.current, self.previous, ob)

    def arm(self, ob):
        self.frames.clear()
        self.current["stage"] = "F8"
        self.anchor_frame = self.current
        self.anchor = self.previous = ob
        self.previous_at = self.current["acquired"]

    def _publication(self):
        return tuple(self.current[field] for field in ("generation", "sequence", "acquired"))

    def compared(self, prior, previous_slot, slot):
        # F8 comparisons precede arm(), so previous_at is not set yet.
        self.comparison_key = self._publication()
        self.comparison = dict(interval_ms=round(1000*(self.current["acquired"] - prior), 3),
                               previous_slot=previous_slot, slot=slot)
        self.current.update(self.comparison)

    def reject(self, code, digits=None):
        # Only structured fields from the gates. Never parse or copy a
        # console message (including errors from the foreground adapter).
        if self.current["source"] == "cached":
            if self.comparison is not None and code != "stale_frame":
                self.current["comparison"] = self.comparison
            elif code not in ("stale_frame", "focus_rejected"):
                code, digits = "cached_unverified", None
        self.rejections.append({**self.current, "stage": "F8 rejected",
                                "reason_code": code, "digit_failures": digits})

    def failure(self, selection, error):
        if self.closed:
            return
        from tools.select_collection_start import SelectionRejected
        trace = selection.evaluated_trace
        if trace is not None and trace.status == "acquisition gap":
            self.current["reason_code"] = "acquisition_gap"
        elif isinstance(error, SelectionRejected):
            self.current.update(reason_code=error.code, digit_failures=error.digits)

    def evaluated(self, selection, ob):
        if self.closed:
            return
        self.mark("selection_end")
        trace = selection.evaluated_trace
        if trace is not None:
            self.current.update(tracking=trace.status, ready=trace.ready,
                                panes=[dict(status=p.status, dx=p.motion, positive=p.latest_positive)
                                       for p in trace.panes] or None)
        if selection.last_observation is ob:
            self.previous = ob
            self.previous_at = self.current["acquired"]

    @contextmanager
    def recording(self):
        if self.closed or self.saved:
            yield
            return
        token = _recording.set(self)
        try:
            self.mark("record_start")
            yield
            self.mark("record_end")
            self.saved = True
            self.saved_window = list(self.frames)
            self.frames.clear()
        finally:
            _recording.reset(token)

    def finish(self, log, reason, archive=None):
        # Never serialize an observation, raw generation (contains the sender
        # name), arbitrary exception text, image path or approval data.
        lines = []
        def emit(**fields):
            lines.append(json.dumps(dict(trial=self.trial, **fields), allow_nan=False))
        for rejection in self.rejections:
            emit(**rejection)
        if self.anchor_frame is not None:
            emit(**self.anchor_frame)
        for row, prior, current in self.saved_window + list(self.frames):
            if self.anchor is None:
                break
            emit(**row, vs_f8=_compare(self.anchor, current), vs_previous=_compare(prior, current))
        causes = ("F9", "Ctrl+C", "focus", "stalled", "generation", "disconnected", "stale",
                  "notification unavailable", "initial selection changed", "continuity lost",
                  "count_limit", "diagnostic_before_input", "level digit image changed")
        emit(stage="end", record_completed=self.saved,
             result=next((s for s in causes if s in reason), "other"))
        for line in lines:
            log("[START_TRACE] " + line)
        if archive is not None:
            with ZipFile(archive, "x") as out:
                out.writestr("start-trace.jsonl", "\n".join(lines) + "\n")
