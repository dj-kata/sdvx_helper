"""Right-list artwork displacement evidence, independent of chart identity.

No input, capture, persistence or route authorization. The caller supplies
retained, structurally valid source rows and one fresh observation at a time.
"""
from dataclasses import dataclass

import numpy as np

from tools import select_collection_capture as cap


def _usable(row):
    if not isinstance(row, cap.RowEvidence):
        return False
    a = row.thumbnail
    return (a.shape == (16, 24, 3) and np.isfinite(a).all()
            and np.std(a.mean(axis=2)) >= 12)


def compare_jackets(source, current, *, tracked=False, text_result=None,
                     include_text=True, matching_text_only=False):
    """Keep absent, ambiguous and independently distinct artwork separate."""
    source_ok, current_ok = _usable(source), _usable(current)
    if not (source_ok and current_ok):
        missing = "source" if not source_ok else "current"
        return dict(art_state="missing", art=None, mae=None, correlation=None,
                    text=text_result if text_result is not None else "unverified",
                    text_checked=text_result is not None, missing=missing)
    # RowEvidence normally carries int16; avoid uint8 subtraction overflow
    # for other callers. The thresholds are the existing same_art and
    # independent artwork-contradiction thresholds, not new calibrations.
    a = source.thumbnail.astype(np.float64)
    b = current.thumbnail.astype(np.float64)
    error, correlation = cap.mae(a, b), cap._thumbnail_correlation(a, b)
    match = error <= 8 and correlation >= .94
    distinct = error >= 18 and correlation <= .88
    info = {}
    text = text_result
    if text is None and include_text and (match or not matching_text_only):
        # Existing routing already compares four pairs. Reuse its results
        # rather than repeating a costly marquee alignment. New artwork
        # matches need a fixed-position title contradiction check, not a
        # second, unconstrained title-shift search.
        text = source.compare_row(
            current, tracked=tracked and error <= 10 and correlation >= .94,
            details=info)
    return dict(art_state="match" if match else "distinct" if distinct else "ambiguous",
                art=match, mae=error, correlation=correlation, text=text,
                text_checked=text is not None,
                text_match=info.get("text"), clipped=info.get("clipped"))


@dataclass(frozen=True)
class JacketAssessment:
    outcome: str
    distinct: bool
    pairs: dict
    source_pairs: dict
    hypotheses: dict
    reason: str

    def as_dict(self):
        return dict(outcome=self.outcome, distinct=self.distinct, pairs=self.pairs,
                    source_pairs=self.source_pairs, hypotheses=self.hypotheses,
                    reason=self.reason)


def evaluate_rows(source_rows, current_rows, *, text_results=None, include_text=False):
    """One-frame 0/1/2-row hypotheses. Keys: above, selected, below, two_below."""
    s, c = source_rows.get, current_rows.get
    mappings = {
        "selected": ("selected", "selected"),
        "same_below": ("below", "below"),
        "same_above": ("above", "above"),
        "same_two_below": ("two_below", "two_below"),
        "above": ("selected", "above"),
        "expected": ("below", "selected"),
        "below": ("two_below", "below"),
        "skip_above": ("below", "above"),
        "two_below": ("two_below", "selected"),
    }
    # Strong artwork evidence uses no title-shift search of its own. The
    # routing caller can pass existing tracked comparisons; other matches
    # receive a strict untracked comparison. All-pair diagnostics are opt-in.
    known = text_results or {}
    pairs = {name: compare_jackets(s(src), c(dst), text_result=known.get(name),
                                   matching_text_only=not include_text)
             for name, (src, dst) in mappings.items()}
    source_pairs = {name: compare_jackets(s(a), s(b), include_text=False)
                    for name, a, b in (
                        ("AB", "selected", "below"), ("AC", "selected", "two_below"),
                        ("BC", "below", "two_below"))}
    distinct = all(p["art_state"] == "distinct" for p in source_pairs.values())
    # U/C are optional only if structurally absent from either zero-layout
    # frame. When present but changed they are counterevidence, not ignored.
    same = ["selected", "same_below"]
    same += [key for key in ("same_above", "same_two_below")
             if pairs[key]["art_state"] != "missing"]
    hypotheses = {
        "zero": tuple(same),
        "one": ("above", "expected", "below"),
        "two": ("skip_above", "two_below"),
    }
    def evaluate(keys):
        states = [pairs[key]["art_state"] for key in keys]
        return ("rejected" if "distinct" in states else
                "matched" if all(x == "match" for x in states) else "unverified")
    hypotheses = {name: dict(pairs=keys, state=evaluate(keys))
                  for name, keys in hypotheses.items()}
    zero, one, two = (hypotheses[k]["state"] for k in ("zero", "one", "two"))
    if two == "matched" and (distinct or zero == one == "rejected"):
        outcome, reason = "skip_or_competing", "same-frame two-row match"
    elif not distinct:
        outcome, reason = "fallback", "source A/B/C not pairwise independently distinct"
    elif one == "matched" and zero == two == "rejected":
        outcome, reason = "one_row", "three matching pairs; competing layouts contradicted"
    elif zero == "matched" and one == two == "rejected":
        outcome, reason = "source_echo", "retained source layout; competing layouts contradicted"
    elif sum(x == "matched" for x in (zero, one, two)) > 1:
        outcome, reason = "skip_or_competing", "competing matched layouts"
    else:
        outcome, reason = "unknown", "incomplete or inconsistent same-frame evidence"
    return JacketAssessment(outcome, distinct, pairs, source_pairs, hypotheses, reason)


def observation_rows(ob):
    """Rows from a Point or Observation; no geometry assumptions here."""
    return {
        "selected": getattr(getattr(ob, "sig", None), "row", None),
        "above": getattr(ob, "adjacent_above", None),
        "below": getattr(ob, "adjacent_below", None),
        "two_below": getattr(ob, "adjacent_two_below", None),
    }


def assess_jackets(source, current, *, text_results=None, include_text=False):
    return evaluate_rows(observation_rows(source), observation_rows(current),
                         text_results=text_results, include_text=include_text)
