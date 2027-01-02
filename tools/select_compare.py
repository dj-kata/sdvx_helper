"""Private Windows/Linux report for a fixed capture tree. Never approves."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

from src.select_addon import parse, require
from tools import select_candidates, select_propose as proposal
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs, MAX_REPORT_BYTES
from tools.select_overview import overview
from tools.select_progress import cli_progress, progress

PRE_R6 = "f65d2923e5922e5ac35269d15d01e117bd75ac5b"

BASE = "9a7836fc1254d191f93b0b64edf49b751fbdc42e"
OLD_MASTER = "75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78"
NEW_MASTER = "fe1dd343892f43cf2c89e998251a88bba96528a0eb7326f0ace63f611a3dc072"


def check_split(old):
    from tools import select_capture, select_register
    v2 = old / "resources/musiclistv2.sdvxh"
    v3 = proposal.REPO / "resources/musiclistv3.sdvxh"
    require(proposal.MASTER == select_capture.MASTER == select_register.MASTER == v3,
            "integrate PR A first; all readers must use the checkout v3")
    for path, expected in ((v2, OLD_MASTER), (proposal.REPO / "resources/musiclistv2.sdvxh", OLD_MASTER),
                           (v3, NEW_MASTER)):
        require(sha256(proposal.read_bytes(path, proposal.MAX_JSON_BYTES)).hexdigest() == expected,
                "unexpected comparison master")


# Execute the trusted baseline with its own imports, selecting only one of
# the two repository masters. No pickle path is accepted from a label file.
RUN = """
from pathlib import Path
import sys
from tools import select_propose as p
p.MASTER = Path(sys.argv[1])
p.run(*map(Path, sys.argv[2:]))
"""


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def describe(path):
    raw = proposal.read_bytes(path, MAX_REPORT_BYTES)
    data = parse(raw)
    rows = {r["source"]: r for r in data["rows"]}
    identity = [(s, r["digest"], r.get("meta_sha256")) for s, r in sorted(rows.items())]
    unresolved = {r["group_id"] for r in rows.values() if not r["proposal_key"]}
    return rows, dict(data["counts"], master=data["master"]["master"],
                      unresolved_groups=len(unresolved),
                      right_unmatched=sum((r.get("right_check") or {}).get("status") != "match"
                                          for r in rows.values() if not r.get("invalid")),
                      report=sha256(raw).hexdigest(),
                      captures=sha256(json.dumps(identity).encode()).hexdigest(),
                      calibration=sha256(json.dumps(data["calibration"], sort_keys=True).encode()).hexdigest(),
                      evidence=dict(Counter(r["evidence_count"] for r in rows.values() if r["status"] == "inferred")),
                      near=sum("batch_near_other_song" in r["reasons"] for r in rows.values()))


def write_diff(path, before, after):
    counts = Counter()
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        fields = ("status", "proposal_song", "slot", "proposal_key", "reasons", "candidates",
                  "global_candidates", "evidence", "conflict_sources")
        writer.writerow(["source", "change"] + [stage + k for stage in ("old_", "new_") for k in fields])
        for source, r in after.items():
            old = before[source]
            a, b = old["proposal_key"], r["proposal_key"]
            if destinations(old) == destinations(r) and old["status"] == r["status"]:
                continue
            kind = "status" if destinations(old) == destinations(r) else "new" if not a else "lost" if not b else "changed"
            counts[kind] += 1
            # JSON-quote strings to keep spreadsheet formulas inert.
            writer.writerow([json.dumps(source, ensure_ascii=False), kind] +
                            [json.dumps(record.get(k), ensure_ascii=False) for record in (old, r) for k in fields])
    return dict(counts)


# The last pre-R6 review implementation is distinct from the old v3
# recognizer. Compare it using its own dependencies, including its original
# (expensive) re-analysis on import. Nothing is approved or saved.
BASELINE_REVIEW = """
import json
from pathlib import Path
import sys
from tools import select_candidates as candidates
from tools.select_review_inputs import load_inputs
from tools.select_review import ReviewSession
from src.select_addon import parse
root, out, cal = map(Path, sys.argv[1:])
session = ReviewSession(load_inputs(root, out/'pre/proposals.json', cal), out/'baseline-only')
raw = sys.stdin.buffer.read()
if raw:
    data = parse(raw)
    session.apply_candidates(data, candidates.preview(session, data))
with (out/'baseline.json').open('x', encoding='utf8') as stream:
    json.dump([session.batch_preview(session.rows)['eligible'],
               session.batch_preview(session.state['imports'], imported=True)['eligible']], stream)
"""


def snapshot(session):
    groups = list(overview(session))
    normal = session.batch_preview(session.rows)
    manual = session.batch_preview(session.state["imports"], imported=True)
    eligible = normal["eligible"]
    stats = dict(groups=len(groups), unresolved_groups=sum(not g["song"] for g in groups),
                 partial_groups=sum("部分未解決" in g["tags"] for g in groups),
                 eligible_by_evidence=dict(Counter(session.rows[s]["evidence_count"] for s in eligible)),
                 normal_eligible=len(eligible), manual_eligible=len(manual["eligible"]),
                 manual_pending=len(session.state["imports"]))
    return stats, normal, manual


def preview(inputs, work, sheet, path=None):
    session = ReviewSession(inputs, work)
    before, normal, manual = snapshot(session)
    stats = dict(before_import=before)
    verdicts = {}
    if sheet is not None:
        results = select_candidates.preview(session, sheet)
        labels = Counter()
        for item, (verdict, key) in zip(sheet["rows"], results, strict=True):
            if isinstance(item, dict) and isinstance(item.get("source"), str):
                verdicts.setdefault(item["source"], []).append(verdict)
            if verdict == "無効":
                labels["invalid"] += 1
                continue
            assigned = session.rows[item["source"]]["proposal_key"]
            labels["held" if not assigned else "correct" if assigned == key else "wrong"] += 1
        stats["pre_import_labels"] = dict(labels)
        stats["import"] = dict(Counter(v for v, _ in results))
        session.apply_candidates(sheet, results, path=path)
        stats["after_import"], normal, manual = snapshot(session)
    return stats, normal, manual, session.decisions, verdicts


def _delta(old, new):
    return dict(added=len(new - old), lost=len(old - new), total=len(new))


def destinations(row):
    return [row.get(k) for k in ("proposal_song", "proposal_key", "slot")]


def write_eligibility(path, legacy, rows, resolved, normal, manual, baseline=None, verdicts=None):
    # A single-root inference is never itself direct evidence. Removing
    # these rows therefore reconstructs the two-root eligibility filter.
    roots = {x["source"]: x["single_root"] for x in normal["changes"] if "single_root" in x}
    n, m = set(normal["eligible"]), set(manual["eligible"])
    require(not n & m and roots.keys() <= n, "conflicting batch membership")
    before = n - roots.keys()
    stats = dict(r7=_delta(before | m, n | m), r6=None, contradictions=0)
    if baseline is not None:
        old_n, old_m = map(set, baseline)
        stats["r6"] = dict(normal=_delta(old_n, before), manual=_delta(old_m, m),
                           combined=_delta(old_n | old_m, before | m))
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["source", "legacy_v3", "proposed", "after_sheet", "legacy_conflict",
                         "before_r6", "after_r6", "after_r7", "r7_root", "individual_reasons",
                         "proposal_reasons", "single_candidate_check", "global_gap", "sheet_verdicts",
                         "evidence"])

        def membership(s, normal_set, manual_set):
            return "normal" if s in normal_set else "manual" if s in manual_set else "individual"

        for s, row in rows.items():
            a, b = destinations(legacy[s]), destinations(resolved[s])
            conflict = bool(a[1] and b[1] and a != b)
            stats["contradictions"] += conflict
            reasons = manual["excluded"].get(s, normal["excluded"].get(s, []))
            values = [s, a, destinations(row), b, conflict,
                      membership(s, old_n, old_m) if baseline is not None else None,
                      membership(s, before, m), membership(s, n, m), roots.get(s),
                      [] if s in n or s in m else reasons, row.get("reasons"),
                      row.get("single_candidate_check"), row.get("global_gap"),
                      (verdicts or {}).get(s, []), row.get("evidence")]
            writer.writerow([json.dumps(value, ensure_ascii=False) for value in values])
    return stats


def compare(root, calibration, old, out, sheet=None, *, require_v3=False, pre_r6=None, fast=False):
    from tools.select_review_inputs import generate_inputs

    root, calibration, old = map(proposal.safe_path, (root, calibration, old))
    out = proposal.safe_path(out, missing=True)
    if pre_r6:
        pre_r6 = proposal.safe_path(pre_r6)
    protected = [proposal.safe_path(p) for p in (old, calibration, sheet, pre_r6) if p]
    proposal.check_output(root, out, protected)
    for repo, commit in ((old, BASE), (pre_r6, PRE_R6)):
        if repo:
            require(git(repo, "rev-parse", "HEAD") == commit and not git(repo, "status", "--porcelain"),
                    "use a clean baseline checkout")
    require(not git(proposal.REPO, "status", "--porcelain", "--untracked-files=no"), "commit changes first")
    if require_v3:
        check_split(old)
    stats = dict(old_commit=BASE, current_commit=git(proposal.REPO, "rev-parse", "HEAD"),
                 skipped=[k for k, skip in (("pre_r6", not pre_r6), ("sheet", not sheet),
                                            ("independent", fast)) if skip],
                 mode="fast" if fast else "independent", stages={})
    raw = proposal.read_bytes(sheet, proposal.MAX_JSON_BYTES) if sheet else b""
    data = parse(raw) if sheet else None
    if sheet:
        stats["origin_master"] = data["origin_master_sha256"]
        if require_v3:
            require(stats["origin_master"] == OLD_MASTER, "unexpected candidate origin")
        stats["sheet"] = sha256(raw).hexdigest()
    proposal.check_output(root, out, protected)
    out.mkdir()

    def stage(name, count, func):
        progress(name)
        start = perf_counter()
        result = func()
        stats["stages"][name] = dict(seconds=perf_counter()-start, analyses=count)
        return result

    def read(name):
        rows, info = describe(out/name/"proposals.json")
        if require_v3:
            require(info["master"] == (OLD_MASTER if name == "old" else NEW_MASTER),
                    "comparison stage used the wrong master")
        stats[name] = info
        require(all(info[k] == stats["old"][k] for k in ("captures", "calibration")), "inputs changed")
        return rows

    def legacy(name, title, repo, master):
        stage(title, 1, lambda: subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-c", RUN, master, root, out/name, calibration],
            cwd=repo, check=True, stdout=subprocess.DEVNULL))
        rows = read(name)
        stats[name]["seconds"] = stats["stages"][title]["seconds"]
        return rows

    old_rows = legacy("old", "旧処理v2", old, old/"resources/musiclistv2.sdvxh")
    prior = legacy("master", "旧処理v3", old, proposal.MASTER)
    stats["master"]["changes"] = write_diff(out/"master.csv", old_rows, prior)
    del old_rows
    baseline = None
    if pre_r6:
        stats["pre_commit"] = PRE_R6
        pre = legacy("pre", "R6前v3", pre_r6, pre_r6/"resources/musiclistv3.sdvxh")
        require(stats["pre"]["master"] == stats["master"]["master"], "baseline master changed")
        stage("R6前 再検証・候補表" if sheet else "R6前 再検証", 2 if sheet else 1,
              lambda: subprocess.run([sys.executable, "-E", "-s", "-B", "-c", BASELINE_REVIEW,
                                      root, out, calibration], input=raw, check=True,
                                     cwd=pre_r6, stdout=subprocess.DEVNULL))
        baseline = parse((out/"baseline.json").read_bytes())
    else:
        progress("R6前比較：未実施")
    inputs = stage("新処理v3", 1, lambda: generate_inputs(root, out/"current", calibration))
    rows = read("current")
    require(stats["current"]["report"] == inputs.identity["report_sha256"], "report changed")
    stats["current"]["seconds"] = stats["stages"]["新処理v3"]["seconds"]
    require(stats["master"]["master"] == stats["current"]["master"], "master changed")
    stats["current"]["changes"] = write_diff(out/"current.csv", prior, rows)
    if pre_r6:
        stats["proposal_changes"] = write_diff(out/"r6.csv", pre, rows)
        del pre
    if not sheet:
        progress("候補表プレビュー：未実施")
    result = stage("候補表プレビュー" if sheet else "通常プレビュー", 0,
                   lambda: preview(inputs, out/"comparison-only", data, sheet))
    if fast:
        progress("独立再検証：未実施（短縮）")
    else:
        other = stage("独立再検証", 1, lambda: load_inputs(root, inputs.report, calibration))
        require(other.rows == inputs.rows and other.identity == inputs.identity, "proposals differ")
        repeat = stage("独立再検証プレビュー", 0, lambda: preview(other, out/"repeat-only", data, sheet))
        require(result == repeat, "preview differs")
    stage("原本再検証", 0, inputs.revalidate)
    if sheet:
        require(proposal.read_bytes(sheet, proposal.MAX_JSON_BYTES) == raw, "sheet changed")
    summary, normal, manual, decisions, verdicts = result
    stats.update(summary)
    resolved = rows.copy()
    if sheet:
        for s, d in decisions.items():
            resolved[s] = dict(rows[s], status="pending", proposal_key=d["key"],
                               proposal_song=inputs.charts[d["key"]]["song"])
        stats["manual_changes"] = write_diff(out/"manual.csv", rows, resolved)
    stats["eligibility"] = write_eligibility(out/"eligibility.csv", prior, rows, resolved,
                                             normal, manual, baseline, verdicts)
    stats["analyses"] = sum(s["analyses"] for s in stats["stages"].values())
    text = json.dumps(stats, ensure_ascii=False, indent=2)
    with (out/"summary.json").open("x", encoding="utf8") as stream:
        stream.write(text)
    print(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "calibration", "old", "out", "--sheet", "--pre-r6"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--fast", action="store_true", help="skip the independent second analysis")
    parser.add_argument("--require-v3", action="store_true",
                        help="require pinned v2/v3 masters and v2 candidate origin for PR A integration")
    with cli_progress():
        compare(**vars(parser.parse_args()))
