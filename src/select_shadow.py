"""Select comparison and optional hybrid arbitration."""

import json
import logging
import os
from collections import Counter, defaultdict
from copy import copy
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns

from src.funcs import calc_chart_id
from src.select_addon import (
    catalog, exception_applies, exception_errors, parse, require, validate,
)
from src.select_ahash16 import ALGORITHM, select_hash
from src.select_hybrid import Decision, Hybrid, evaluate, rank

# Comparison diagnostic only; not the priority gap or exception radius.
CLOSE_GAP = 4


class Shadow:
    def __init__(self, master, titles, path, condition):
        payload = path if isinstance(path, bytes) else path.read_bytes()
        self.origin = "embedded" if isinstance(path, bytes) else "external"
        self.source_path = None if isinstance(path, bytes) else path
        data = parse(payload)
        self.header = {
            "master": master,
            "screen": "select",
            "algorithm": ALGORITHM,
            "version": "1",
        }
        charts = catalog(titles)
        validate(data, self.header, charts)
        self.header["addon_sha256"] = sha256(payload).hexdigest()
        groups = data["exceptions"]
        require(not exception_errors("select", groups), "conflicting exceptions")
        self.charts = charts
        self.hybrid = None
        self.condition = condition
        self.totals = Counter(chart["slot"] for chart in charts.values())
        self.slots = defaultdict(dict)
        self.groups = []
        owners = {}
        for key, value in data["normal"].items():
            chart = charts[key]
            require(
                owners.setdefault(value, chart["song"]) == chart["song"],
                "ambiguous normal",
            )
            self.slots[chart["slot"]][key] = int(value, 16)
        for name, group in groups.items():
            require(
                owners.keys().isdisjoint(group["samples"]), "exception used as normal"
            )
            if not exception_applies(group, condition):
                continue
            self.groups.append((name, group, [int(h, 16) for h in group["samples"]]))
        self.configure_log()

    def configure_log(self):
        self.log = (
            Path("log/select_shadow.jsonl")
            if os.getenv("SDVXH_SELECT_LOG") == "1"
            else None
        )
        self.last = None
        self.last_error = None
        self._logged = None

    def compare(self, image, diff, margin, title, legacy_scores, legacy_ns, *, priority=False):
        slot = diff.to_db_key()
        candidates = self.slots.get(slot, {})
        start = perf_counter_ns()
        value = select_hash(image)
        result = evaluate(self, value, slot, margin)
        exceptions = result.pop("exceptions")
        shadow_ns = perf_counter_ns() - start
        reasons = []
        if not value:
            reasons.append("flat")
        if not margin:
            reasons.append("uncertain_slot")
        if len(candidates) < self.totals[slot]:
            reasons.append("incomplete")
        if not candidates:
            reasons.append("unregistered")
        elif len(candidates) == 1:
            reasons.append("single")
        if result["tie"]:
            reasons.append("tie")
        elif result["gap"] is not None and result["gap"] <= CLOSE_GAP:
            reasons.append("close")
        for match in exceptions:
            reasons.append(match["kind"])
            if match["incomplete"]:
                reasons.append("incomplete_group")
        legacy = rank([(int(d), name) for d, name in legacy_scores])
        legacy["key"] = calc_chart_id(legacy["key"], diff)
        legacy["leaders"] = [calc_chart_id(t, diff) for t in legacy["leaders"]]
        legacy_key = calc_chart_id(title, diff)
        legacy.update(
            accepted_key=legacy_key,
            candidate_registered=legacy["key"] in candidates if legacy["key"] else None,
            registered=legacy_key in candidates if legacy_key else None,
        )
        record = {
            **self.header,
            "slot": slot,
            "tab_margin": margin,
            "level": None,
            "level_source": "unavailable",
            "slot_source": "tab_sum" if margin else "tab_tie",
            "condition": self.condition,
            "registered": len(candidates),
            "total": self.totals[slot],
            "legacy": legacy,
            "legacy_reason": "match"
            if title
            else ("threshold" if legacy_scores else "empty"),
            "shadow": result,
            "exceptions": exceptions,
            "reasons": reasons or ["rank_only"],
        }
        decision = Decision(title, "legacy")
        if priority:
            key = result["selected_key"]
            chosen = self.charts[key]["song"] if key else None
            decision = Decision(chosen, result["reason"], not key)
            record.update(legacy=None, legacy_reason="not_run")
        elif self.hybrid is not None:
            decision = Decision(title, "legacy_unswitched")
        record.update(
            mode="hybrid" if self.hybrid else "shadow",
            decision=decision.reason, held=decision.held, switched=priority,
            selected_key=result["selected_key"] if priority else legacy_key,
            approval=self.hybrid.status if self.hybrid else None,
            coverage=self.hybrid.coverage.get(slot) if self.hybrid else None,
        )
        self.last = {**record, "legacy_ns": legacy_ns, "shadow_ns": shadow_ns}
        if self.log and record != self._logged:
            try:
                with self.log.open("a", encoding="utf8") as stream:
                    stream.write(json.dumps(self.last, ensure_ascii=False) + "\n")
                self._logged = record
            except Exception as exc:  # diagnostics cannot alter decisions
                self.last_error = type(exc).__name__
                return decision
        self.last_error = None
        return decision


def load_shadow(payload, titles, previous, *, embedded=None, approval=None):
    """Consume #102's checked inner bytes/object. Never decode a distribution ZIP here."""
    external = "SDVXH_SELECT_ADDON" in os.environ
    mode = os.getenv("SDVXH_SELECT_MODE")
    automatic = mode is None
    if automatic:
        if external or embedded is None or approval is None:
            return None
        mode = "hybrid"
    if mode not in ("shadow", "hybrid"):
        return None
    master = sha256(payload).hexdigest()
    condition = os.getenv("SDVXH_SELECT_CONDITION", "jp" if not external and mode == "hybrid" else "")
    path = Path(os.environ["SDVXH_SELECT_ADDON"]) if external else embedded
    log = logging.getLogger("src.songinfo")
    try:
        index = Shadow(master, titles, path, condition)
    except Exception as exc:  # noqa: BLE001 - isolate optional data from master reload
        log.warning("select shadow: addon unavailable (%s, %s)",
                    "external" if external else "embedded", type(exc).__name__)
        if (
            previous and external and previous.source_path == path
            and previous.header["master"] == master
            and previous.condition == condition
        ):
            if mode == "shadow" and previous.hybrid is None:
                previous.configure_log()
                return previous
            index = copy(previous)
            index.configure_log()
        else:
            return None
    index.hybrid = None
    if mode == "hybrid":
        # Do not inherit an old or external approval when only the envelope changes.
        index.hybrid = (Hybrid(index, os.getenv("SDVXH_SELECT_APPROVAL")) if external
                        else Hybrid(index, None, approval=approval))
        log.info("select priority %s: %s; eligible slots=%s", index.origin,
                 index.hybrid.status, sorted(index.hybrid.limits))
        if not external and not index.hybrid.limits:
            if automatic:
                return None  # invalid approval: legacy, not implicit shadow
            index.hybrid = None  # preserve #102's inactive embedded snapshot contract
    return index
