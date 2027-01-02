"""Rebuild two independent plans and rebind the owner's decisions, never approvals."""
import argparse
from collections import Counter
from itertools import combinations
from pathlib import Path
import sys

from src.select_addon import require
from src.select_hybrid import OLD_ADDON, NEW_ADDON
from tools import select_independent as ev, select_propose as io, select_truth as labels

# code_id() on fc479d06735c49605549281eff20d07ac9ce97cd (LF / CRLF checkouts).
LEGACY = (
    "5d68bed6f42e4150f5ebbe7e72e2cf8f07667f93085d5300c4e3ed7064dce562",
    "8f5e423d7ba41a19b72a2182f17bf33dec8d4c59262d6626f61fe040293f1d23",
)


def identity(obj):
    return ev.digest(ev.packed(obj))


def old_pair(plan, answer, index, practice, sha):
    require(plan["code"] in LEGACY and plan["practice"] is practice
            and plan["header"] == index.header and plan["conditions"] == ev.CONDITIONS
            and identity(plan) == sha, "Old plan binding mismatch")
    charts = ev.targets(index)
    labels.validate(plan, sha, answer, charts)
    require(set(answer["scope"].values()) <= {"exception", "unregistered", "not_physical"},
            "Non-legacy scope")
    ev.validate_exception_scope(charts, answer["scope"])
    if practice:
        require(not answer["scope"] and plan["limits"] is None and len(plan["rows"]) == 370,
                "Expected owner's 370-row practice plan only")


def check_fit(practice, visual, rules, final, charts):
    require(practice["basis"] == final["basis"] and practice["code"] == final["code"]
            and practice["references"] == final["references"], "Practice/final reference mismatch")
    fit = labels.calibrate(practice["rows"], visual["rows"], charts)
    require(fit and list(fit) == final["limits"] and
            identity(rules) == identity(dict(basis=practice["basis"], limits=fit,
                                             rows=practice["rows"], answers=visual["rows"])),
            "Old rules are not the exact fit of the supplied practice review")
    for ids in (lambda p: {Path(s).name for s in p["rows"]},
                lambda p: {r["stamp"] for r in p["rows"].values()},
                lambda p: {r["seal"] for r in p["rows"].values()}):
        require(not ids(practice).intersection(ids(final)), "Practice overlaps final")


def conflicts(chart, evidence, master):
    # Compare observations with the owner's choice, NOT the text search winner.
    if evidence["right_slot"] != chart["slot"] or evidence["right_level"] != chart["level"]:
        return "badge_mismatch_or_missing"
    levels = evidence["levels"]
    if not isinstance(levels, list) or len(levels) != 4 or "level_read" in evidence["reasons"]:
        return "levels_unverified"
    width = 3 if levels[3] is None and chart["slot"] != "APPEND" else 4
    if levels[:width] != list(master["titles"][chart["song"]][3:3+width]):
        return "levels_conflict"
    return None


def compatible(before, after):
    # fixed_t3 is the new policy marker, not a change in chart identity.
    return dict(before, fixed_t3=True) == dict(after, fixed_t3=True)


def transfer(old, answer, new, prior, charts, master):
    """The old labels are input only. No decisions are inferred from recognition."""
    require(new["legacy_basis"] == old["basis"] and new["references"] == old["references"]
            and new["practice"] is old["practice"], "Old reference/calibration/alias mismatch")
    require(old["rows"].keys() == new["rows"].keys(), "Different relative capture set")
    migrated = labels.initial(new, identity(new))
    actions, summary = {}, Counter()
    captured = Counter(d["key"] for s,d in answer["rows"].items() if old["rows"][s]["test"] == "T3")
    for source, prev in answer["rows"].items():
        before, now = old["rows"][source], new["rows"][source]
        require(all(before[k] == now[k] for k in ("seal", "test", "stamp")),
                f"Original changed: {source}")
        dest = migrated["rows"][source]
        proposed = dest["key"]
        key, test = prev["key"], now["test"]
        why = None
        if prev["method"] == "hold":
            why = "previously_deferred"
        elif key not in prior or key not in charts or not compatible(prior[key], charts[key]):
            why = "chart_or_category_changed"
        elif not ev.valid_truth_category(test, key, charts, answer["scope"]):
            why = "wrong_test_or_scope"
        elif test == "T3" and (captured[key] != 1 or answer["scope"].get(key) != "exception"):
            why = "duplicate_or_unconfirmed_exception"
        elif test == "T1" and not prior[key]["registered"]:
            why = "outside_normal_reference"
        elif prev["method"] == "auto" and proposed != key:
            why = "recalculated_conflict"
        else:
            why = conflicts(charts[key], now["evidence"], master)
        if why:
            dest.update(method="hold", key=None, reason=why)
        elif prev["method"] == "manual":
            dest.update(prev)
            if test == "T3":
                migrated["scope"][key] = answer["scope"][key]
        action = why or ("reused" if prev["method"] == "manual" else "recalculated")
        actions[source] = dict(previous=prev, current=dest.copy(), test=test, action=action,
                               proposed=proposed, formal=prior.get(key))
        summary[action] += 1
        summary["changed"] += int(dest["key"] != key)
        summary["pending"] += int(dest["method"] == "hold")
    labels.validate(new, migrated["plan"], migrated, charts)
    ev.validate_exception_scope(charts, migrated["scope"])
    result = dict(old_plan=answer["plan"], old_truth=identity(answer), new_plan=migrated["plan"],
                  new_truth=identity(migrated), before=Counter(d["method"] for d in answer["rows"].values()),
                  after=Counter(d["method"] for d in migrated["rows"].values()),
                  totals=summary, count=len(actions), rows=actions, scope=migrated["scope"],
                  old_scope=answer["scope"], by_test=Counter(a["test"] for a in actions.values()))
    return migrated, result


def rebuild(args, master, index, prior, charts, old, answer, practice):
    stage = "practice" if practice else "final"
    directory = args.out/stage
    directory.mkdir()
    print("Rebuilding:", stage, flush=True)
    # Owner confirmation covers only the frozen original set, not arbitrary future rows.
    scope = dict(confirmed=args.confirm_old_scope,
                 sources={s:r["seal"] for s,r in old["rows"].items()})
    ev.write(directory/"owner-scope.json", scope)
    options = argparse.Namespace(**vars(args))
    options.root = args.practice_root if practice else args.root
    options.rules = None if practice else args.out/"fit/rules.json"
    options.out, options.practice = directory, practice
    options.owner_scope, options.legacy_code = directory/"owner-scope.json", old["code"]
    ev.prepare(options, master, index)
    (directory/"truth.json").rename(directory/"seed-only.json")
    new = ev.load(directory/"plan.json")
    migrated, result = transfer(old, answer, new, prior, charts, master)
    ev.write(directory/"migrated.json", migrated)
    ev.write(directory/"changes.json", result)
    print(stage, result["count"], dict(result["totals"]), flush=True)
    return new, migrated, result


def migrate(args):
    require(args.confirm_old_scope, "Owner must confirm both captures are in the old owned range")
    inputs = [io.safe_path(p) for k,p in vars(args).items() if k != "out" and isinstance(p, Path)]
    roots = [io.safe_path(p) for p in (args.root, args.practice_root, args.history)]
    require(all(not io.overlap(a,b) for a,b in combinations(roots,2)), "Overlapping capture roots")
    args.out = io.safe_path(args.out, missing=True)
    io.check_output(roots[0], args.out, inputs)
    require(not any(p.is_file() and args.out.is_relative_to(p.parent)
                    for p in (io.safe_path(f) for f in (args.plan, args.truth, args.rules,
                                                        args.practice_plan, args.practice_truth))),
            "Keep output outside old work directories")
    _, reference = ev.model(args.reference_addon)
    master, index = ev.model(args.addon)
    require(reference.header["addon_sha256"] == OLD_ADDON and index.header["addon_sha256"] == NEW_ADDON
            and reference.charts == index.charts, "Expected exact old/new chart pair")
    prior, charts = ev.targets(reference), ev.targets(index)
    practice, visual = ev.load(args.practice_plan), ev.load(args.practice_truth)
    final, truth, rules = ev.load(args.plan), ev.load(args.truth), ev.load(args.rules)
    old_pair(practice, visual, reference, True, visual["plan"])
    old_pair(final, truth, reference, False, args.plan_sha)
    check_fit(practice, visual, rules, final, prior)
    args.out.mkdir()
    rebuilt, answers, first = rebuild(args, master, index, prior, charts, practice, visual, True)
    if args.reviewed_practice:
        reviewed = ev.load(args.reviewed_practice)
        labels.validate(rebuilt, answers["plan"], reviewed, charts)
        require(not reviewed["scope"] and all(
            d == visual["rows"][source] and d["method"] == "manual" and prior[d["key"]]["registered"]
            for source, d in reviewed["rows"].items()), "Reconfirm original practice labels only")
        first["reconfirmed_sha256"] = identity(reviewed)
        answers = reviewed
    else:
        require(not first["totals"]["pending"], "Review practice/changes.json before refit")
    # Never use final captures or their answers for fit.
    limits = labels.calibrate(rebuilt["rows"], answers["rows"], charts)
    require(limits and list(limits) == rules["limits"], "Calibration drift: independent review required")
    fit = dict(basis=rebuilt["basis"], limits=limits, rows=rebuilt["rows"], answers=answers["rows"])
    (args.out/"fit").mkdir()
    ev.write(args.out/"fit/rules.json", fit)
    _, _, second = rebuild(args, master, index, prior, charts, final, truth, False)
    second["gui_expected"] = 433
    second["count_difference"] = second["count"] - 433
    ev.write(args.out/"migration.json", dict(practice=first, final=second, old_rules=identity(rules),
                                            new_rules=identity(fit), code=ev.code_id()))
    print("Owner GUI count 433; supplied", second["count"], "delta", second["count_difference"],
          "inherited T3", len(second["scope"]), "Review migration.json; not approved.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "history", "decisions", "calibration", "addon", "reference-addon",
                  "practice-root", "practice-plan", "practice-truth", "rules", "plan", "truth", "out"):
        p.add_argument("--"+field, type=Path, required=True)
    p.add_argument("--plan-sha", required=True)
    p.add_argument("--confirm-old-scope", action="store_true", required=True)
    p.add_argument("--all-order", type=Path)
    p.add_argument("--reviewed-practice", type=Path)
    migrate(p.parse_args(argv))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError) as error:
        sys.exit(f"STOP: {error}")
