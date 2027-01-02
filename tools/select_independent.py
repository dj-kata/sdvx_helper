"""PR D. Offline independent selection evaluation. No writes to collection or app data."""
import argparse
import csv
import json
from io import StringIO
import math
import subprocess
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import numpy as np

from src.select_addon import SLOTS, parse, require, valid_hash
from src.select_ahash16 import select_hash
from src.select_hybrid import DEFAULT, RADIUS
from tools import select_propose as io
from tools.select_capture import capture_digest
from tools.select_collection_capture import BOXES, Catalog, load_calibration
from tools.select_propose_image import (LEGACY_BOX, levels_measure, right_measure,
                                        tab_measure, title_features)

FOCUS = ("With It This Heaven?", "Spirit of the Beast", "Help me, ERINNNNNN!! - SH Style -",
         "ごりらがいるんだ", "Enchant&#233;", "Erlung", "Trill auf G", "Runway Drive",
         "The willow and snow", "ウサテイ", "お嫁にしなさいっ！")
CHECKS = {
    "T1": ["jp_spout_new_range", "independent_not_calibration", "stable_order_and_truth_checked",
           "all_holds_investigated"],
    "T2": ["all_slots_verified_onscreen", "best_on_off", "alias_and_animation"],
    "T3": ["nine_songs_all_slots_verified_onscreen"],
    "T5": ["up_down30", "fast10s_x3", "horizontal10", "three_four5", "best5", "folder3",
           "scenes_blackout_disconnect", "recovered", "logs_reviewed_no_false_accept_or_stale_score"],
    "T6": ["isolated_same_decision", "title_slot_pb_jacket", "websocket", "manual",
           "held_no_auto_write", "unhide", "select_play_result", "legacy_result"],
}
CONDITIONS = dict(game="jp", source="spout", radius=RADIUS, distance=DEFAULT.max_distance,
                  gap=DEFAULT.min_gap, tab=DEFAULT.min_tab_margin)


def packed(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2).encode() + b"\n"


def digest(raw):
    return sha256(raw).hexdigest()


def write(path, value):
    with path.open("xb") as fp:
        fp.write(packed(value))


def load(path):
    return parse(io.read_bytes(path, io.MAX_JSON_BYTES))


def code_id():
    paths = [Path(__file__), *sorted((io.REPO / "src").glob("select_*.py")),
             io.REPO / "src/songinfo.py", io.REPO / "src/screen_reader.py",
             io.REPO / "tools/select_propose_image.py"]
    return digest(packed({p.name: digest(p.read_bytes()) for p in paths}))


def head():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=io.REPO, text=True).strip()


def progress(name, i, count):
    if i == 1 or not i % 100 or i == count:
        print(name, i, "/", count, flush=True)


def model(addon):
    # Only the repository's fixed master can reach pickle. Never load submitted pickle files.
    from src.select_shadow import Shadow
    master, _, header = io.load_master()
    io.safe_path(addon)
    index = Shadow(header["master"], master["titles"], addon, "jp")
    return master, index


def targets(index):
    groups = {song: name for name, group, _ in index.groups for song in group["songs"]}
    targets = {}
    for key, chart in index.charts.items():
        song = chart["song"]
        targets[key] = dict(chart, group=groups.get(song),
                            test="T3" if song in groups else "T2" if song in FOCUS else "",
                            registered=key in index.slots[chart["slot"]])
    require(set(FOCUS) <= {x["song"] for x in targets.values()}, "Recheck focus titles")
    return targets


def capture_rows(root):
    """Fail closed on invalid records. Equal PNGs with distinct provenance are valid."""
    seen = set()
    files = sorted(io.discover(root))
    require(files, "No chart_ folders")
    for i, folder in enumerate(files, 1):
        progress("capture", i, len(files))
        source = folder.relative_to(root).as_posix()
        test = source.split("/")[0]
        require(test in {"T1", "T2", "T3", "T4"}, "Use T1/T2/T3/T4 subfolders")
        parts, meta = Catalog._read_record(None, folder)
        stamp = meta["captured_at"]
        require(meta["source"]["method"] == "spout"
                and (meta.get("stable") is True or meta["stability"] == "input_wait")
                and meta["boxes_ltrb"] == {k: list(v) for k, v in BOXES.items()},
                f"Not a stable Spout capture: {source}")
        for unique in (folder.name, stamp):
            require(isinstance(unique, str) and unique and unique not in seen, "Repeated capture ID/time")
            seen.add(unique)
        # Bind raw decoded pixels too, including records predating png_digest.
        seal = digest(packed(meta) + b"".join(parts[name].tobytes() for name in sorted(parts)))
        yield source, test, stamp, seal, parts


def title_id(parts):
    vectors = title_features({k+".png": v for k, v in parts.items()})
    return digest(b"".join(v.tobytes() for v in vectors)) if vectors else None


def text_vector(parts):
    # Three independent thumbnails; suggestions below NEVER become labels.
    vectors = title_features({k+".png": v for k, v in parts.items()})
    if not vectors:
        return None
    small = []
    for v in vectors:
        pooled = v[:(v.size//128)*128].reshape(128, -1).mean(axis=1, dtype=np.float32)
        small.append(pooled / max(np.linalg.norm(pooled), 1e-6))
    return np.concatenate(small)


def reference(history, decisions, charts):
    hints = {}
    labels = defaultdict(set)
    stamps, names = set(), set()
    approved = load(decisions)
    folders = sorted(io.discover(history))
    for i, folder in enumerate(folders, 1):
        progress("history", i, len(folders))
        names.add(folder.name)
        if (folder/"meta.json").is_file():
            stamps.add(load(folder/"meta.json").get("captured_at"))
        row = approved.get(folder.relative_to(history).as_posix(), {})
        if row.get("status") != "approved":
            continue
        key = row["key"]
        require(key in charts, "Unknown approved key")
        raw = {p.name: io.read_bytes(p, io.MAX_PNG_BYTES) for p in sorted(folder.glob("*.png"))}
        require(capture_digest(raw.items()) == row["digest"], "Prior approval source mismatch")
        titles = {k: io.decode_png(raw[k+".png"], io.SIZES[k+".png"])
                  for k in ("title", "title_right")}
        ident = title_id(titles)
        if ident:
            song = charts[key]["song"]
            labels[ident].add(song)
            if song not in hints:
                hints[song] = text_vector(titles)
    require(labels, "No verified title references")
    return labels, stamps, names, (list(hints), np.stack(list(hints.values())))


def independent_label(parts, labels, lookup, master, cal):
    # No jacket pixels, observed slot or tab maximum here. Only the right
    # badge, level digits, left title/artist and right title can supply a key.
    badge = right_measure(parts["difficulty"], cal["right"], None, None)
    slot, level = badge["matched_slot"], badge["matched_level"]
    levels, _, errors = levels_measure(parts["levels"], cal["digits"])
    names = labels.get(title_id(parts), set())
    key = None
    if len(names) == 1 and slot in SLOTS and level and not errors:
        song = next(iter(names))
        if levels == list(master["titles"][song][3:7]) and levels[list(SLOTS).index(slot)] == level:
            key = lookup.get((song, slot))
    return key, dict(titles=sorted(names), right_slot=slot, right_level=level, levels=levels)


def prepare(args, master, index):
    lookup = {(x["song"], x["slot"]): k for k, x in index.charts.items()}
    labels, stamps, names, hints = reference(args.history, args.decisions, index.charts)
    cal = load_calibration(args.calibration)
    rows = {}
    for source, test, stamp, seal, parts in capture_rows(args.root):
        require(stamp not in stamps and Path(source).name not in names, "Registration capture reused")
        key, evidence = independent_label(parts, labels, lookup, master, cal)
        vector = text_vector(parts)
        if vector is not None and not key:
            scores = np.einsum("ij,j->i", hints[1], vector) / 3
            evidence["suggestions_only"] = [
                dict(song=hints[0][i], cosine=float(scores[i]),
                     possible_key=lookup.get((hints[0][i], evidence["right_slot"])))
                for i in np.argsort(-scores)[:3]]
        rows[source] = dict(seal=seal, test=test, auto=key, evidence=evidence)
    require({"T1", "T2", "T3"} <= {r["test"] for r in rows.values()}, "Missing T1/T2/T3")
    plan = dict(header=index.header, code=code_id(), conditions=CONDITIONS, rows=rows)
    write(args.out/"plan.json", plan)
    write(args.out/"truth.json", {s: r["auto"] if r["test"] == "T1" else None
                                  for s, r in rows.items()})
    write(args.out/"charts.json", targets(index))
    print("plan SHA-256", digest(packed(plan)))


def recognize(index, songs, parts):
    """No ground truth, reference order, metadata or level inputs."""
    from src.classes import difficulty
    from src.select_hybrid import evaluate
    from src.select_hybrid import rank
    from src.songinfo import SongDatabase
    _, tabs = tab_measure(parts["levels"])
    sums = tabs["rgb_sums"]
    pos = sums.index(max(sums))
    slot, diff = list(SLOTS)[pos], difficulty(pos)
    margin = max(sums)-sorted(sums)[-2]
    start = perf_counter_ns()
    value = select_hash(parts["jacket"])
    result = evaluate(index, value, slot, margin)
    ms = (perf_counter_ns()-start)/1e6
    scores = []
    start = perf_counter_ns()
    title = SongDatabase._match(songs, parts["jacket"].crop(LEGACY_BOX), diff, scores)
    legacy_ms = (perf_counter_ns()-start)/1e6
    best = rank(scores)
    old = None
    if title:
        if pos == 3 and not songs[title].get_level(diff):
            diff = next((difficulty(i) for i in (2, 1, 0)
                         if songs[title].get_level(difficulty(i))), diff)
        old = digest((title+diff.name).encode())
    return value, dict(hash16=f"{value:064x}", slot=slot, margin=margin, legacy_candidate=best["key"],
                       legacy_distance=best["distance"], legacy_gap=best["gap"],
                       legacy_key=old, legacy_ms=legacy_ms, ms=ms, **result)


def classify(test, truth, row, charts):
    key = row["selected_key"]
    if not truth:
        return "unconfirmed"
    if test in ("T3", "T4") or not charts[truth]["registered"]:
        return "wrong" if key else "expected_hold"
    return "correct" if key == truth else "wrong" if key else "held"


def compare(row):
    if row["outcome"] in {"expected_hold", "unconfirmed"}:
        return ""
    before = ("unrecognized" if not row["legacy_key"] else
              "correct" if row["legacy_key"] == row["truth"] else "wrong")
    return before + "->" + row["outcome"]


def summarize(rows, charts, excluded):
    counts = {slot: dict(tested=0, distinct=0, correct=0, held=0, wrong=0,
                         exception_wrong=0, unknown_wrong=0) for slot in SLOTS}
    covered = defaultdict(set)
    reasons = []
    for row in rows:
        test, truth = row["test"], row["truth"]
        if not truth:
            reasons.append("unconfirmed")
            continue
        chart = charts[truth]
        slot = chart["slot"]
        current = counts[slot]
        outcome = row["outcome"]
        if outcome == "wrong":
            reasons.append("wrong")
        if test == "T1" and chart["registered"]:
            current["tested"] += 1
            current[outcome] += 1
            current["unknown_wrong"] += int(bool(row["excluded_key"]))
        elif test == "T2" and outcome not in ("correct", "expected_hold"):
            reasons.append("focus_not_correct")
        elif test in ("T3", "T4") or not chart["registered"]:
            current["exception_wrong" if chart["group"] else "unknown_wrong"] += int(outcome == "wrong")
        if test != "T1" or chart["registered"]:
            covered[test].add(truth)
    for test in ("T2", "T3"):
        if not {k for k, v in charts.items() if v["test"] == test and (test != "T2" or v["registered"])} <= covered[test]:
            reasons.append("incomplete_"+test)
    for slot, c in counts.items():
        c["distinct"] = sum(charts[k]["slot"] == slot for k in covered["T1"])
        c["unknown_wrong"] += excluded[slot]
        if c["distinct"] < 50 or c["correct"]*100 < 99*c["tested"] or c["unknown_wrong"]:
            reasons.append("insufficient_"+slot)
    times = sorted(r["ms"] for r in rows)
    timing = dict(count=len(times), median_ms=median(times),
                  p95_ms=times[math.ceil(.95*len(times))-1], scope="select_hash + evaluate")
    if timing["p95_ms"] > 5:
        reasons.append("investigate_p95")
    return dict(counts=counts, timing=timing, blockers=sorted(set(reasons)),
                outcomes={test:dict(Counter(r["outcome"] for r in rows if r["test"]==test))
                          for test in ("T1", "T2", "T3", "T4")},
                changes=dict(Counter(r["change"] for r in rows if r["change"])),
                holds=dict(Counter(r["reason"] for r in rows if not r["selected_key"])))


def write_csv(path, fields, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: "'" + v if isinstance(v, str) and v.lstrip()[:1] in {"=", "+", "-", "@"}
                             else v for k, v in row.items()})


def exclusion(index):
    from src.select_hybrid import evaluate
    for slot, refs in index.slots.items():
        for i, (key, value) in enumerate(refs.items(), 1):
            progress("T4:"+slot, i, len(refs))
            result = evaluate(index, value, slot, CONDITIONS["tab"],
                              exclude_song=index.charts[key]["song"])
            yield dict(truth=key, slot=slot, selected_key=result["selected_key"],
                       reason=result["reason"], distance=result["distance"], gap=result["gap"])


def run(args, master, index):
    from src.select_hybrid import evaluate
    from src.songinfo import SongDatabase
    charts = targets(index)
    plan, truth = load(args.plan), load(args.truth)
    require(plan["header"] == index.header and plan["code"] == code_id()
            and plan["conditions"] == CONDITIONS and truth.keys() == plan["rows"].keys()
            and digest(packed(plan)) == args.plan_sha, "Wrong plan or truth set")
    songs, _ = SongDatabase.__new__(SongDatabase)._build_song_cache(master)
    rows = []
    for source, test, stamp, seal, parts in capture_rows(args.root):
        r = plan["rows"][source]
        require(r["seal"] == seal and r["test"] == test, "Capture changed since plan")
        value, row = recognize(index, songs, parts)
        key = truth[source]
        excluded = {}
        if key is not None:
            require(key in charts, "Invalid ground truth key")
            chart = charts[key]
            require(test == "T1"
                    or (test in ("T2", "T3") and chart["test"] == test)
                    or (test == "T4" and not chart["registered"] and not chart["group"]),
                    f"Wrong truth category: {source}")
            if test == "T1" and chart["registered"]:
                excluded = evaluate(index, value, row["slot"], row["margin"],
                                    exclude_song=chart["song"])
        row.update(source=source, captured_at=stamp, seal=seal, test=test, truth=key,
                   truth_slot=charts[key]["slot"] if key else None,
                   expected_group=charts[key]["group"] if key else None,
                   manual=key != r["auto"] or test != "T1",
                   outcome=classify(test, key, row, charts),
                   excluded_key=excluded.get("selected_key"), excluded_reason=excluded.get("reason"))
        row["change"] = compare(row)
        del row["leaders"], row["exceptions"]
        rows.append(row)
    require(len(rows) == len(truth), "Captures missing since plan")
    leave_out = list(exclusion(index))
    wrong = Counter(r["slot"] for r in leave_out if r["selected_key"])
    report = summarize(rows, charts, wrong)
    report.update(header=index.header, code=code_id(), commit=head(), conditions=CONDITIONS,
                  plan_sha256=args.plan_sha, truth_sha256=digest(packed(truth)),
                  manual=sum(r["manual"] for r in rows),
                  missing_physical=[c for c in charts.values() if c["test"] == "T2" and not c["registered"]],
                  t4_registered=dict(tested=len(leave_out), wrong=sum(wrong.values())),
                  t4_new_capture=dict(tested=sum(bool(r["excluded_reason"]) for r in rows),
                                      wrong=sum(bool(r["excluded_key"]) for r in rows)))
    issues = [r for r in rows if r["outcome"] != "correct" or r["excluded_key"]
              or r["legacy_key"] != r["selected_key"]]
    for file, data, fields in [("evaluation.csv", rows, rows[0]), ("issues.csv", issues, rows[0]),
                               ("leave_out.csv", leave_out, leave_out[0])]:
        write_csv(args.out/file, list(fields), data)
    report["files"] = {name: digest((args.out/name).read_bytes())
                       for name in ("evaluation.csv", "issues.csv", "leave_out.csv")}
    write(args.out/"evaluation.json", report)
    checks = {k:dict.fromkeys(names, False) for k, names in CHECKS.items()}
    write(args.out/"checks.json", dict(checks=checks, notes="", report=digest(packed(report))))
    print(report["blockers"] or "Numeric checks passed; manual checks pending.")
    return int(bool(report["blockers"]))


def recount(report, files, index):
    """Re-score all decisions, not just the displayed totals or the CSV labels."""
    from src.select_hybrid import evaluate
    charts = targets(index)
    rows = list(csv.DictReader(StringIO(files["evaluation.csv"].decode("utf-8-sig"))))
    actual = list(csv.DictReader(StringIO(files["leave_out.csv"].decode("utf-8-sig"))))
    require(rows and len(actual) == sum(map(len, index.slots.values())), "Incomplete data")
    for r, expected in zip(actual, exclusion(index), strict=True):
        require(r == {k:"" if v is None else str(v) for k,v in expected.items()}
                and not r["selected_key"], "Invalid T4 registration result")
    seen = set()
    truth = {}
    for row in rows:
        source, test, key = row["source"], row["test"], row["truth"]
        require(test in {"T1", "T2", "T3", "T4"} and source.startswith(test+"/")
                and key in charts and valid_hash(row["seal"]), "Invalid capture")
        for token in (Path(source).name, row["captured_at"], row["seal"]):
            require(token and token not in seen, "Duplicate evidence")
            seen.add(token)
        truth[source] = key
        chart = charts[key]
        require(chart["slot"] == row["truth_slot"] and row["slot"] in SLOTS, "Wrong slot")
        value = int(row["hash16"], 16)
        margin = int(row["margin"])
        require(0 <= value < 1<<256 and 0 <= margin <= 62*12*3*255, "Invalid measurements")
        decision = evaluate(index, value, row["slot"], margin)
        require((decision["selected_key"] or "") == row["selected_key"]
                and decision["reason"] == row["reason"]
                and classify(test, key, row, charts) == row["outcome"]
                and compare(row) == row["change"], "Decision mismatch")
        if test == "T1" and chart["registered"]:
            excluded = evaluate(index, value, row["slot"], margin, exclude_song=chart["song"])
            require(not row["excluded_key"] and not excluded["selected_key"]
                    and row["excluded_reason"] == excluded["reason"], "T4 capture mismatch")
        row["ms"] = float(row["ms"])
        require(math.isfinite(row["ms"]) and row["ms"] >= 0, "Invalid timing")
    require(report["truth_sha256"] == digest(packed(truth)), "Truth list changed")
    for field, actual_value in summarize(rows, charts, Counter()).items():
        require(packed(report[field]) == packed(actual_value), "Report mismatch: "+field)


def check_report(directory, index):
    report = load(directory/"evaluation.json")
    require(valid_hash(report["plan_sha256"]) and report["header"] == index.header and report["code"] == code_id()
            and report["commit"] == head() and report["conditions"] == CONDITIONS
            and report["blockers"] == [], "Incomplete/stale report")
    require(set(report["files"]) == {"evaluation.csv", "issues.csv", "leave_out.csv"},
            "Missing evaluation files")
    files = {n: io.read_bytes(directory/n, io.MAX_JSON_BYTES) for n in report["files"]}
    for file, expected in report["files"].items():
        require(digest(files[file]) == expected, "Evidence changed")
    recount(report, files, index)
    require(report["t4_registered"] == {"tested": sum(map(len, index.slots.values())), "wrong": 0}
            and report["t4_new_capture"] == {"tested": sum(c["tested"] for c in report["counts"].values()),
                                             "wrong": 0}, "Incomplete T4")
    return report


def qualify(args, index):
    from src.select_hybrid import candidate, validate_approval
    report = check_report(args.report, index)
    checks = load(args.checks)
    require(checks["report"] == digest(packed(report)) and isinstance(checks["notes"], str)
            and checks["notes"].strip()
            and packed(checks["checks"]) == packed({k:dict.fromkeys(v, True) for k, v in CHECKS.items()}),
            "Manual checks incomplete or stale")
    final = dict(report, owner=checks)
    report_hash = digest(packed(final))
    proposal = candidate(index, report_hash, final["counts"])
    accepted = dict(proposal, state="approved")
    validate_approval(index, accepted)
    if args.operation == "candidate":
        write(args.out/"evaluation.json", final)
        write(args.out/"approval.candidate.json", proposal)
        print("Review required. Evaluation SHA256:", report_hash)
    else:
        require(io.read_bytes(args.review/"approval.candidate.json", io.MAX_JSON_BYTES) == packed(proposal)
                and io.read_bytes(args.review/"evaluation.json", io.MAX_JSON_BYTES) == packed(final)
                and args.reviewed_sha == report_hash, "Changed report or candidate")
        require(sys.stdin.isatty() and input("Owner only: type APPROVE "+report_hash+"\n") ==
                "APPROVE "+report_hash, "No explicit approval")
        write(args.out/"approval.json", accepted)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    for op, fields in {"targets": [], "leave-out": [],
                       "prepare": ["root", "history", "decisions", "calibration"],
                       "run": ["root", "plan", "truth", "plan-sha"],
                       "candidate": ["report", "checks"],
                       "approve": ["report", "checks", "review", "reviewed-sha"]}.items():
        p = sub.add_parser(op)
        for field in [*fields, "addon", "out"]:
            p.add_argument("--"+field, type=str if field.endswith("-sha") else Path, required=True)
    args = parser.parse_args(argv)
    # All output goes to a wholly new directory. A previous candidate cannot
    # be reused by retrying an earlier run directory in place.
    root = getattr(args, "root", args.addon)
    inputs = [io.safe_path(v) for k,v in vars(args).items() if k!="out" and isinstance(v, Path)]
    args.out = io.safe_path(args.out, missing=True)
    io.check_output(io.safe_path(root), args.out, inputs)
    if args.operation == "prepare":
        require(not io.overlap(io.safe_path(root), io.safe_path(args.history)), "Overlapping history")
    args.out.mkdir()
    master, index = model(args.addon)
    if args.operation == "targets":
        write(args.out/"charts.json", targets(index))
    elif args.operation == "leave-out":
        data = list(exclusion(index))
        write_csv(args.out/"leave_out.csv", list(data[0]), data)
        errors = sum(bool(r["selected_key"]) for r in data)
        print(len(data), "tested;", errors, "wrong")
        return int(bool(errors))
    elif args.operation == "prepare":
        prepare(args, master, index)
    elif args.operation == "run":
        return run(args, master, index)
    else:
        qualify(args, index)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(f"STOP: {error}")
