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
            if a == b and old["status"] == r["status"]:
                continue
            kind = "status" if a == b else "new" if not a else "lost" if not b else "changed"
            counts[kind] += 1
            # JSON-quote strings to keep spreadsheet formulas inert.
            writer.writerow([json.dumps(source, ensure_ascii=False), kind] +
                            [json.dumps(record.get(k), ensure_ascii=False) for record in (old, r) for k in fields])
    return dict(counts)


def review_stats(session):
    groups = list(overview(session))
    normal = session.batch_preview(session.rows)["eligible"]
    manual = session.batch_preview(session.state["imports"], imported=True)["eligible"]
    return dict(groups=len(groups), unresolved_groups=sum(not g["song"] for g in groups),
                partial_groups=sum("部分未解決" in g["tags"] for g in groups),
                eligible_by_evidence=dict(Counter(session.rows[s]["evidence_count"] for s in normal)),
                manual_eligible=len(manual), manual_pending=len(session.state["imports"]))


def compare(root, calibration, old, out, sheet=None, *, require_v3=False):
    root, calibration, old = map(proposal.safe_path, (root, calibration, old))
    out = proposal.safe_path(out, missing=True)
    proposal.check_output(root, out, [old, calibration] + ([proposal.safe_path(sheet)] if sheet else []))
    require(git(old, "rev-parse", "HEAD") == BASE and not git(old, "status", "--porcelain"),
            "use a clean baseline checkout")
    require(not git(proposal.REPO, "status", "--porcelain", "--untracked-files=no"), "commit changes first")
    if require_v3:
        check_split(old)
    stats = dict(old_commit=BASE, current_commit=git(proposal.REPO, "rev-parse", "HEAD"))
    out.mkdir()
    prev = None
    for name, repo, master in (("old", old, old/"resources/musiclistv2.sdvxh"),
                               ("master", old, proposal.MASTER), ("current", proposal.REPO, proposal.MASTER)):
        start = perf_counter()
        subprocess.run([sys.executable, "-B", "-c", RUN, master, root, out/name, calibration],
                       cwd=repo, check=True)
        elapsed = perf_counter()-start
        report = out/name/"proposals.json"
        rows, info = describe(report)
        if require_v3:
            require(info["master"] == (OLD_MASTER if name == "old" else NEW_MASTER),
                    "comparison stage used the wrong master")
        stats[name] = info
        info["seconds"] = elapsed
        require(all(info[k] == stats["old"][k] for k in ("captures", "calibration")), "inputs changed")
        if prev is not None:
            info["changes"] = write_diff(out/(name+".csv"), prev, rows)
        prev = rows
    require(stats["master"]["master"] == info["master"], "master changed")
    inputs = load_inputs(root, report, calibration)
    start = perf_counter()
    session = ReviewSession(inputs, out/"comparison-only")
    stats["before_import"] = review_stats(session)
    stats["model_seconds"] = perf_counter()-start
    if sheet:
        raw = proposal.read_bytes(sheet, proposal.MAX_JSON_BYTES)
        data = parse(raw)
        if require_v3:
            require(data["origin_master_sha256"] == OLD_MASTER, "unexpected candidate origin")
        stats["sheet"] = sha256(raw).hexdigest()
        results = select_candidates.preview(session, data)
        stats["origin_master"] = data["origin_master_sha256"]
        labels = Counter()
        for item, (verdict, key) in zip(data["rows"], results):
            if verdict == "無効":
                labels["invalid"] += 1
                continue
            assigned = rows[item["source"]]["proposal_key"]
            labels["held" if not assigned else "correct" if assigned == key else "wrong"] += 1
        stats["pre_import_labels"] = dict(labels)
        stats["import"] = dict(Counter(v for v, _ in results))
        session.apply_candidates(data, results)
        stats["after_import"] = review_stats(session)
        resolved = rows.copy()
        for s, d in session.decisions.items():
            resolved[s] = dict(rows[s], status="pending", proposal_key=d["key"],
                               proposal_song=inputs.charts[d["key"]]["song"])
        stats["manual_changes"] = write_diff(out/"manual.csv", rows, resolved)
    text = json.dumps(stats, ensure_ascii=False, indent=2)
    (out/"summary.json").write_text(text, encoding="utf8")
    print(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "calibration", "old", "out", "--sheet"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--require-v3", action="store_true",
                        help="require pinned v2/v3 masters and v2 candidate origin for PR A integration")
    compare(**vars(parser.parse_args()))
