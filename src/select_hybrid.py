"""Versioned, slot-local select arbitration, independent of legacy search."""
from dataclasses import asdict, dataclass
from heapq import nsmallest
from pathlib import Path

from src import select_addon
from src.select_addon import SLOTS, read, require, valid_hash


@dataclass(frozen=True)
class Decision:
    title: str | None
    reason: str
    held: bool = False


def hold(reason):
    return Decision(None, reason, True)


@dataclass(frozen=True)
class Limits:
    max_distance: int
    min_gap: int
    min_tab_margin: int


DEFAULT = Limits(8, 8, 10000)
# Transitional adapter: main prior to #102 has no shared exception policy.
RADIUS = getattr(select_addon, "EXCEPTION_RADIUS", 16)
within_exception = getattr(select_addon, "within_exception", lambda distance: distance <= RADIUS)
exception_applies = getattr(
    select_addon, "exception_applies",
    lambda group, condition: not condition or condition == "all" or group["condition"] in ("all", condition),
)
VERSION = "select-priority-v1"


def candidate(index, report_sha, counts):
    return {
        **index.header, "approval_version": 1, "logic": VERSION, "state": "candidate",
        "condition": "jp", "source": "spout", "exception_radius": RADIUS,
        "report_sha256": report_sha,
        "slots": {slot: {"enabled": True, "limits": asdict(DEFAULT),
                         "evaluation": counts[slot]} for slot in SLOTS},
    }


def validate_approval(index, config):
    """Checks provenance bindings and counts, not human review or a signature."""
    require(index.condition == "jp", "wrong condition")
    require(isinstance(config, dict) and config.get("state") == "approved", "not approved")
    require(valid_hash(index.header["master"]) and valid_hash(index.header["addon_sha256"]),
            "invalid data identity")
    header = {**index.header, "approval_version": 1, "logic": VERSION, "state": "approved",
              "condition": "jp", "source": "spout", "exception_radius": RADIUS}
    require(isinstance(config, dict) and set(config) == set(header) | {"slots", "report_sha256"}
            and all(type(config[k]) is type(v) and config[k] == v for k, v in header.items())
            and valid_hash(config["report_sha256"]), "stale approval")
    rules = config["slots"]
    require(isinstance(rules, dict) and rules.keys() == SLOTS.keys(), "invalid slots")
    enabled = {}
    for slot, rule in rules.items():
        require(isinstance(rule, dict) and set(rule) == {"enabled", "limits", "evaluation"}
                and type(rule["enabled"]) is bool, "invalid rule")
        limits = rule["limits"]
        require(limits == asdict(DEFAULT) and all(type(x) is int for x in limits.values()),
                "unreviewed limits")
        e = rule["evaluation"]
        require(isinstance(e, dict)
                and set(e) == {"tested", "distinct", "correct", "wrong", "held",
                               "unknown_wrong", "exception_wrong"}
                and all(type(n) is int and 0 <= n <= 2**31 - 1 for n in e.values())
                and e["distinct"] <= e["tested"]
                and e["tested"] == e["correct"] + e["wrong"] + e["held"], "bad counts")
        if rule["enabled"]:
            require(50 <= e["distinct"] <= len(index.slots.get(slot, {}))
                    and e["wrong"] == e["unknown_wrong"] == e["exception_wrong"] == 0
                    and e["correct"] * 100 >= e["tested"] * 99, "unqualified slot")
            enabled[slot] = DEFAULT
    require(enabled, "no approved slot")
    return enabled


def exception_hold(matches):
    return hold("title_required") if matches else None


def arbitrate(index, slot, margin, result, exceptions):
    """Only run on a preselected priority frame; never fall back from here."""
    if exceptions:
        return exception_hold(exceptions)
    if slot not in SLOTS or type(margin) is not int or margin < DEFAULT.min_tab_margin:
        return hold("uncertain_slot")
    key = result["key"]
    chart = index.charts.get(key)
    if not chart or chart["slot"] != slot or key not in index.slots.get(slot, {}):
        return hold("no_candidate")
    if any(chart["song"] in group["songs"] for _, group, _ in index.groups):
        return hold("title_required")
    if result["distance"] is None or result["distance"] > DEFAULT.max_distance:
        return hold("no_close_match")
    if result["gap"] is None or result["gap"] < DEFAULT.min_gap:
        return hold("ambiguous")
    return Decision(chart["song"], "adopt")


def rank(scores):
    """One entry per chart. Preserve insertion order for legacy ties."""
    best = nsmallest(2, scores, key=lambda item: item[0])
    distance, key = best[0] if best else (None, None)
    gap = best[1][0] - distance if len(best) == 2 else None
    return {
        "key": key,
        "distance": distance,
        "gap": gap,
        "tie": gap == 0,
        "count": len(scores),
        "leaders": [k for d, k in scores if d == distance],
    }


def evaluate(index, value, slot, margin, *, exclude_song=None):
    """Offline and live callers share ranking, exception checks and arbitration."""

    valid = type(value) is int and 0 < value < 1 << 256
    exceptions = []
    if valid:
        for name, group, samples in index.groups:
            distance = min((value ^ ref).bit_count() for ref in samples)
            if within_exception(distance):
                exceptions.append(dict(group=name, distance=distance,
                                       **{k: group[k] for k in ("kind", "condition", "songs", "incomplete")}))
    result = rank([((value ^ ref).bit_count(), key)
                   for key, ref in index.slots.get(slot, {}).items()
                   if exclude_song is None or index.charts[key]["song"] != exclude_song]
                  if valid else [])
    decision = arbitrate(index, slot, margin, result, exceptions)
    return {**result, "exceptions": exceptions,
            "exception": exceptions[0]["group"] if exceptions else None,
            "reason": decision.reason, "selected_key": None if decision.held else result["key"]}


class Hybrid:
    def __init__(self, index, path, *, approval=None):
        self.limits = {}
        self.coverage = {}
        for slot, total in index.totals.items():
            normal = len(index.slots.get(slot, {}))
            self.coverage[slot] = {"normal": normal, "verified_exception": 0, "missing": total - normal}
        self.status = "absent"
        if path or approval is not None:
            try:
                data = read(Path(path)) if path else approval
                self.limits = validate_approval(index, data)
                self.status = "validated"
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
                # Don't print the external path or any content from untrusted inputs.
                self.status = "invalid"
                if isinstance(exc, ValueError) and str(exc) in {
                        "not approved", "wrong condition", "stale approval", "invalid slots",
                        "invalid rule", "unreviewed limits", "bad counts", "unqualified slot",
                        "no approved slot", "invalid data identity"}:
                    self.status = str(exc)

    def use_priority(self, source_ok, slot, margin):
        # Uncertain frames cannot establish that we are in an unapproved slot.
        return bool(self.limits) and source_ok and (
            slot not in SLOTS or type(margin) is not int
            or margin < DEFAULT.min_tab_margin or slot in self.limits
        )
