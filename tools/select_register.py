"""Local-only review and merge. Run with python -m tools.select_register."""

import argparse
import bz2
import json
import os
import pickle
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from itertools import combinations
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from src.select_addon import (
    catalog,
    different_fields,
    exception_conflicts,
    exception_errors,
    read,
    require,
    validate,
)
from src.select_ahash16 import ALGORITHM, registration_hash
from tools.select_levels import physical_levels, matches
from tools.select_capture import MASTER, capture_digest

NEAR = 16


def write(path, data, check=None):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
    try:
        temp.write_text(
            json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf8",
        )
        if check:
            check(read(temp))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest() if path.exists() else None


def recover_update(output, ledger):
    """An atomic rename consumes the staged file, even for byte-identical output."""
    journal = output.with_suffix(".transaction")
    staged = output.with_suffix(".next")
    if not journal.exists():
        return
    update = read(journal)
    pending = staged.exists()
    expected = update["before"] if pending else update["after"]
    require(fingerprint(output) == expected, "復旧中に addon.json の変更を検出しました")
    if pending:
        previous = update["ledger"]
        if previous is None:
            ledger.unlink(missing_ok=True)
        elif fingerprint(ledger) != sha256(bytes.fromhex(previous)).hexdigest():
            with NamedTemporaryFile(dir=ledger.parent, delete=False) as file:
                backup = Path(file.name)
            try:
                backup.write_bytes(bytes.fromhex(previous))
                os.replace(backup, ledger)
            finally:
                backup.unlink(missing_ok=True)
    journal.unlink()
    staged.unlink(missing_ok=True)


def publish(output, data, ledger, history, header, charts):
    staged = output.with_suffix(".next")
    journal = output.with_suffix(".transaction")
    write(staged, data, lambda obj: validate(obj, header, charts))
    write(
        journal,
        {
            "before": fingerprint(output),
            "after": fingerprint(staged),
            "ledger": ledger.read_bytes().hex() if ledger.exists() else None,
        },
    )
    try:
        if history is not None:
            write(ledger, history)
        os.replace(staged, output)
    except OSError:
        recover_update(output, ledger)
        raise
    journal.unlink()


def scan_capture(folder, root):
    """Read one capture exactly as PR1 does, without registration writes."""
    from tools import select_propose as proposal
    if proposal.is_manual_path(folder, root):
        row = {"status": "pending", "source": folder.relative_to(root).as_posix(),
               "digest": None, "missing_titles": [], "capture_only": True}
        try:
            require(folder.relative_to(root).parts == (proposal.MANUAL_DIR, folder.name),
                    "misplaced manual capture")
            images, meta, payloads, meta_bytes = proposal.manual_record(folder)
            row.update(digest=proposal.manual_digest(payloads, meta_bytes),
                       hash=registration_hash(images["jacket"]),
                       observed_slot=meta["observed_slot"], observed_levels=meta["observed_levels"])
        except (OSError, ValueError, KeyError, TypeError, UnicodeError, Image.DecompressionBombError):
            row["error"] = "invalid manual capture"
        return row
    files = sorted(folder.glob("*.png"))
    digest = capture_digest((path.name, path.read_bytes()) for path in files)
    source = folder.relative_to(root).as_posix()
    row = {
        "status": "pending",
        "source": source,
        "digest": digest,
        "missing_titles": [
            n
            for n in ("title.png", "title_right.png")
            if not (folder / n).is_file()
        ],
    }
    try:
        require(not proposal.has_manual_files(folder), "misplaced manual capture")
        with Image.open(folder / "jacket.png") as image:
            if image.format != "PNG":
                raise ValueError("expected PNG")
            row["hash"] = registration_hash(image)
        meta = folder / "meta.json"
        if meta.exists():
            flags = read(meta)
            require(isinstance(flags, dict), "invalid meta")
            require(not any(k in flags for k in ("capture_only", "requires_manual_link")),
                    "unsupported manual marker")
            if (
                any(
                    flags.get(k)
                    for k in ("transition", "switching", "in_transition")
                )
                or flags.get("stable") is False
            ):
                raise ValueError("transition")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        row["error"] = str(exc)
        row.pop("hash", None)
    return row


def scan(root, work):
    # Match PR5's lexical absolute path so OS/Pillow error strings agree.
    # Do not resolve links or silently select a different input through "..".
    absolute_root = Path(os.path.abspath(root))
    if ".." in root.parts:
        require(root.samefile(absolute_root), "capture root changes under path normalization")
    root = absolute_root
    from tools import select_propose as proposal
    # Preserve ordinary scan semantics, but enumerate the isolated manual
    # namespace explicitly; invalid/missing records cannot acquire a hash.
    return [scan_capture(folder, root) for folder in sorted(proposal.discover(root))
            if folder.is_dir() or proposal.is_manual_path(folder, root)]


def render_review(root, work, rows, errors, counts):
    summary = "出力停止：" + " / ".join(errors) if errors else "競合なし"
    html = [
        '<meta charset="utf-8"><title>Select review</title>',
        (
            "<style>body{font:16px sans-serif}td{vertical-align:top;border-top:1px solid #aaa}"
            "td:first-child{max-width:32em;overflow-wrap:anywhere}figure{margin:8px}</style>"
        ),
        "<h1>今回の確認結果</h1><p>addon.json は最終正常版です。</p>",
        f"<p>{escape(summary)}</p>",
        "<details><summary>枠別集計</summary><pre>",
        escape(json.dumps(counts, indent=2)),
        "</pre></details><table>",
    ]
    for row in rows:
        images = []
        for path in sorted((root / row["source"]).glob("*.png")):
            images.append(
                f'<figure><img height="96" src="{escape(path.resolve().as_uri())}"><figcaption>{escape(path.name)}</figcaption></figure>'
            )
        html.append(
            "<tr><td>"
            + "<br>".join(escape(f"{key} = {value}") for key, value in row.items())
            + "</td><td>"
            + "</td><td>".join(images)
            + "</td></tr>"
        )
    (work / "review.html").write_text("".join(html) + "</table>", encoding="utf8")


def approved(rows, decisions, charts):
    by_source = {r["source"]: r for r in rows}
    for source, d in decisions.items():
        row = by_source[source]
        require(
            d["digest"] == row["digest"] and d["key"] in charts,
            "stale review or unknown key",
        )
        row.update(key=d["key"], status=d["status"])
        if row.get("capture_only"):
            from src.select_addon import SLOTS
            chart = charts[d["key"]]
            levels = {c["slot"]: c["level"] for c in charts.values()
                      if c["song"] == chart["song"]}
            require(d["status"] == "approved" and d.get("manual") is True
                    and d.get("capture_only") is True
                    and isinstance(d.get("reason"), str) and d["reason"].strip()
                    and row.get("digest") is not None
                    and row.get("observed_slot") == chart["slot"]
                    and matches(physical_levels(chart["slot"], row.get("observed_levels"),
                                                row.get("blank_fourth", False)),
                                [levels.get(slot) for slot in SLOTS]),
                    "manual capture requires individual approval and exact chart")
        else:
            require("capture_only" not in d and "manual" not in d,
                    "manual decision does not match a manual record")
        if d["status"] == "approved":
            require(
                d.get("stable_normal") is True and "hash" in row,
                "confirm stable normal jacket",
            )
            yield d["key"], row["hash"]
        else:
            require(d["status"] in ("pending", "rejected", "example"), "unknown status")


def check_history(history, rows, decisions, previous):
    """Only explicit decisions change a source. Missing rows never retract approvals."""
    errors = []
    for row in rows:
        source = row["source"]
        digest = row["digest"]
        prior = history.get(source, {})
        # A title reshoot changes the review digest, not the approved chart.
        old_keys = set(prior.values())
        if source not in decisions:
            # Another collection can reuse a relative name for a different jacket.
            old_keys = (
                {k for k in old_keys if previous.get(k) == row.get("hash")}
                if row.get("exceptions")
                else set()
            )
        if row["status"] == "approved":
            old_keys.discard(row["key"])
        if old_keys:
            reason = (
                f"{source}: 承認済み {', '.join(sorted(old_keys))} → "
                f"{row['status']} {row.get('key', '')}。旧作業先を保存し、"
                "新規作業先で承認を再確認して外部提出物と再統合してください"
            )
            row.update(reason=reason, previous_keys=sorted(old_keys))
            errors.append(reason)
        elif row["status"] == "approved":
            history[source] = {digest: row["key"]}
    return errors


def merge(values, groups, charts, *, confirmed=None, diagnostics=None):
    candidates = defaultdict(set)
    reverse = defaultdict(set)
    for key, value in values:
        candidates[key].add(value)
        reverse[value].add(key)
    conflicts = {k for k, v in candidates.items() if len(v) > 1}
    for keys in reverse.values():
        if len({charts[k]["song"] for k in keys}) > 1:
            conflicts.update(keys)
    pairs = ((key, value) for value, keys in reverse.items() for key in keys)
    for key, name, reason in exception_conflicts(pairs, groups, confirmed):
        conflicts.add(key)
        if diagnostics is not None:
            diagnostics.append(f"exception conflict {key} / {name}: {reason}")
    near = []
    numbers = {h: int(h, 16) for h in reverse}
    for a, b in combinations(numbers, 2):
        distance = (numbers[a] ^ numbers[b]).bit_count()
        if distance <= NEAR:
            for left in reverse[a]:
                for right in reverse[b]:
                    if charts[left]["song"] != charts[right]["song"]:
                        near.append([distance, left, right])
    return {k: sorted(v) for k, v in candidates.items()}, conflicts, sorted(near)


def manual_conflicts(rows, values, groups, charts):
    """Preserve PR5's near-other-song/known-exception guard at final input.

    Existing ordinary registration semantics remain unchanged. A manual
    approval cannot authorize a collision with an imported/added group.
    """
    manual = [r for r in rows if r.get("capture_only") and r.get("status") == "approved"]
    if not manual:
        return []
    from tools.select_propose_match import NearHashIndex
    by_hash = defaultdict(set)
    for key, value in values:
        by_hash[int(value, 16)].add(charts[key]["song"])
    exceptions = {int(sample, 16) for group in groups.values() for sample in group["samples"]}
    index = NearHashIndex(by_hash.keys() | exceptions)
    conflicts = set()
    for r in manual:
        song = charts[r["key"]]["song"]
        h = int(r["hash"], 16)
        if any(value in exceptions or by_hash[value] - {song} for value, _ in index.near(h)):
            conflicts.add(r["key"])
    return sorted(conflicts)


def reports(
    root, work, charts, rows, candidates, conflicts, groups, near, assign, errors
):
    pending = {r["key"] for r in rows if "key" in r and r.get("status") == "pending"}
    counts = defaultdict(Counter)
    listing = {}
    missing = {}
    for key, c in charts.items():
        state = (
            "conflict"
            if key in conflicts
            else "approved"
            if key in candidates
            else "pending"
            if key in pending
            else "missing"
        )
        listing[key] = dict(c, status=state)
        if state == "missing":
            missing[key] = c
        for bucket in (c["slot"], f"plan/{c['slot']}/{c['level']}"):
            counts[bucket].update(
                total=1,
                approved=int(state == "approved"),
                remaining=int(state != "approved"),
            )
    for row in rows:
        if "key" in row:
            chart = listing[row["key"]]
            row.update(
                title=chart["title"], slot=chart["slot"], merged_status=chart["status"]
            )
            if row["key"] in conflicts:
                row.setdefault(
                    "reason",
                    "同じ譜面に異なる値"
                    if len(candidates.get(row["key"], [])) > 1
                    else "異曲同一値または例外競合（詳細は errors）",
                )
        elif row["status"] == "pending":
            row["reason"] = row.get("error", "未割当")
    render_review(root, work, rows, errors, counts)
    write(work / "charts.json", listing)
    write(work / "missing.json", missing)
    write(
        work / "review.json",
        {
            "captures": rows,
            "errors": errors,
            "scope": "current_attempt",
            "exceptions": groups,
            "conflicts": {k: candidates.get(k, []) for k in conflicts},
            "near": near,
            "counts": counts,
        },
    )
    if assign:
        keys = assign.read_text(encoding="utf-8-sig").split()
        write(work / "assignment.json", {k: missing[k] for k in keys})
    print(
        Counter(c["status"] for c in listing.values()),
        "pending captures",
        sum(r["status"] == "pending" for r in rows),
    )


def add_group(groups, name, group):
    """Keep compression variants together when the reviewed membership agrees."""
    old = groups.setdefault(name, group)
    fields = different_fields(old, group)
    require(not fields, f"group conflict {name}: {fields}")
    old["samples"] = sorted(set(old["samples"]) | set(group["samples"]))


def run(root, work, inputs=(), assign=None):
    work.mkdir(parents=True, exist_ok=True)
    # Only the trusted repository master uses pickle. Submissions are JSON.
    payload = MASTER.read_bytes()
    charts = catalog(pickle.loads(bz2.decompress(payload))["titles"])
    header = {
        "algorithm": ALGORITHM,
        "master": sha256(payload).hexdigest(),
        "version": "demo" if (work / "DEMO").exists() else "1",
        "screen": "select",
    }
    output = work / "addon.json"
    ledger = work / "local_approvals.json"
    recover_update(output, ledger)
    rows = scan(root, work)
    decision_file = work / "decisions.json"
    decisions = read(decision_file) if decision_file.exists() else {}
    manifest = work / "export.json"
    require(manifest.exists() or not any(
        d.get("status") == "example" and ("alias" in d or "reason" in d) for d in decisions.values()
    ), "review examples require export.json")
    if manifest.exists():
        export = read(manifest)
        require(export["identity"]["master"]["master"] == header["master"]
                and header["version"] == "1" and export["synthetic"] is False
                and json.dumps(export["decisions"], sort_keys=True) == json.dumps(decisions, sort_keys=True),
                "stale review master or decisions")
        from src.select_addon import SLOTS
        levels = defaultdict(dict)
        for chart in charts.values():
            levels[chart["song"]][chart["slot"]] = chart["level"]
        captures = {r["source"]: r for r in rows}
        for source, decision in decisions.items():
            if decision["status"] not in ("approved", "example"):
                continue
            observed = export["observations"][source]
            if decision["status"] == "example":
                reason = observed.get("reason")
                require(isinstance(reason, str) and reason.strip()
                        and not decision.get("stable_normal")
                        and decision.get("reason", reason) == reason
                        and decision.get("alias", observed.get("alias")) == observed.get("alias"),
                        "missing or inconsistent example confirmation")
            chart = charts[decision["key"]]
            blank = observed["blank_fourth"] is True
            require(not observed["invalid"] and observed["digest"] == decision["digest"] and observed["slot"] == chart["slot"]
                    and observed["song"] == chart["song"]
                    and matches(physical_levels(observed["slot"], observed["levels"], blank),
                                [levels[chart["song"]].get(slot) for slot in SLOTS]),
                    "review chart/level mismatch")
            captures[source]["blank_fourth"] = blank
            if not captures[source].get("capture_only"):
                meta = root / source / "meta.json"
                require((sha256(meta.read_bytes()).hexdigest() if meta.exists() else None)
                        == observed["meta_sha256"], "review metadata changed")
    values = list(approved(rows, decisions, charts))
    history = read(ledger) if ledger.exists() else {}
    previous = {}
    groups = {}
    for path in ([output] if output.exists() else []) + list(inputs):
        data = read(path)
        validate(data, header, charts)
        if path == output:
            previous = data["normal"]
            if previous and not ledger.exists():
                history = None
        values.extend(data["normal"].items())
        for name, group in data["exceptions"].items():
            add_group(groups, name, group)
    confirmed = {}
    local = work / "exceptions.json"
    if local.exists():
        for name, definition in read(local).items():
            group = definition.copy()
            sources = group.pop("approved_sources")
            captures = {row["source"]: row for row in rows}
            samples = set()
            for source, digest in sources.items():
                capture = captures[source]
                if manifest.exists():
                    require(decisions.get(source, {}).get("status") == "example"
                            and not export["observations"][source]["invalid"]
                            and (group["kind"] == "no_image" or
                                 export["observations"][source]["song"] in group["songs"]),
                            "exception source requires individually reviewed example")
                require(
                    capture["digest"] == digest and "hash" in capture
                    and not capture.get("capture_only"),
                    "invalid exception capture",
                )
                # Only an actual bound capture identifies a chart, not a
                # group's song labels (which may cover only some slots).
                if capture.get("key") and capture["status"] in {"example", "approved"}:
                    require(capture["key"] in charts, "invalid exception chart key")
                    confirmed[capture["key"]] = name
                capture.setdefault("exceptions", []).append(name)
                capture["status"] = "exception"
                samples.add(capture["hash"])
            group["samples"] = sorted(samples)
            validate(dict(header, normal={}, exceptions={name: group}), header, charts)
            add_group(groups, name, group)
    group_errors = exception_errors(header["screen"], groups)
    errors = list(
        dict.fromkeys(msg for messages in group_errors.values() for msg in messages)
    )
    for row in rows:
        reasons = [
            msg
            for name in row.get("exceptions", [])
            for msg in group_errors.get(name, ())
        ]
        if reasons:
            row["reason"] = " / ".join(dict.fromkeys(reasons))
    if history is not None:
        errors.extend(check_history(history, rows, decisions, previous))
    elif decisions or local.exists():
        errors.append(
            "以前の承認元が不明です。旧作業先を保存し、新規作業先で再構築してください"
        )
    candidates, conflicts, near = merge(values, groups, charts, confirmed=confirmed, diagnostics=errors)
    conflicts.update(manual_conflicts(rows, values, groups, charts))
    for row in rows:
        if "previous_keys" in row:
            conflicts.update(row["previous_keys"])
            if row.get("key") in candidates:
                conflicts.add(row["key"])
    if conflicts:
        errors.append("譜面の競合あり。review.json の conflicts を確認してください")
    reports(
        root, work, charts, rows, candidates, conflicts, groups, near, assign, errors
    )
    require(not errors, " / ".join(errors))
    data = dict(header, normal=dict(values), exceptions=groups)

    publish(output, data, ledger, history, header, charts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("inputs", type=Path, nargs="*")
    parser.add_argument("--assign", type=Path)
    args = parser.parse_args()
    require(args.root.is_dir(), "missing capture directory")
    run(**vars(args))
