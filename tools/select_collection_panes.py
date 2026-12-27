"""Independent, advisory text-pane evidence for a bounded selection operation.

A pane's apparent ability to scroll is not a song identity or a movement
receipt. Callers must use independent route checks, preserve their original
deadlines and create a new tracker for each selection epoch. Neither this
module nor its output grants a save or input permission.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite

import numpy as np

from tools.select_collection_marquee import (
    _mask, _ink_support, internal_gaps, translation,
)

NAMES = ("left_title", "left_artist", "right_title")
# Match the existing MarqueeTracker's continuity window, not a new route
# arrival deadline. The caller controls the lifetime of the selection epoch.
MAX_GAP = .35


@dataclass(frozen=True)
class PaneState:
    name: str
    state: str = "unknown"
    reason: str = "insufficient evidence"
    motion: int | None = None
    stable_frames: int = 0
    stable_seconds: float = 0.
    movement_steps: int = 0
    travel: int = 0
    scroll_history: bool = False
    head_sequence: int | None = None
    head_at: float | None = None
    head_direction: int = 0
    head_kind: str | None = None
    head_continuity: bool = False
    glyph: np.ndarray | None = field(default=None, repr=False, compare=False)

    def diagnostic(self):
        return {k: v for k, v in vars(self).items() if k != "glyph"}


@dataclass(frozen=True)
class PaneSnapshot:
    generation: object
    sequence: int
    at: float
    panes: tuple[PaneState, ...]
    status: str = "fresh"

    def diagnostic(self):
        return {"generation": self.generation, "sequence": self.sequence,
                "at": self.at, "valid_until": self.at+MAX_GAP,
                "status": self.status,
                "panes": [p.diagnostic() for p in self.panes]}


@dataclass(frozen=True)
class PaneDifference:
    name: str
    polarity: str = "unknown"
    glyph_difference: str = "unknown"
    reason: str = "unverified"


@dataclass(frozen=True)
class PaneComparison:
    panes: tuple[PaneDifference, ...]
    reason: str = "advisory only"

    @property
    def change_hint(self):
        return any(p.polarity in ("fixed_to_scroll", "scroll_to_fixed")
                   or p.glyph_difference == "different" for p in self.panes)

    @property
    def contradiction(self):
        """Confirmed different fixed glyphs, subject to caller's variant policy."""
        return any(p.glyph_difference == "different" for p in self.panes)

    def diagnostic(self):
        return {"panes": [vars(p) for p in self.panes],
                "change_hint": self.change_hint, "contradiction": self.contradiction,
                "reason": self.reason}


def _complete(mask):
    # Stronger than checking for potential scrolling: require actual support
    # and visible margins on both sides.
    if not _mask(mask) or not _ink_support(mask):
        return False
    y, x = np.nonzero(mask > 20)
    # Text masks are tightly cropped vertically in production; top/bottom
    # contact itself is not horizontal truncation evidence.
    return x.min() >= 2 and x.max() < mask.shape[1]-22 and np.ptp(y) >= 5


def _glyph(mask):
    # Keep only strong glyph pixels, not pane background or its position.
    ink = mask > 20
    _, x = np.nonzero(ink)
    result = np.where(ink[:, x.min():x.max()+1],
                      mask[:, x.min():x.max()+1], 0).astype(np.int16)
    result.setflags(write=False)
    return result


class _History:
    def __init__(self):
        self.anchor = self.previous = None
        self.stationary_at = None
        self.stable_frames = self.steps = self.travel = self.direction = 0
        self.scroll = self.broken = False
        self.head_sequence = self.head_at = self.head_kind = None
        self.head_direction = 0

    def observe(self, name, current, at, sequence, candidate, motion):
        if not _mask(current) or not _ink_support(current):
            self.broken = True
        if self.broken:
            return PaneState(name, reason="continuity unavailable",
                             scroll_history=self.scroll)
        if self.previous is None:
            self.anchor = self.previous = current.copy()
            self.stationary_at, self.stable_frames = at, 1
            return PaneState(name, reason="first observation")
        self.previous = current.copy()
        reason = "unverified motion"
        if motion is None:
            self.broken = True
        elif motion:
            direction = 1 if motion > 0 else -1
            self.stationary_at = at
            self.stable_frames = 1
            if self.direction not in (0, direction):
                self.broken = True
                reason = "ambiguous direction"
            else:
                self.direction = direction
                self.steps += 1
                self.travel += motion
                # Existing temporal qualification requires three distinct
                # moving steps and >=6 pixels. A single shift is never proof.
                self.scroll |= self.steps >= 3 and abs(self.travel) >= 6
                reason = "sustained movement" if self.scroll else "single/short movement"
        else:
            self.stable_frames += 1
            reason = "stationary"
        stable = max(0., at-self.stationary_at) if motion == 0 else 0.
        if self.broken:
            self.head_sequence = self.head_at = self.head_kind = None
            self.head_direction = 0
        if candidate is not None and candidate.head is not None:
            # A head-like suffix is retained separately, but never promoted
            # to a true head or song identity by a single whitespace cue.
            self.head_sequence, self.head_at = sequence, at
            self.head_kind = "loop_candidate" if candidate.loop else "head_candidate"
            self.head_direction = self.direction
        result, glyph = "unknown", None
        if not self.broken and self.scroll:
            result, reason = "scroll_confirmed", "retained movement history"
        elif (not self.broken and not self.steps and self.stable_frames >= 3
              and stable >= .60-1e-9 and _complete(self.anchor)
              and _complete(current)
              and np.max(np.abs(current.astype(np.int16)-self.anchor.astype(np.int16))) <= 3):
            result, reason, glyph = "fixed_candidate", "supported complete stable glyphs", _glyph(current)
        return PaneState(name, result, reason, motion, self.stable_frames if not self.broken else 0,
                         stable if not self.broken else 0., self.steps, self.travel, self.scroll,
                         self.head_sequence, self.head_at, self.head_direction, self.head_kind,
                         not self.broken and self.head_sequence is not None, glyph)


class PaneEvidence:
    """Per-epoch evidence. No default head search, no global phase alignment.

    Pass the existing trace when available, avoiding duplicate movement
    search. Opt-in candidate search is gated by an internal gap and nonzero
    motion, once per valid frame, and is diagnostic only.
    """
    def __init__(self, *, measure_candidates=False):
        self.measure_candidates = measure_candidates
        self.reset()

    def reset(self):
        self._history = tuple(_History() for _ in NAMES)
        self._last = None
        self._broken = False

    def observe(self, masks, *, generation, sequence, at, trace=None):
        def invalid(status):
            self._broken = True
            return PaneSnapshot(generation, sequence, at, tuple(
                PaneState(n, reason=status, scroll_history=h.scroll)
                for n, h in zip(NAMES, self._history)), status)
        if (generation is None or type(sequence) is not int
                or not isinstance(at, (int, float)) or not isfinite(at)
                or not isinstance(masks, (tuple, list)) or len(masks) != 3):
            return invalid("invalid acquisition")
        if self._last is not None:
            last = self._last
            if (generation != last.generation or sequence < last.sequence
                    or (sequence == last.sequence and at != last.at)
                    or (sequence > last.sequence and at <= last.at)):
                return invalid("acquisition changed")
            if self._broken:
                return invalid("continuity unavailable")
            if sequence == last.sequence:
                # Cached observations don't accrue stability or supply
                # positive new observations to an operation.
                return PaneSnapshot(generation, sequence, at, last.panes, "cached")
            if at-last.at > MAX_GAP:
                return invalid("acquisition gap")
        if self._broken:
            return invalid("continuity unavailable")
        panes = []
        for i, (name, h, mask) in enumerate(zip(NAMES, self._history, masks)):
            candidate, motion = None, None
            if h.previous is not None and _mask(mask) and not h.broken:
                if trace is not None and len(trace.panes) == 3:
                    p = trace.panes[i]
                    motion = p.motion if p.latest_positive else None
                    if len(trace.candidates) == 3:
                        candidate = trace.candidates[i]
                elif h.previous.shape == mask.shape:
                    motion = translation(h.previous, mask)
                # Candidate searches are relatively expensive, and must
                # never run on every unchanged or unverified frame. Use the
                # existing helper on this pane alone.
                if (self.measure_candidates and motion != 0
                        and (candidate is None or candidate.head is None)
                        and h.anchor.shape == mask.shape
                        and any(hi-lo >= max(25, round(.055*mask.shape[1]))
                                for lo, hi in internal_gaps(mask))):
                    from tools.select_collection_marquee import PaneCandidate, loop_witness, head_candidate, HeadWitness
                    loop = loop_witness(h.anchor, mask)
                    head = (HeadWitness(loop.gap_start, loop.gap_end, loop.head.start, 0,
                                        loop.head.width, loop.head.correlation, loop.head.relative_error)
                            if loop else head_candidate(h.anchor, mask))
                    candidate = PaneCandidate(loop, head)
            panes.append(h.observe(name, mask, at, sequence, candidate, motion))
        self._last = PaneSnapshot(generation, sequence, at, tuple(panes))
        return self._last


def _fixed_difference(before, after):
    a, b = before.glyph, after.glyph
    if a is None or b is None or a.shape[0] != b.shape[0]:
        return "unknown", "incomplete glyphs"
    n = min(a.shape[1], b.shape[1])
    if n < 13:
        return "unknown", "insufficient glyph width"
    # Similar / identical glyphs should survive an offset of a complete
    # pane. A common prefix or substantial overlap is unknown, not changed.
    from tools.select_collection_capture import _similar_text_position, _shared_title_extent
    if a.shape == b.shape and _similar_text_position(a, b):
        return "same", "complete glyphs match"
    if _shared_title_extent(a, b):
        return "unknown", "shared text extent or insufficient support"
    a, b = (np.pad(x, ((0, 0), (0, max(a.shape[1], b.shape[1])-x.shape[1])))
            for x in (a, b))
    delta = np.abs(a-b)
    if (delta.sum() >= .42*int(a.sum()+b.sum())
            and np.count_nonzero(delta > 50) >= 22):
        return "different", "complete supported glyphs differ"
    return "unknown", "difference below independent-evidence threshold"


def compare_panes(before, after, *, max_age=None):
    """Compare only same-type panes from the operation's two valid epochs.

    max_age is optional caller-owned evidence lifetime, not a new timeout.
    No count of votes is returned: the two titles may be the same string.
    """
    if (before is None or after is None or before.status != "fresh" or after.status != "fresh"
            or before.generation != after.generation
            or after.sequence <= before.sequence or after.at <= before.at
            or (max_age is not None and after.at-before.at > max_age)):
        return PaneComparison(tuple(PaneDifference(n) for n in NAMES), "stale or incompatible acquisition")
    result = []
    for a, b in zip(before.panes, after.panes):
        polarity = "unknown"
        if a.state != "unknown" and b.state != "unknown":
            polarity = ("fixed_to_scroll" if a.state == "fixed_candidate" and b.state == "scroll_confirmed"
                        else "scroll_to_fixed" if a.state == "scroll_confirmed" and b.state == "fixed_candidate"
                        else "unchanged")
        glyph, reason = ("unknown", "non-fixed pane")
        if a.state == b.state == "fixed_candidate":
            glyph, reason = _fixed_difference(a, b)
        result.append(PaneDifference(a.name, polarity, glyph, reason))
    return PaneComparison(tuple(result))
