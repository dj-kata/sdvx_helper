"""Private PR5 catalogue/stage ledger and PR1-compatible assignment helper.

Coverage is evidence-based, not a count of hypotheses or checked boxes. An
optional, explicitly supplied PR1 result is independently verified read-only.
An addon alone establishes normal registrations, not per-chart exceptions.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import json
import re

from src.select_addon import exception_errors, parse, require, validate, valid_hash
from tools.select_propose import MAX_JSON_BYTES, REPO, overlap, read_bytes, safe_path
from tools.select_levels import compatible
from tools.select_register import add_group, scan_capture, manual_conflicts
from tools.select_review_inputs import _registration_safe_root
from tools.select_portal_text import master_artist, portal_search_text


def _same_json(left, right):
    """Do not treat bool and integer JSON fields as equal."""
    options = {"sort_keys": True, "ensure_ascii": False, "allow_nan": False, "separators": (",", ":")}
    return json.dumps(left, **options) == json.dumps(right, **options)


def _normal_conflicts(normal, groups, charts):
    """PR1's blocking (exact) value conflicts, without its near all-pairs scan."""
    reverse = defaultdict(set)
    for key, value in normal.items():
        reverse[value].add(key)
    bad = set()
    for keys in reverse.values():
        if len({charts[k]["song"] for k in keys}) > 1:
            bad.update(keys)
    for group in groups.values():
        for sample in group["samples"]:
            bad.update(reverse.get(sample, ()))
    return bad


def _manual_link_valid(inputs, row, key):
    chart = inputs.charts.get(key)
    if chart is None or row.get("invalid") or row["status"] == "invalid" or not valid_hash(row.get("hash16")):
        return False
    levels = inputs.master["titles"][chart["song"]][3:7]
    right = row.get("right_check") or {}
    return (row.get("slot") == chart["slot"]
            and compatible(row, levels)
            and right.get("matched_slot") in (None, chart["slot"])
            and right.get("matched_level") in (None, chart["level"])
            and right.get("status") != "conflict"
            and not row.get("exception_matches"))


def _decision_files(inputs, exported):
    # A snapshot is explicit, not inferred from an approved UI label.
    require(isinstance(exported, dict), "explicit exported decisions are required")
    rows = {r["source"]: r for r in inputs.rows}
    for source, d in exported.items():
        require(source in rows and isinstance(d, dict), "unknown export source")
        r = rows[source]
        allowed = {"digest", "key", "status", "stable_normal"}
        if d.get("status") == "example" and ("reason" in d or "alias" in d):
            allowed |= {"reason", "alias"}
            require(isinstance(d.get("reason"), str) and d["reason"].strip() and "alias" in d
                    and (d["alias"] is None or isinstance(d["alias"], str)), "invalid sample evidence")
        if r.get("capture_only"):
            allowed |= {"capture_only", "manual", "reason"}
            require(d.get("status") == "approved" and d.get("capture_only") is True
                    and d.get("manual") is True and isinstance(d.get("reason"), str)
                    and d["reason"].strip() and _manual_link_valid(inputs,r,d.get("key")),
                    "manual link is not individually approved")
        require(set(d) <= allowed
                and d["key"] in inputs.charts
                and d["digest"] is not None and d["digest"] == r["digest"],
                "exported decision/source mismatch")
        require(d["status"] in {"approved", "pending", "rejected", "example"},
                "unknown export status")
        if d["status"] == "approved":
            require(d.get("stable_normal") is True
                    and r["status"] != "invalid" and not r.get("invalid")
                    and valid_hash(r.get("hash16")), "invalid normal export")
        else:
            require("stable_normal" not in d or d["stable_normal"] is False,
                    "non-approved export has a normal flag")
    return rows


def _verify_registration(inputs, decisions, exported, registration):
    """Reject stale/current-attempt-only reports or unfinished publication.

    Restrict this verification to an isolated PR1 work directory based on
    precisely this export and the selected baseline addon. New independent
    submissions need a new review input. Never recover or modify PR1 files.
    """
    work = safe_path(registration)
    require(work.is_dir() and not overlap(work, REPO)
            and not overlap(work, inputs.root)
            and not overlap(work, inputs.report)
            and all(not overlap(work, p) for p in getattr(inputs, "protected_paths", ())),
            "unsafe registration work directory")
    snapshots = {}
    def read(path):
        payload = read_bytes(path, 8 * MAX_JSON_BYTES)
        snapshots[path] = sha256(payload).digest()
        return parse(payload)
    for name in ("addon.transaction", "addon.next"):
        path = work / name
        require(not path.exists() and not path.is_symlink(), "unfinished registration")
    demo = work / "DEMO"
    if demo.exists() or demo.is_symlink():
        read_bytes(demo, 1024)
    require(demo.exists() == bool(inputs.synthetic), "demo/real registration mismatch")

    rows = _decision_files(inputs, exported)
    require(_same_json(read(work / "decisions.json"), exported), "registration decisions changed")
    addon = read(work / "addon.json")
    validate(addon, inputs.header, inputs.charts)
    require(not exception_errors("select", addon["exceptions"]), "conflicting registration exceptions")
    require(not _normal_conflicts(addon["normal"], addon["exceptions"], inputs.charts),
            "conflicting registered normal images")
    review = read(work / "review.json")
    require(review["scope"] == "current_attempt" and review["errors"] == []
            and review["conflicts"] == {} and _same_json(review["exceptions"], addon["exceptions"]),
            "unsuccessful or stale registration report")
    history = read(work / "local_approvals.json")
    expected_history = {
        source: {d["digest"]: d["key"]} for source, d in exported.items()
        if d["status"] == "approved"
    }
    require(_same_json(history, expected_history), "registration history is not this isolated export")
    expected_normal = dict(inputs.addon["normal"]) if inputs.addon is not None else {}
    for source, d in exported.items():
        if d["status"] == "approved":
            h = rows[source]["hash16"]
            require(expected_normal.setdefault(d["key"], h) == h, "normal key collision")
    require(addon["normal"] == expected_normal, "registered normal output differs from expected")

    groups = deepcopy(inputs.addon["exceptions"]) if inputs.addon is not None else {}
    local = work / "exceptions.json"
    local_sources = defaultdict(list)
    if local.exists() or local.is_symlink():
        for name, original in read(local).items():
            group = original.copy()
            sources = group.pop("approved_sources")
            require(isinstance(sources, dict) and sources, "invalid local exception sources")
            hashes = set()
            for source, digest in sources.items():
                r = rows[source]
                require(not r.get("capture_only") and digest is not None and r["digest"] == digest
                        and r["status"] != "invalid" and not r.get("invalid")
                        and valid_hash(r.get("hash16")), "invalid exception evidence")
                hashes.add(r["hash16"])
                local_sources[source].append(name)
            group["samples"] = sorted(hashes)
            validate(dict(inputs.header, normal={}, exceptions={name: group}),
                     inputs.header, inputs.charts)
            add_group(groups, name, group)
    require(_same_json(groups, addon["exceptions"]), "registered exceptions differ from expected")

    # PR1's scanner follows links; verify the input tree before reusing its
    # read-only per-capture classifier. PR4 input revalidation already ran.
    _registration_safe_root(inputs.root)
    records = {}
    for capture in review["captures"]:
        source = capture["source"]
        require(source in rows and source not in records, "unknown/duplicate registration source")
        r = rows[source]
        require(capture["digest"] == r["digest"], "registration capture changed")
        d = exported.get(source)
        if r["status"] == "invalid" or r.get("invalid") or r.get("hash16") is None:
            # PR4 can omit its diagnostic hash when any required image is
            # missing. PR1 hashes the jacket alone *before* reading metadata,
            # so use its actual read-only scan for these rows (including errors
            # that precede transition). Never infer PR1's verdict from hash16.
            folder = safe_path(inputs.root / source)
            require(r.get("capture_only") or (folder.is_dir() and r["digest"] is not None),
                    "unreadable registration capture")
            expected = scan_capture(folder, inputs.root)
            require(expected["digest"] == r["digest"]
                    and all((field in capture) == (field in expected)
                            and _same_json(capture.get(field), expected.get(field))
                            for field in ("hash", "error", "missing_titles")),
                    "registration capture exclusion or jacket differs from current input")
            require(source not in local_sources
                    and (d is None or d["status"] != "approved"),
                    "invalid registration capture cannot be approved")
        else:
            require(capture.get("hash") == r["hash16"] and "error" not in capture,
                    "registration jacket hash changed")
        expected_status = "exception" if source in local_sources else d["status"] if d else "pending"
        require(capture["status"] == expected_status
                and capture.get("key") == (d["key"] if d else None)
                and sorted(capture.get("exceptions", [])) == sorted(local_sources.get(source, [])),
                "registration capture verdict changed")
        if r.get("capture_only"):
            require(capture.get("capture_only") is True, "registration manual marker differs")
        records[source] = capture
    # PR1 may omit physically missing or unreadable invalid chart_* entries;
    # every valid source and every actual decision must still be represented.
    require(set(exported) <= records.keys()
            and all(r["source"] in records for r in rows.values()
                    if r.get("digest") is not None
                    or (r["status"] != "invalid" and not r.get("invalid"))),
            "registration capture list incomplete")
    require(not manual_conflicts(list(records.values()), addon["normal"].items(), groups, inputs.charts),
            "manual registration conflict")
    verified_exceptions = set()
    condition = (inputs.identity.get("settings", {}).get("condition")
                 if isinstance(inputs.identity, dict) else None)
    # Identity may be a digest-only record; use the immutable condition field
    # from Inputs when supplied by its loader.
    condition = getattr(inputs, "condition", condition)
    evidence_rows = []
    for source, names in local_sources.items():
        d = exported.get(source)
        r = rows[source]
        # Explicit known chart, not every member or every difficulty of a
        # group. Only measured exact sample for that capture, complete group,
        # applicable region. Unverified/unknown region stays outstanding.
        human = decisions.get(source, {})
        if (d is None or d["status"] != "example" or human.get("status") != "example"
                or human.get("manual") is not True or human.get("recheck")
                or human.get("key") != d["key"]):
            continue
        key = d["key"]
        c = inputs.charts[key]
        right = r.get("right_check") or {}
        if (r.get("slot") != c["slot"] or right.get("status") != "match"
                or right.get("matched_slot") != c["slot"] or right.get("matched_level") != c["level"]):
            continue
        # Detection + hold decision in the existing offline/production logic:
        # an exact observed exception sample is within the fixed radius.
        applicable = set()
        for name in names:
            group = groups[name]
            detected = r["hash16"] in group["samples"]
            applies = group["condition"] == "all" or group["condition"] == condition
            if detected and applies and not group["incomplete"] and c["song"] in group["songs"]:
                applicable.add(name)
        if applicable:
            evidence_rows.append({"key": key, "groups": applicable, "hash16": r["hash16"],
                                  "reasons": [], "exception_matches": []})
    if evidence_rows:
        # Reuse actual exception detection and hold logic rather than relying
        # on group labels. No application startup or mode switch is needed.
        # Batch the detector (which builds the exception Hamming index).
        from tools.select_propose_match import _check_exceptions
        from src.select_hybrid import Hybrid
        _check_exceptions(evidence_rows, addon, condition)
        for evidence in evidence_rows:
            matches = [item for item in evidence["exception_matches"]
                       if item["name"] in evidence["groups"]]
            if matches and "known_exception" in evidence["reasons"]:
                key = evidence["key"]
                decision = Hybrid.decide(None, {"exceptions": matches}, inputs.charts[key]["title"])
                if decision.held and decision.title is None:
                    verified_exceptions.add(key)
    pending = {r["key"] for r in records.values()
               if r.get("key") and r["status"] == "pending"}
    expected_charts = {key: dict(c, status="approved" if key in expected_normal
                                  else "pending" if key in pending else "missing")
                       for key, c in inputs.charts.items()}
    expected_missing = {k: inputs.charts[k] for k, c in expected_charts.items()
                        if c["status"] == "missing"}
    expected_counts = defaultdict(Counter)
    for c in expected_charts.values():
        for bucket in (c["slot"], f"plan/{c['slot']}/{c['level']}"):
            approved = int(c["status"] == "approved")
            expected_counts[bucket].update(total=1, approved=approved, remaining=1-approved)
    require(_same_json(read(work / "charts.json"), expected_charts)
            and _same_json(read(work / "missing.json"), expected_missing)
            and _same_json(review["counts"], dict(expected_counts))
            and all(c["merged_status"] == expected_charts[c["key"]]["status"]
                    for c in records.values() if "key" in c),
            "registration chart/missing report mismatch")
    require(all(sha256(read_bytes(path, 8 * MAX_JSON_BYTES)).digest() == digest
                for path, digest in snapshots.items())
            and all(not (work / name).exists() and not (work / name).is_symlink()
                    for name in ("addon.transaction", "addon.next"))
            and (local.exists() or local.is_symlink()) == (local in snapshots)
            and demo.exists() == bool(inputs.synthetic)
            and not demo.is_symlink(), "registration changed while verifying")
    return addon, verified_exceptions, set(expected_missing)


def _old_values(inputs):
    values = {}
    for key, chart in inputs.charts.items():
        raw = inputs.master["jacket"].get(chart["slot"], {}).get(chart["song"])
        values[key] = raw.lower() if isinstance(raw, str) and re.fullmatch("[0-9a-fA-F]{16}", raw) else None
    return values


def _counts(records):
    counts = Counter(total=0, normal_approved=0, verified_exception=0, unhandled=0)
    for row in records:
        counts["total"] += 1
        counts[row["coverage"]] += 1
    require(counts["normal_approved"] + counts["verified_exception"] + counts["unhandled"]
            == counts["total"], "coverage accounting mismatch")
    return dict(counts)


def build_ledger(inputs, decisions, *, exported=None, registration=None):
    """Build counts for the complete real catalogue, even with zero captures.

    Proposal and current human-decision associations remain separate. Counts
    measure distinct actual catalogue charts; capture counts are not coverage.
    registration is a PR1 work *directory*, not a report filename.
    """
    verification_error = None
    verified = set()
    missing = None
    addon = inputs.addon
    measured = "provided_addon" if addon is not None else "unmeasured"
    if exported is not None:
        source_rows = _decision_files(inputs, exported)
        expected_sources = {
            source for source, d in decisions.items()
            if d.get("key") is not None and d["status"] != "reshoot"
            and source in source_rows and source_rows[source].get("digest") is not None
            and (not source_rows[source].get("capture_only") or d["status"] == "approved")
        }
        require(set(exported) == expected_sources, "export is missing or has extra decision rows")
        for source, d in exported.items():
            current = decisions.get(source, {})
            require(current.get("key") == d["key"] and current.get("status") == d["status"]
                    and (d["status"] != "example" or "reason" not in d or (
                        current.get("manual") is True and current.get("reason") == d["reason"]))
                    and (d["status"] != "approved" or (current.get("stable_normal") is True
                         and not current.get("recheck")))
                    and (not source_rows[source].get("capture_only") or (
                        current.get("manual") is True and current.get("reason") == d.get("reason"))),
                    "export no longer matches current decisions")
    if registration is not None:
        try:
            # Explicit verification only; UI filters/search must reuse a
            # snapshot rather than repeatedly scanning the underlying images.
            fresh = inputs.revalidate()
            if fresh is not None:
                require(fresh.identity == inputs.identity, "inputs changed")
                inputs = fresh
            addon, verified, missing = _verify_registration(inputs, decisions, exported, registration)
            measured = "verified_registration"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # Do not fall back to a prior successful registration report.
            verification_error = str(exc)
            measured = "registration_failed"
            addon, missing, verified = None, None, set()
    normals, conflicts = {}, set()
    if addon is not None:
        validate(addon, inputs.header, inputs.charts)
        if exception_errors("select", addon["exceptions"]):
            measured = "registration_failed"
            verification_error = "conflicting addon exceptions"
            verified, missing = set(), None
        else:
            normals = addon["normal"]
            conflicts = _normal_conflicts(normals, addon["exceptions"], inputs.charts)
            if conflicts:
                measured = "registration_failed"
                verification_error = "conflicting addon normal images"
                normals, verified, missing = {}, set(), None
    group_hint = set()
    if addon is not None:
        condition = getattr(inputs, "condition", None)
        for group in addon["exceptions"].values():
            if condition is None or group["condition"] in ("all", condition):
                group_hint.update(group["songs"])
    old = _old_values(inputs)
    by_song = defaultdict(set)
    for key, value in old.items():
        if value is not None:
            by_song[inputs.charts[key]["song"]].add(value)
    charts = {
        key: {"key": key, **c, "legacy_hash_missing": old[key] is None,
              "legacy_jackets_differ": len(by_song[c["song"]]) > 1,
              "observed_legacy_difference": False,
              "capture_count": 0, "invalid_count": 0, "proposal_count": 0, "human_checked_count": 0,
              "exception_group_hint": c["song"] in group_hint, "exception_capture_count": 0,
              "recheck_count": 0, "unresolved_right_count": 0, "observed_jackets_differ": False,
              "approved_count": 0, "example_count": 0, "pending_count": 0,
              "rejected_count": 0, "reshoot_count": 0, "exported_count": 0,
              "conflict_count": 0, "right_review_count": 0,
              "coverage": "unhandled", "missing_reasons": []}
        for key, c in inputs.charts.items()
    }
    unassigned = []
    manual_counts = Counter()
    seen = set()
    observed_by_song = defaultdict(lambda: defaultdict(set))
    for r in inputs.rows:
        source = r["source"]
        require(source not in seen, "duplicate capture source")
        seen.add(source)
        d = decisions.get(source, {})
        if r.get("capture_only"):
            status = d.get("status", "pending")
            if r.get("invalid") or r["status"] == "invalid":
                status = "invalid"
            elif status == "approved" and (d.get("manual") is not True or
                    d.get("stable_normal") is not True or d.get("recheck")
                    or not isinstance(d.get("reason"),str) or not d["reason"].strip()
                    or not _manual_link_valid(inputs,r,d.get("key"))):
                status = "pending"
            manual_counts[status] += 1
            if status != "approved":
                unassigned.append({"source": source, "status": status,
                                   "capture_only": True, "proposed_manual_key": d.get("key")})
                continue
        proposal = r.get("proposal_key")
        if proposal is not None:
            charts[proposal]["proposal_count"] += 1
        key = d.get("key") if "key" in d else proposal
        if key is None:
            unassigned.append({"source": source, "status": d.get("status", r["status"])})
            continue
        c = charts[key]
        c["capture_count"] += 1
        invalid = r["status"] == "invalid" or r.get("invalid") is True
        c["invalid_count"] += invalid
        c["exception_capture_count"] += bool(r.get("exception_matches"))
        status = d.get("status", "pending")
        effective_status = "pending" if d.get("recheck") else status
        if status == "approved" and (d.get("stable_normal") is not True or invalid):
            effective_status = "pending"
        field = effective_status + "_count"
        require(field in {"approved_count", "example_count", "pending_count",
                          "rejected_count", "reshoot_count"}, "unknown decision status")
        c[field] += 1
        c["recheck_count"] += bool(d.get("recheck"))
        if effective_status in {"approved", "example", "rejected", "reshoot"}:
            c["human_checked_count"] += 1
        reasons = r.get("reasons", [])
        if any("conflict" in reason or "collision" in reason or "near_other" in reason
               for reason in reasons):
            c["conflict_count"] += 1
        if (r.get("right_check") or {}).get("visual_review_required") is True:
            c["right_review_count"] += 1
            c["unresolved_right_count"] += effective_status == "pending"
        observed = r.get("hash8")
        if (effective_status in {"approved", "example"}
                and isinstance(observed, str) and re.fullmatch("[0-9a-f]{16}", observed)):
            observed_by_song[c["song"]][key].add(observed)
            if by_song[c["song"]] - {observed}:
                c["observed_legacy_difference"] = True
    require(set(decisions) <= seen, "unknown decision source")
    for song, observations in observed_by_song.items():
        for key, values in observations.items():
            if any(other != key and len(values | siblings) > 1
                   for other, siblings in observations.items()):
                charts[key]["observed_jackets_differ"] = True
    if exported is not None:
        for source, d in exported.items():
            charts[d["key"]]["exported_count"] += int(d["status"] == "approved")

    for key, c in charts.items():
        if key in normals and key not in conflicts:
            c["coverage"] = "normal_approved"
        elif key in verified and key not in conflicts:
            c["coverage"] = "verified_exception"
        if c["coverage"] == "unhandled":
            if key in conflicts or c["conflict_count"]:
                c["missing_reasons"].append("conflict")
            if c["reshoot_count"]:
                c["missing_reasons"].append("reshoot")
            if c["invalid_count"]:
                c["missing_reasons"].append("invalid_capture")
            if c["rejected_count"]:
                c["missing_reasons"].append("rejected")
            if c["exception_group_hint"] or c["exception_capture_count"]:
                c["missing_reasons"].append("exception_unverified")
            if c["example_count"] and not c["approved_count"]:
                c["missing_reasons"].append("example_only")
            if c["pending_count"] or c["unresolved_right_count"]:
                c["missing_reasons"].append("review_pending")
            if c["approved_count"] or c["exported_count"]:
                c["missing_reasons"].append("registration_pending")
            if not c["capture_count"]:
                c["missing_reasons"].append("not_captured")
            if c["legacy_hash_missing"]:
                c["missing_reasons"].append("legacy_missing")
            if c["legacy_jackets_differ"] or c["observed_legacy_difference"] or c["observed_jackets_differ"]:
                c["missing_reasons"].append("different_jacket")
            if not c["missing_reasons"]:
                c["missing_reasons"].append("unhandled")
        c["assignable"] = missing is not None and key in missing and c["coverage"] == "unhandled"
    slots, levels = defaultdict(list), defaultdict(list)
    for c in charts.values():
        slots[c["slot"]].append(c)
        levels[f"{c['slot']}/{c['level']}"].append(c)
    result = {"schema": "select-jacket-ledger-v1", "registration_state": measured,
            "registration_error": verification_error,
            "synthetic": bool(inputs.synthetic), "charts": charts,
            "unassigned": unassigned, "capture_count": len(seen),
            "song_count": len({c["song"] for c in charts.values()}),
            "counts": {"total": _counts(charts.values()),
                "slots": {slot: _counts(rows) for slot, rows in slots.items()},
                "levels": {level: _counts(rows) for level, rows in levels.items()}},
            "registration_missing_keys": sorted(missing) if missing is not None else None}
    if manual_counts:
        result["capture_only_counts"] = dict(manual_counts)
        result["normal_capture_count"] = len(seen) - sum(manual_counts.values())
        result["capture_only_total"] = sum(manual_counts.values())
        result["capture_only_duplicates"] = sum(bool(r.get("duplicate_of"))
                                                 for r in inputs.rows if r.get("capture_only"))
    return result


def filter_missing(ledger, *, slot=None, level=None, reason=None, query="", master=None):
    """Return unhandled charts only. Long/identical titles do not collapse keys."""
    query = query.casefold().strip()
    matches = [
        c for c in ledger["charts"].values()
        if c["coverage"] == "unhandled" and (slot is None or c["slot"] == slot)
        and (level is None or c["level"] == level)
        and (reason is None or reason in c["missing_reasons"])
        and (not query or query in portal_search_text(c["title"], c["song"], c["key"],
                                                    master_artist(master, c["song"])))
    ]
    return sorted(matches, key=lambda c: (c["title"].casefold(), c["song"], c["slot"], c["key"]))


def assignment_keys(ledger, selected):
    """The caller writes keys.txt and invokes PR1 --assign explicitly."""
    require(ledger["registration_state"] == "verified_registration"
            and ledger["registration_missing_keys"] is not None,
            "run PR1 successfully and verify current missing.json first")
    keys = list(selected)
    require(all(isinstance(k, str) for k in keys) and len(keys) == len(set(keys)),
            "invalid assignment selection")
    require(set(keys) <= set(ledger["registration_missing_keys"])
            and all(ledger["charts"][key]["assignable"] for key in keys),
            "assignment key not an unhandled chart in this PR1 missing.json")
    return sorted(keys)


def collaboration_payload(ledger, selected):
    """Exact PR1 assignment.json data format; no captures or private values."""
    return {key: {field: ledger["charts"][key][field]
                  for field in ("song", "title", "slot", "display", "level")}
            for key in assignment_keys(ledger, selected)}
