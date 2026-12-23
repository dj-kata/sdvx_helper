"""Opt-in, per-slot select decisions. No calibrated values ship with the app."""

from dataclasses import dataclass
from pathlib import Path

from src.select_addon import read, require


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


def limits_for(rule):
    """Validate a maintainer's independent test report, not a registration rate."""
    report = rule["evaluation"]
    require(report["independent"] is True, "independent captures required")
    tested, errors, held = (report[k] for k in ("tested", "wrong", "held"))
    require(
        all(type(n) is int for n in (tested, errors, held))
        and 0 <= held < tested
        and errors == 0,
        "invalid evaluation",
    )
    limits = Limits(**rule["limits"])
    for value, low, high in (
        (limits.max_distance, 0, 255),
        (limits.min_gap, 1, 256),
        (limits.min_tab_margin, 1, None),
    ):
        require(
            type(value) is int and value >= low and (high is None or value <= high),
            "invalid limit",
        )
    return limits


class Hybrid:
    def __init__(self, index, path):
        self.charts = index.charts
        self.limits = {}
        self.coverage = {}
        for slot, total in index.totals.items():
            normal = len(index.slots.get(slot, {}))
            self.coverage[slot] = {
                "normal": normal,
                "verified_exception": 0,
                "missing": total - normal,
            }
        if not path or not index.condition:
            return
        try:
            config = read(Path(path))
            expected = {**index.header, "condition": index.condition}
            require(all(config[k] == v for k, v in expected.items()), "stale approval")
            rules = config["slots"]
            require(isinstance(rules, dict), "invalid slots")
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return
        groups = {name: g for name, g, _ in index.groups}
        for slot, rule in rules.items():
            if slot not in self.coverage:
                continue
            try:
                limits = limits_for(rule)
                verified = rule["verified_exceptions"]
                require(isinstance(verified, dict), "invalid exceptions")
                for key, name in verified.items():
                    chart = index.charts[key]
                    group = groups[name]
                    require(
                        chart["slot"] == slot
                        and key not in index.slots.get(slot, {})
                        and chart["song"] in group["songs"]
                        and not group["incomplete"],
                        "unverified exception",
                    )
                require(type(rule["enabled"]) is bool, "invalid enable flag")
                counts = self.coverage[slot]
                counts["verified_exception"] = len(verified)
                counts["missing"] -= len(verified)
                if rule["enabled"] is True and not counts["missing"]:
                    self.limits[slot] = limits
            except (ValueError, TypeError, KeyError):
                continue

    def decide(self, record, title):
        if record["exceptions"]:
            return hold("title_required")
        slot = record["slot"]
        limits = self.limits.get(slot)
        if limits is None:
            return Decision(title, "legacy_unswitched")
        if record["tab_margin"] < limits.min_tab_margin:
            return hold("uncertain_slot")
        old = record["legacy"]["accepted_key"]
        if title and old not in self.charts:
            # Never turn a phantom APPEND hash into an EXH via legacy normalization.
            return hold("invalid_legacy_chart")
        best = record["shadow"]
        if best["distance"] is None or best["distance"] > limits.max_distance:
            return hold("no_close_match")
        if best["gap"] is None or best["gap"] < limits.min_gap:
            return hold("ambiguous")
        if old and old != best["key"]:
            return hold("disagreement")
        return Decision(
            self.charts[best["key"]]["title"], "agreement" if old else "new_only"
        )
