"""Pinned F8 selection evidence, separate from traversal and duplicate rules.

Only one narrowly corroborated kind of motion can delay the original explicit
start. No moving observation can authorize a save, and there is no re-arming.
"""
from __future__ import annotations

from math import isfinite

import numpy as np

from tools import select_collection_capture as cap
from tools.select_collection_route import Point, guard, Halt

START_MOTION_WAIT = 2.8
_NAMES = ("left title", "artist", "right title")


def _same_position(a, b):
    return (a.shape == b.shape and cap._ink(a) and cap._ink(b)
            and np.max(np.abs(a-b)) <= 3)


def _complete(a):
    ys, xs = np.where(a > 20)
    return (len(xs) >= 45 and np.ptp(xs) >= 12 and np.ptp(ys) >= 5
            and xs.min() >= 2 and xs.max() < a.shape[1]-22)


def _unique_clipped_shift(a, b):
    """Strong positional evidence, never an identity by itself.

    Compare the full overlap, not a best substring. At least one pane must
    actually touch a crop edge, and the overlap must preserve most of the
    visible strokes across a broad span. Ambiguous repeated patterns fail.
    """
    if a.shape != b.shape or not cap._ink(a) or not cap._ink(b):
        return False
    if not (cap._clipped_edges(a) or cap._clipped_edges(b)):
        return False
    width = a.shape[1]
    matches = 0
    energy_a, energy_b = int(a.sum()), int(b.sum())
    for dx in range(1, min(96, width//4)+1):
        for x, y in ((a[:, dx:], b[:, :-dx]), (a[:, :-dx], b[:, dx:])):
            if np.max(np.abs(x-y)) > 3:
                continue
            _, xs = np.where(x > 20)
            if (len(xs) < 45 or np.ptp(xs) < width*.35
                    or int(x.sum()) < .70*energy_a or int(y.sum()) < .70*energy_b):
                continue
            matches += 1
            if matches > 1:
                return False
    return matches == 1


def _raw_stationary_support(reference, current):
    # A shared jacket alone never permits waiting: this is only one of
    # several independent guards used in addition to both title panes.
    a, b = reference.parts, current.parts
    if a is None or b is None:
        return ["raw image evidence unavailable"]
    reasons = []
    try:
        if (cap.crop_digest(a) != reference.sig.exact_key
                or cap.crop_digest(b) != current.sig.exact_key):
            return ["stale image signature"]
        center = a["jacket"].crop(cap._RECAPTURE_CENTER)
        if center.tobytes() != b["jacket"].crop(cap._RECAPTURE_CENTER).tobytes():
            reasons.append("jacket center/BEST image changed")
        if np.std(np.asarray(center.convert("L"))) < 12:
            reasons.append("jacket center evidence insufficient")
        if a["difficulty"].tobytes() != b["difficulty"].tobytes():
            reasons.append("difficulty badge image changed")
        for slot in cap.SLOTS:
            for place in ("tens", "ones"):
                if not np.array_equal(cap.digit_crop(a["levels"], slot, place),
                                      cap.digit_crop(b["levels"], slot, place)):
                    reasons.append("level digit image changed")
        return list(dict.fromkeys(reasons))
    except (KeyError, TypeError, ValueError, AttributeError):
        return ["raw image evidence unavailable"]


def _difference_details(a, b):
    """Separate failed old signature comparisons into named evidence."""
    result = []
    if a.exact_key == b.exact_key:
        return result
    for name, x, y in zip(_NAMES, a.titles, b.titles):
        if not cap._similar_text_position(x, y):
            result.append(name + (" motion" if cap._matching_text_shift(x, y) else " mismatch"))
    if cap.mae(a.jacket, b.jacket) > 6:
        result.append("jacket image mismatch")
    delta = np.abs(a.level-b.level)
    if delta.mean() > 9 or np.count_nonzero(delta > 80) >= 6:
        result.append("difficulty digit image mismatch")
    if cap.mae(a.label, b.label) > 10:
        result.append("difficulty badge image mismatch")
    columns = np.array_split(np.abs(a.levels-b.levels), 4, axis=1)
    if max(c.mean() for c in columns) > 12:
        result.append("level panel image mismatch")
    return result


class InitialSelection:
    def __init__(self, observation, sample):
        self.reference = observation
        self.point = Point.from_observation(observation)
        self.generation = sample.generation
        self.size = sample.image.size
        self.seq, self.at = sample.sequence, sample.at
        self.deadline = None
        self.wait_detail = ""

    def check_deadline(self, now):
        guard(self.deadline is None or now <= self.deadline,
              "initial title motion/position timeout; explicit restart required")

    def poll(self, sample, generation, now, *, unconfirmed):
        self.check_deadline(now)
        if generation is not None:
            guard(generation == self.generation, "capture generation changed during arm")
        # A fallback readback is not evidence; interleaving is allowed but
        # it must not extend the last verified acquisition's deadline.
        if sample is not None and not unconfirmed:
            guard(sample.generation == self.generation, "capture generation changed during arm")
            guard(sample.image.size == self.size, "input dimensions changed during arm")
            guard(type(sample.sequence) is int and isinstance(sample.at, (int, float))
                  and isfinite(sample.at), "invalid acquisition identity/time during arm")
            guard(0 <= now-sample.at <= .35, "stale capture during arm")
            guard(sample.sequence >= self.seq
                  and (sample.at == self.at if sample.sequence == self.seq else sample.at > self.at),
                  "capture sequence/time regressed during arm")
            self.seq, self.at = sample.sequence, sample.at
        guard(now-self.at <= 1.2,
              "initial capture stalled or sender notification unavailable; explicit restart required")

    def observe(self, ob, now, *, log):
        """True = original stationary reference still usable; False = wait."""
        a, b = self.reference, ob
        guard(b.kind == "song" and b.sig is not None, "song screen unavailable during arm")
        guard(a.geometry == b.geometry, "input geometry changed during arm")
        guard(a.slot == b.slot, "selected slot changed during arm")
        guard(a.levels == b.levels, "level list changed during arm")
        if self.deadline is None and a.sig.exact_key == b.sig.exact_key:
            return True

        ordinary = self.point.unchanged(ob)
        details = _difference_details(a.sig, b.sig)
        # Normal stationary starts retain the existing visual criterion.
        # However, even on the ordinary path a measured shift is a reason
        # not to save. A strict shifted match detects moves exposing one
        # blank edge that the general two-edge marquee comparator rejects.
        motion = any("motion" in text for text in details)
        raw_a = cap._collection_text_masks(a.parts, clipped_status=False) if a.parts else None
        raw_b = cap._collection_text_masks(b.parts, clipped_status=False) if b.parts else None
        same = tuple(_same_position(x, y) for x, y in zip(raw_a, raw_b)) if raw_a and raw_b else ()
        shifted = ()
        if same:
            shifted = tuple(i for i in (0, 2) if not same[i] and
                            _unique_clipped_shift(raw_a[i], raw_b[i]))
        if self.deadline is None and ordinary and not (motion or shifted):
            return True

        support_failures = _raw_stationary_support(a, b)
        if not (same and same[1] and _complete(raw_a[1]) and _complete(raw_b[1])):
            support_failures.append("artist position/ink not established")
        supported = not support_failures
        stationary_titles = [i for i in (0, 2) if same and same[i]
                             and _complete(raw_a[i]) and _complete(raw_b[i])]
        # The original position must be fully re-established after waiting,
        # and Walk will still require its normal new-frame stability window.
        if (self.deadline is not None and supported and stationary_titles and all(same)):
            return True
        if (supported and len(shifted) == 1 and stationary_titles
                and shifted[0] not in stationary_titles):
            if self.deadline is None:
                self.deadline = now + START_MOTION_WAIT
                self.wait_detail = _NAMES[shifted[0]]
                log("[WAIT] initial title motion; waiting for pinned position (" + self.wait_detail + ")")
            self.check_deadline(now)
            return False
        # Neither a shifted fragment, approximate art, nor old approval
        # establishes the selected song. Do not re-arm or adopt new imagery.
        if shifted:
            details.extend(_NAMES[i] + " motion" for i in shifted)
            if not stationary_titles:
                details.append("no complete stationary title pane")
        details.extend(support_failures)
        if self.deadline is not None and not details:
            details.append("pinned position evidence lost")
        raise Halt("initial selection changed: " +
                   ("; ".join(dict.fromkeys(details)) or "independent image evidence unavailable"))
