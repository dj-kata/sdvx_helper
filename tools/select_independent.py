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
from time import perf_counter_ns, perf_counter

from tools import select_truth as labels

from src.select_addon import SLOTS, parse, require, valid_hash
from src.select_ahash16 import select_hash
from src.select_addon import EXCEPTION_RADIUS as RADIUS, exception_applies
from src.select_hybrid import DEFAULT, OLD_ADDON, NEW_ADDON, limited_keys, coverage_record
from tools import select_propose as io
from tools.select_capture import capture_digest
from tools.select_collection_capture import BOXES, Catalog, load_calibration
from tools.select_propose_image import (LEGACY_BOX, tab_measure)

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
    paths = [Path(__file__), Path(labels.__file__), io.REPO / "tools/select_truth_ui.py", *sorted((io.REPO / "src").glob("select_*.py")),
             io.REPO / "src/songinfo.py", io.REPO / "src/screen_reader.py",
             io.REPO / "tools/select_propose_image.py",
             *[io.REPO / "tools" / f"select_{name}.py" for name in
               ("migrate", "supplement", "levels", "collection_capture", "contributor", "propose")]]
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
    groups = defaultdict(list)
    for name, group, _ in index.groups:
        if exception_applies(group, index.condition):
            for song in group["songs"]:
                groups[song].append(name)
    restricted = index.header["addon_sha256"] == NEW_ADDON
    shared = set(limited_keys(index)) if restricted else set()
    targets = {}
    for key, chart in index.charts.items():
        song = chart["song"]
        registered = key in index.slots[chart["slot"]]
        candidates = sorted(groups[song]) if not registered else []
        targets[key] = dict(chart, fixed_t3=restricted and bool(candidates), can_defer=key in shared, group=candidates[0] if candidates else None,
                            groups=candidates,
                            exception_scope="candidate" if candidates else None,
                            test="T3" if candidates else "T2" if song in FOCUS else "",
                            registered=registered)
    require(set(FOCUS) <= {x["song"] for x in targets.values()}, "Recheck focus titles")
    return targets


def validate_exception_scope(charts, scope):
    """Keys are independently confirmed by owner, not inferred from recognition."""
    require(isinstance(scope, dict) and all(
        k in charts and not charts[k]["registered"] and charts[k]["test"] == "T3"
        and (v in ("exception", "unregistered", "not_physical")
             or v == "not_owned" and charts[k].get("can_defer"))
        and (not charts[k].get("fixed_t3") or v in ("exception", "not_owned"))
        for k, v in scope.items()),
        "Invalid exception scope")
    if "not_owned" in scope.values():
        keys = {k for k,c in charts.items() if c.get("can_defer")}
        require(len(keys) == 24 and keys == {k for k,v in scope.items() if v=="not_owned"},
                "All 24 shared_c charts must be confirmed together")
    return scope


def valid_truth_category(test, key, charts, scope):
    chart = charts[key]
    if scope.get(key) in ("not_physical", "not_owned"):
        return False
    return (test == "T1"
            or test in ("T2", "T3") and chart["test"] == test
            or test == "T4" and not chart["registered"] and not chart["group"])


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


def reference(history, decisions, master, charts, *, strict=False):
    refs = labels.References(master, charts)
    approved = load(decisions)
    manifest = decisions.with_name("export.json")
    observations = {}
    if manifest.exists():
        export = load(manifest)
        require(export["decisions"] == approved, "Mismatched decision export")
        observations = export["observations"]
        if strict:
            require(export["synthetic"] is False and export["identity"]["master"]["master"] ==
                    digest(io.MASTER.read_bytes()) and observations, "Wrong reference export")
    folders = sorted(io.discover(history))
    if strict:
        require(len(folders) == 7017 and len({f.name for f in folders}) == 7017,
                "Old ALL is missing captures or has duplicate IDs")
    for i, folder in enumerate(folders, 1):
        progress("history", i, len(folders))
        refs.ids.add(folder.name)
        source = folder.relative_to(history).as_posix()
        if (folder/"meta.json").is_file():
            refs.stamps.add(load(folder/"meta.json").get("captured_at"))
        row = approved.get(source, {})
        if row.get("status") not in {"approved", "example"}:
            continue
        require(row["key"] in charts, "Unknown reference key")
        if row["status"] == "approved":
            require(row.get("stable_normal") is True, "Unconfirmed normal reference")
        raw = {p.name: io.read_bytes(p, io.MAX_PNG_BYTES) for p in sorted(folder.glob("*.png"))}
        require(capture_digest(raw.items()) == row["digest"], "Prior approval source mismatch")
        parts = {k: io.decode_png(raw[k+".png"], io.SIZES[k+".png"]) for k in ("title", "title_right")}
        if strict:
            from tools.select_levels import matches, physical_levels
            obs = observations[source]
            chart = charts[row["key"]]
            meta_path = folder/"meta.json"
            require(not obs["invalid"] and obs["song"] == chart["song"] and obs["slot"] == chart["slot"]
                    and matches(physical_levels(obs["slot"], obs["levels"], obs["blank_fourth"] is True),
                                list(master["titles"][chart["song"]][3:7]))
                    and (not obs.get("meta_sha256") or digest(io.read_bytes(meta_path, io.MAX_JSON_BYTES))
                         == obs["meta_sha256"]), "Reference evidence mismatch")
        if observations:
            require(observations[source]["digest"] == row["digest"], "Alias source mismatch")
            row = dict(row, alias=observations[source].get("alias"))
        refs.add(source, row, parts)
    require({s for s,d in approved.items() if d["status"] in ("approved","example")} <= refs.files.keys(),
            "Approved capture missing")
    refs.freeze()
    refs.decision_id = labels.fingerprint(approved)
    return refs


def original_hash(root, source):
    folder = root/source
    require(io.safe_path(folder).is_relative_to(io.safe_path(root)), "Invalid source")
    return digest(packed({n:digest(io.read_bytes(folder/n, io.MAX_JSON_BYTES))
                          for n in ["meta.json", *(key+".png" for key in BOXES)]}))


def split_reference(args, index):
    path = getattr(args, "reference_addon", None)
    if path is None:
        require(not getattr(args, "owner_scope", None), "Scope without reference")
        return index
    old = model(path)[1]
    require(old.header["addon_sha256"] == OLD_ADDON and index.header["addon_sha256"] == NEW_ADDON
            and old.header["master"] == index.header["master"] and old.charts == index.charts
            and all(old.slots[k].items() <= index.slots[k].items() for k in SLOTS)
            and all(g in index.groups for g in old.groups), "Incompatible reference and evaluation masters")
    return old


def prepare(args, master, index):
    start = perf_counter()
    charts = targets(index)
    ref = split_reference(args, index)
    ref_charts = targets(ref)
    split = ref is not index
    refs = reference(args.history, args.decisions, master, ref_charts, strict=split)
    scope = getattr(args, "owner_scope", None)
    if split:
        manifest = args.decisions.with_name("export.json")
        require(refs.complete and len(refs.ids)==7017
                and {k for k,c in ref_charts.items() if c["registered"]} <= {v["key"] for v in refs.files.values()}
                and len({c["song"] for c in ref_charts.values() if c["registered"] or c["group"]})==1895
                and all(ref_charts[v["key"]]["registered"] or ref_charts[v["key"]]["group"]
                        for v in refs.files.values()),
                "Incomplete old ALL references or export")
        if isinstance(scope, Path):
            scope = load(scope)
        require(isinstance(scope, dict) and scope.get("confirmed") is True and
                isinstance(scope.get("sources"), dict), "Confirm old owner scope first")
    cal = load_calibration(args.calibration)
    order = load(args.all_order) if args.all_order else None
    if order is not None:
        require(isinstance(order,list) and order and all(s in master["titles"] for s in order),
                "Unknown ALL order")
    basis_inputs = [refs.files, refs.decision_id, sorted(refs.aliases), cal["identity"], order, ref.header]
    context = dict(reference=ref.header, evaluation=index.header, calibration=cal["identity"],
                   decisions=refs.decision_id, order=order)
    if split:
        context.update(export_sha256=digest(io.read_bytes(manifest, io.MAX_JSON_BYTES)),
                       owner_range="old_ALL", reference_count=7017)
    basis = labels.fingerprint([*basis_inputs, context, code_id()])
    limits = None
    if args.rules:
        require(not args.practice, "Do not train and evaluate together")
        rules = load(args.rules)
        limits = labels.calibrate(rules["rows"], rules["answers"], charts)
        require(rules["basis"] == basis and limits and list(limits) == rules["limits"],
                "Stale or unqualified calibration")
        for source, old in rules["rows"].items():
            refs.ids.add(Path(source).name)
            refs.stamps.add(old["stamp"])
    rows = {}
    originals = {}
    reference_seconds = perf_counter()-start
    for source, test, stamp, seal, parts in capture_rows(args.root):
        require(stamp not in refs.stamps and Path(source).name not in refs.ids, "Previous capture reused")
        require(not args.practice or test == "T1", "Practice uses T1 only")
        originals[source] = original_hash(args.root, source)
        evidence = refs.measure(parts, cal)
        if split and scope["sources"].get(source) != seal:
            evidence["reasons"].append("outside_confirmed_owner_range")
        auto, hold = labels.decide(evidence, limits)
        if test != "T1" or args.practice:
            auto, hold = None, ["manual_required", *hold]
        rows[source] = dict(seal=seal, stamp=stamp, test=test, auto=auto, evidence=evidence, hold=hold)
    labels.check_order(rows, order)
    plan = dict(header=index.header, code=code_id(), conditions=CONDITIONS, basis=basis,
                practice=args.practice, limits=limits, references=refs.files, rows=rows)
    plan.update(context=context, originals=originals,
                rules_sha256=digest(packed(rules)) if args.rules else None)
    if split:
        plan["owner_scope"] = scope
        if getattr(args, "legacy_code", None):
            plan["legacy_basis"] = labels.fingerprint([*basis_inputs, args.legacy_code])
    sha = digest(packed(plan))
    summary = labels.summary(rows)
    summary.update(common_badge_levels_exact_ms=refs.common_ns/1e6,
                   additional_text_rank_checks_ms=refs.rank_ns/1e6,
                   reference_seconds=reference_seconds, seconds=perf_counter()-start, reference_charts=len(refs.verified),
                   reference_songs=len({s[0] for s in refs.samples}), complete=refs.complete)
    write(args.out/"plan.json", plan)
    write(args.out/"truth.json", labels.initial(plan, sha))
    write(args.out/"charts.json", charts)
    write(args.out/"coverage.json", summary)
    comparison(args.out, rows)
    print(summary)
    print("plan SHA-256", sha)


def comparison(out, rows, answers=None, limits=None):
    records = []
    for source, r in rows.items():
        e = r["evidence"]
        top = e["top"]
        proposed, why = labels.decide(e, limits) if limits else (r["auto"],r["hold"])
        actual = answers[source]["key"] if answers else None
        records.append(dict(source=source, test=r["test"], old=e["old"], proposed=proposed,
                            first=e["candidate"], score=top[0]["cosine"] if top else None,
                            runner=top[1]["song"] if len(top)>1 else None, gap=e["gap"],
                            hold=" / ".join(why), order=e["order"],
                            old_wrong=bool(e["old"] and actual != e["old"]) if actual else None,
                            proposed_wrong=bool(proposed and actual != proposed) if actual else None))
    write_csv(out/"comparison.csv",list(records[0]),records)


def checked(args, index, charts):
    plan, answer = load(args.plan), load(args.truth)
    require(plan["header"] == index.header and plan["code"] == code_id()
            and plan["conditions"] == CONDITIONS and digest(packed(plan)) == args.plan_sha,
            "Wrong plan or truth set")
    truth = labels.validate(plan, args.plan_sha, answer, charts)
    validate_exception_scope(charts, answer["scope"])
    for source, key in truth.items():
        if key:
            require(valid_truth_category(plan["rows"][source]["test"], key, charts, answer["scope"]),
                    "Captured chart contradicts scope")
            if answer["rows"][source]["method"] == "auto" and "owner_scope" in plan:
                require(plan["owner_scope"]["sources"].get(source) == plan["rows"][source]["seal"]
                        and key in {r["key"] for r in plan["references"].values()},
                        "Automatic label outside reference")
    return plan, answer, truth


def review_or_calibrate(args, master, index):
    charts = targets(index)
    plan, answer, truth = checked(args, index, charts)
    if args.operation == "review":
        from tools.select_truth_ui import review
        return review(args, plan, answer, charts, master)
    require(plan["practice"], "Never calibrate on final data")
    rows = plan["rows"]
    limits = labels.calibrate(rows, answer["rows"], charts)
    stats = labels.summary(rows, answer["rows"], limits, charts)
    stats.update(limits=limits, calibration_only=True)
    write(args.out/"comparison.json", stats)
    comparison(args.out, rows, answer["rows"], limits)
    print(stats)
    if not limits:
        print("No qualified text rule; suggestions only")
        return 1
    write(args.out/"rules.json", dict(basis=plan["basis"], limits=limits, rows=rows, answers=answer["rows"]))
    return 0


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
    if not charts[truth]["registered"] or test == "T4":
        return "wrong" if key else "expected_hold"
    return "correct" if key == truth else "wrong" if key else "held"


def compare(row):
    if row["outcome"] in {"expected_hold", "unconfirmed"}:
        return ""
    before = ("unrecognized" if not row["legacy_key"] else
              "correct" if row["legacy_key"] == row["truth"] else "wrong")
    return before + "->" + row["outcome"]


def summarize(rows, charts, excluded, *, exception_scope=None):
    exception_scope = validate_exception_scope(charts, exception_scope or {})
    counts = {slot: dict(tested=0, distinct=0, correct=0, held=0, wrong=0,
                         exception_wrong=0, unknown_wrong=0) for slot in SLOTS}
    covered = defaultdict(set)
    reasons = []
    detected = Counter()
    for row in rows:
        test, truth = row["test"], row["truth"]
        if not truth:
            reasons.append("unconfirmed")
            continue
        chart = charts[truth]
        slot = chart["slot"]
        current = counts[slot]
        outcome = row["outcome"]
        if test == "T3":
            if chart.get("fixed_t3") and row.get("slot", slot) != slot:
                reasons.append("exception_slot_mismatch")
            scope = exception_scope.get(truth)
            if scope not in ("exception", "unregistered"):
                reasons.append("unconfirmed_exception_scope")
            elif scope == "exception":
                # Distance-only or uncertain-slot hold is not a sample detection.
                # A different group's sample is not the expected group either.
                match = row["reason"] == "title_required" and row.get("exception") in chart["groups"]
                detected["sample_detected" if match else "other"] += 1
                if not match:
                    reasons.append("exception_sample_not_detected")
            elif scope == "unregistered":
                detected["unregistered"] += 1
        if exception_scope.get(truth) in ("not_physical", "not_owned"):
            reasons.append("captured_excluded_chart")
        if outcome == "wrong":
            reasons.append("wrong")
        if test == "T1" and chart["registered"]:
            current["tested"] += 1
            current[outcome] += 1
            current["unknown_wrong"] += int(bool(row["excluded_key"]))
        elif test == "T2" and outcome not in ("correct", "expected_hold"):
            reasons.append("focus_not_correct")
        elif test in ("T3", "T4") or not chart["registered"]:
            current["exception_wrong" if exception_scope.get(truth) == "exception" else "unknown_wrong"] += int(outcome == "wrong")
        if test != "T1" or chart["registered"]:
            covered[test].add(truth)
    for test in ("T2", "T3"):
        if not {k for k, v in charts.items() if v["test"] == test and
                (v["registered"] if test == "T2" else exception_scope.get(k) not in ("not_physical", "not_owned"))
                } <= covered[test]:
            reasons.append("incomplete_"+test)
    if {k for k, v in charts.items() if v["test"] == "T3"} != set(exception_scope):
        reasons.append("unconfirmed_exception_scope")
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
                exception_detections=dict(detected),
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


def check_list(report):
    checks = {k:list(v) for k,v in CHECKS.items()}
    if report.get("coverage"):
        checks["T3"].append("shared_c_24_not_owned_list_and_jpeg6_confirmed"
                            if report["coverage"]["not_owned"] else "shared_c_24_physical_verified")
    return checks


def coverage(index, scope, supplement):
    limited = "not_owned" in scope.values()
    require(limited == bool(supplement), "Supplement required only for not_owned")
    if index.header["addon_sha256"] != NEW_ADDON:
        require(not limited, "Wrong limited addon")
        return None, None
    record = coverage_record(index, limited)
    if limited:
        from tools.select_supplement import verify
        require(record["not_owned_keys"] == sorted(k for k,v in scope.items() if v=="not_owned"),
                "Unexpected limited scope")
        return record, verify(supplement, index)
    return record, None


def verify_originals(args, report, index):
    """Re-open the exact owner truth and captures, not only exported measurements."""
    require(all(getattr(args, k, None) for k in ("plan","truth","root","plan_sha")),
            "Supply original plan, plan-sha, truth and root")
    plan, answer, truth = checked(args, index, targets(index))
    require(not plan["practice"] and report["plan_sha256"] == args.plan_sha
            and report["truth_sha256"] == digest(packed(answer))
            and report["context"] == plan["context"] and report["exception_scope"] == answer["scope"]
            and report["label_summary"] == labels.summary(plan["rows"], answer["rows"], charts=targets(index))
            and report["manual"] == sum(r["method"]=="manual" for r in answer["rows"].values()),
            "Changed evaluation inputs")
    expected_missing = [c for c in targets(index).values() if c["test"]=="T2" and not c["registered"]]
    require(report["missing_physical"] == expected_missing, "Changed T2 registration scope")
    raw = io.read_bytes(args.report/"evaluation.csv", io.MAX_JSON_BYTES)
    require(digest(raw) == report["files"]["evaluation.csv"], "Changed rows")
    rows = {r["source"]:r for r in csv.DictReader(StringIO(raw.decode("utf-8-sig")))}
    require(rows.keys() == truth.keys(), "Incomplete original set")
    for source, test, stamp, seal, parts in capture_rows(args.root):
        r = rows.pop(source)
        _, tabs = tab_measure(parts["levels"])
        sums = tabs["rgb_sums"]
        require(r["seal"] == seal == plan["rows"][source]["seal"] and r["captured_at"] == stamp
                and r["test"] == test and r["truth"] == truth[source]
                and original_hash(args.root, source) == plan["originals"][source]
                and r["hash16"] == format(select_hash(parts["jacket"]), "064x")
                and r["slot"] == list(SLOTS)[sums.index(max(sums))]
                and int(r["margin"]) == max(sums)-sorted(sums)[-2], "Changed capture inputs")
    require(not rows, "Removed capture inputs")


def run(args, master, index):
    from src.select_hybrid import evaluate
    from src.songinfo import SongDatabase
    charts = targets(index)
    plan, answer, truth = checked(args, index, charts)
    require(not plan["practice"], "Practice is not an evaluation")
    exception_scope = answer["scope"]
    if args.exception_scope:
        require(load(args.exception_scope) == exception_scope, "Unbound exception scope")
    record, auxiliary = coverage(index, exception_scope, getattr(args, "supplement", None))
    songs, _ = SongDatabase.__new__(SongDatabase)._build_song_cache(master)
    rows = []
    for source, test, stamp, seal, parts in capture_rows(args.root):
        r = plan["rows"][source]
        require(r["seal"] == seal and r["test"] == test
                and plan["originals"][source] == original_hash(args.root, source), "Capture changed since plan")
        value, row = recognize(index, songs, parts)
        key = truth[source]
        excluded = {}
        if key is not None:
            require(key in charts, "Invalid ground truth key")
            chart = charts[key]
            require(valid_truth_category(test, key, charts, exception_scope),
                    f"Wrong truth category: {source}")
            if test == "T1" and chart["registered"]:
                excluded = evaluate(index, value, row["slot"], row["margin"],
                                    exclude_song=chart["song"])
        row.update(source=source, captured_at=stamp, seal=seal, test=test, truth=key,
                   truth_slot=charts[key]["slot"] if key else None,
                   expected_group=charts[key]["group"] if key else None,
                   manual=answer["rows"][source]["method"]=="manual",
                   truth_method=answer["rows"][source]["method"],
                   truth_reason=answer["rows"][source]["reason"],
                   outcome=classify(test, key, row, charts),
                   excluded_key=excluded.get("selected_key"), excluded_reason=excluded.get("reason"))
        row["change"] = compare(row)
        del row["leaders"], row["exceptions"]
        rows.append(row)
    require(len(rows) == len(truth), "Captures missing since plan")
    leave_out = list(exclusion(index))
    wrong = Counter(r["slot"] for r in leave_out if r["selected_key"])
    report = summarize(rows, charts, wrong, exception_scope=exception_scope)
    report.update(coverage=record, supplement=auxiliary, context=plan["context"],
                  exception_scope=exception_scope, header=index.header, code=code_id(), commit=head(), conditions=CONDITIONS,
                  plan_sha256=args.plan_sha, truth_sha256=digest(packed(answer)),
                  label_summary=labels.summary(plan["rows"], answer["rows"], charts=charts),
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
    checks = {k:dict.fromkeys(names, False) for k, names in check_list(report).items()}
    write(args.out/"checks.json", dict(checks=checks, notes="", report=digest(packed(report))))
    print(report["blockers"] or "Numeric checks passed; manual checks pending.")
    return int(bool(report["blockers"]))


def recount(report, files, index):
    """Re-score all decisions, not just the displayed totals or the CSV labels."""
    from src.select_hybrid import evaluate
    charts = targets(index)
    exception_scope = validate_exception_scope(charts, report["exception_scope"])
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
        require(valid_truth_category(test, key, charts, exception_scope), "Wrong truth category")
        require(row["truth_method"]=="manual" or (test=="T1" and row["truth_method"]=="auto"),
                "Unconfirmed manual row")
        truth[source] = dict(key=key, method=row["truth_method"], reason=row["truth_reason"], seal=row["seal"])
        chart = charts[key]
        require(chart["slot"] == row["truth_slot"] and row["slot"] in SLOTS, "Wrong slot")
        value = int(row["hash16"], 16)
        margin = int(row["margin"])
        require(0 <= value < 1<<256 and 0 <= margin <= 62*12*3*255, "Invalid measurements")
        decision = evaluate(index, value, row["slot"], margin)
        require((decision["selected_key"] or "") == row["selected_key"]
                and decision["reason"] == row["reason"]
                and (decision["exception"] or "") == row["exception"]
                and classify(test, key, row, charts) == row["outcome"]
                and compare(row) == row["change"], "Decision mismatch")
        if test == "T1" and chart["registered"]:
            excluded = evaluate(index, value, row["slot"], margin, exclude_song=chart["song"])
            require(not row["excluded_key"] and not excluded["selected_key"]
                    and row["excluded_reason"] == excluded["reason"], "T4 capture mismatch")
        row["ms"] = float(row["ms"])
        require(math.isfinite(row["ms"]) and row["ms"] >= 0, "Invalid timing")
    require(report["truth_sha256"] == digest(packed(dict(plan=report["plan_sha256"], scope=exception_scope, rows=truth))), "Truth list changed")
    for field, actual_value in summarize(rows, charts, Counter(), exception_scope=exception_scope).items():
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
    record, auxiliary = coverage(index, report["exception_scope"], getattr(args, "supplement", None))
    require(packed(record) == packed(report["coverage"]) and packed(auxiliary) == packed(report["supplement"]),
            "Changed supplemental evidence")
    if record:
        verify_originals(args, report, index)
    checks = load(args.checks)
    require(set(checks) == {"report","notes","checks"} and checks["report"] == digest(packed(report)) and isinstance(checks["notes"], str)
            and checks["notes"].strip()
            and packed(checks["checks"]) == packed({k:dict.fromkeys(v, True) for k, v in check_list(report).items()}),
            "Manual checks incomplete or stale")
    final = dict(report, owner=checks)
    report_hash = digest(packed(final))
    proposal = candidate(index, report_hash, final["counts"], limited=auxiliary is not None)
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
                       "review": ["root", "history", "plan", "truth", "plan-sha"],
                       "calibrate": ["plan", "truth", "plan-sha"],
                       "run": ["root", "plan", "truth", "plan-sha"],
                       "candidate": ["report", "checks"],
                       "approve": ["report", "checks", "review", "reviewed-sha"]}.items():
        p = sub.add_parser(op)
        if op == "prepare":
            p.add_argument("--reference-addon", type=Path)
            p.add_argument("--owner-scope", type=Path)
            p.add_argument("--rules", type=Path)
            p.add_argument("--practice", action="store_true")
            p.add_argument("--all-order", type=Path)
        if op in ("candidate", "approve", "run"):
            p.add_argument("--supplement", type=Path)
        if op in ("candidate", "approve"):
            for name in ("plan", "root", "truth", "plan-sha"):
                p.add_argument("--"+name, type=str if name.endswith("-sha") else Path)
        if op == "run":
            p.add_argument("--exception-scope", type=Path)
        for field in [*fields, "addon", "out"]:
            p.add_argument("--"+field, type=str if field.endswith("-sha") else Path, required=True)
    args = parser.parse_args(argv)
    # All output goes to a wholly new directory. A previous candidate cannot
    # be reused by retrying an earlier run directory in place.
    root = getattr(args, "root", None) or args.addon
    inputs = [io.safe_path(v) for k,v in vars(args).items() if k!="out" and isinstance(v, Path)]
    args.out = io.safe_path(args.out, missing=True)
    io.check_output(io.safe_path(root), args.out, inputs)
    if args.operation in ("prepare", "review"):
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
    elif args.operation in ("review","calibrate"):
        return review_or_calibrate(args, master, index)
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
