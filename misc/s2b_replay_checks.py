"""Assess annotated intervals and continuous signals separately from labelled values."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json

LAYERS = ("raw", "guard", "wire")
FIELDS = ("score_display", "score", "ex_score")


@dataclass(frozen=True)
class Interval:
    phase: str
    start_ms: int
    end_ms: int


def phase_plan(path, folders):
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.keys() != set(folders):
        raise ValueError("phase plan must have ex and score timelines")
    plan = {}
    for folder, items in data.items():
        if not isinstance(items, list) or not items:
            raise ValueError("phase intervals must be a nonempty list")
        plan[folder] = []
        end = 0
        for item in items:
            if not isinstance(item, dict) or item.keys() != {"phase", "start_ms", "end_ms"}:
                raise ValueError("phase intervals require phase, start_ms and end_ms")
            interval = Interval(**item)
            if (interval.phase not in ("visible", "fade")
                    or type(interval.start_ms) is not int or type(interval.end_ms) is not int
                    or not end <= interval.start_ms < interval.end_ms):
                raise ValueError("phase intervals must be known, sorted and nonoverlapping")
            plan[folder].append(interval)
            end = interval.end_ms
        if not any(item.phase == "visible" for item in plan[folder]):
            raise ValueError("phase plan must include a visible interval")
    return plan


def phase_at(intervals, elapsed_ms, label):
    """Interval membership never depends on the existence of a still-image label."""
    if intervals is not None:
        for interval in intervals:
            if interval.start_ms <= elapsed_ms < interval.end_ms:
                return interval.phase
        return "unclassified"
    return label["phase"] if label is not None else "unclassified"


class Signal:
    def __init__(self):
        self.present = self.missing = self.regressions = 0
        self.longest_missing_ticks = self.longest_missing_ms = 0
        self.last = self.start = None
        self.streak = 0

    def break_gap(self, elapsed_ms):
        if self.start is not None:
            self.longest_missing_ms = max(self.longest_missing_ms, elapsed_ms - self.start)
            self.start = None
            self.streak = 0

    def observe(self, value, elapsed_ms):
        if value is None:
            self.missing += 1
            self.streak += 1
            self.longest_missing_ticks = max(self.longest_missing_ticks, self.streak)
            if self.start is None:
                self.start = elapsed_ms
        else:
            self.break_gap(elapsed_ms)
            self.present += 1
            if self.last is not None and value < self.last:
                self.regressions += 1
            self.last = value

    def summary(self):
        return {name: getattr(self, name) for name in ("present", "missing", "regressions",
                                                       "longest_missing_ticks", "longest_missing_ms")}


def _coalesce_intervals(intervals):
    """Compare signals over continuous phases, not annotation row boundaries."""
    if intervals is None:
        return None
    merged = []
    for item in intervals:
        if merged and merged[-1].phase == item.phase and merged[-1].end_ms == item.start_ms:
            previous = merged[-1]
            merged[-1] = Interval(previous.phase, previous.start_ms, item.end_ms)
        else:
            merged.append(item)
    return tuple(merged)


class StreamHealth:
    """No score truth is used here. Strict checks use zero defects in visible ticks."""

    def __init__(self, display, intervals):
        self.display = display
        self.intervals = _coalesce_intervals(intervals)
        self.visible = self.unclassified = 0
        self.mode_missing = Counter()
        self.mode_wrong = Counter()
        self.hidden_leaks = Counter()
        self.fade_leaks = Counter()
        self.indices = (1, 2) if display == "score" else (2,)
        self.signals = {layer: {FIELDS[i]: Signal() for i in self.indices} for layer in LAYERS}
        self.last_visible_interval = None

    def observe(self, elapsed_ms, phase, evaluated, snapshots):
        # Non-play, dropped capture and unknown phase must not count as OCR failures.
        if evaluated and phase == "unclassified":
            self.unclassified += 1
        if evaluated and phase == "visible":
            self.visible += 1
        interval = next((i for i in self.intervals or () if i.phase == "visible"
                         and i.start_ms <= elapsed_ms < i.end_ms), None)
        for layer, snapshot in zip(LAYERS, snapshots, strict=True):
            mode, score, ex = snapshot
            if evaluated and phase == "fade" and any(x is not None for x in snapshot):
                self.fade_leaks[layer] += 1
            if evaluated and (mode == "ex_score" or (phase == "visible" and self.display == "ex_score")):
                if score is not None:
                    self.hidden_leaks[layer] += 1
            if evaluated and phase == "visible":
                self.mode_missing[layer] += mode is None
                self.mode_wrong[layer] += mode not in (None, self.display)
            for i in self.indices:
                signal = self.signals[layer][FIELDS[i]]
                if self.last_visible_interval is not None and interval != self.last_visible_interval:
                    signal.break_gap(self.last_visible_interval.end_ms)
                    signal.last = None
                if evaluated and phase == "visible":
                    signal.observe(snapshot[i], elapsed_ms)
                else:
                    # Close at the first unavailable tick; do not attribute time
                    # with missing capture to the reader, guard or client.
                    signal.break_gap(elapsed_ms)
        self.last_visible_interval = interval

    def summary(self, fade_wire_events=0):
        if self.last_visible_interval is not None:
            for fields in self.signals.values():
                for signal in fields.values():
                    signal.break_gap(self.last_visible_interval.end_ms)
        failures = []
        if self.intervals is not None:
            if not self.visible:
                failures.append("no-visible-play-images")
            if self.unclassified:
                failures.append("unclassified-play-images")
            if fade_wire_events:
                failures.append("nonnull-wire-event-in-fade")
        by_layer = {}
        for layer, fields in self.signals.items():
            by_layer[layer] = dict(
                mode_missing=self.mode_missing[layer], mode_wrong=self.mode_wrong[layer],
                hidden_score_leaks=self.hidden_leaks[layer], fade_leaks=self.fade_leaks[layer],
                fields={field: signal.summary() for field, signal in fields.items()},
            )
            if self.intervals is None:
                continue
            for check in ("mode_missing", "mode_wrong", "hidden_score_leaks", "fade_leaks"):
                if by_layer[layer][check]:
                    failures.append(f"{layer}:{check}")
            for field, signal in fields.items():
                if signal.missing:
                    failures.append(f"{layer}:{field}:missing")
                if signal.regressions:
                    failures.append(f"{layer}:{field}:regression")
        return dict(evaluated=self.intervals is not None, passed=not failures if self.intervals is not None else None,
                    visible_images=self.visible, unclassified_images=self.unclassified,
                    layers=by_layer, failures=failures)
