"""Local-only review and merge. Run with python -m tools.select_register."""

import argparse
import bz2
import json
import os
import pickle
import re
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from itertools import combinations
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from src.select_ahash16 import ALGORITHM, registration_hash

SLOTS = {"nov": "novice", "adv": "advanced", "exh": "exhaust", "APPEND": "maximum"}
MASTER = Path("resources/musiclistv2.sdvxh")
NEAR = 16


def catalog(titles):
    charts = {}
    for song, row in titles.items():
        for slot, level in zip(SLOTS, row[3:7], strict=True):
            if not level:
                continue
            key = sha256((song + SLOTS[slot]).encode()).hexdigest()
            if key in charts:
                raise ValueError("duplicate chart")
            charts[key] = {
                "song": song,
                "title": row[0],
                "slot": slot,
                "display": None if slot == "APPEND" else slot.upper(),
                "level": level,
            }
    return charts


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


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


def scan(root, work):
    rows = []
    for folder in sorted(root.rglob("chart_*")):
        if not folder.is_dir():
            continue
        files = sorted(folder.glob("*.png"))
        digest = sha256()
        for path in files:
            digest.update(
                path.name.encode() + b"\\0" + sha256(path.read_bytes()).digest()
            )
        source = folder.relative_to(root).as_posix()
        row = {
            "status": "pending",
            "source": source,
            "digest": digest.hexdigest(),
            "missing_titles": [
                n
                for n in ("title.png", "title_right.png")
                if not (folder / n).is_file()
            ],
        }
        try:
            with Image.open(folder / "jacket.png") as image:
                if image.format != "PNG":
                    raise ValueError("expected PNG")
                row["hash"] = registration_hash(image)
            meta = folder / "meta.json"
            if meta.exists():
                flags = read(meta)
                require(isinstance(flags, dict), "invalid meta")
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
        rows.append(row)
    return rows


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


def require(condition, message):
    if not condition:
        raise ValueError(message)


def valid_hash(value):
    return (
        isinstance(value, str)
        and re.fullmatch("[0-9a-f]{64}", value)
        and int(value, 16) != 0
    )


def validate(data, header, charts):
    require(
        set(data) == set(header) | {"normal", "exceptions"}
        and all(data[k] == v for k, v in header.items()),
        "version/master mismatch",
    )
    for key, value in data["normal"].items():
        require(key in charts and valid_hash(value), f"invalid chart/hash {key}")
    songs = {c["song"] for c in charts.values()}
    for name, group in data["exceptions"].items():
        require(
            re.fullmatch("[A-Za-z0-9_-]+", name)
            and set(group) == {"kind", "condition", "songs", "samples", "incomplete"},
            "invalid group",
        )
        shared = group["kind"] == "shared"
        require(
            (shared or group["kind"] == "no_image")
            and re.fullmatch("[A-Za-z0-9_-]+", group["condition"])
            and type(group["incomplete"]) is bool,
            "invalid exception",
        )
        members = group["songs"]
        require(
            isinstance(members, list)
            and set(members) <= songs
            and len(set(members)) >= 2 * shared,
            "invalid members",
        )
        samples = group["samples"]
        require(
            isinstance(samples, list) and samples and all(map(valid_hash, samples)),
            "invalid samples",
        )


def approved(rows, decisions, charts):
    by_source = {r["source"]: r for r in rows}
    for source, d in decisions.items():
        row = by_source[source]
        require(
            d["digest"] == row["digest"] and d["key"] in charts,
            "stale review or unknown key",
        )
        row.update(key=d["key"], status=d["status"])
        if d["status"] == "approved":
            require(
                d.get("stable_normal") is True and "hash" in row,
                "confirm stable normal jacket",
            )
            yield d["key"], row["hash"]
        else:
            require(d["status"] in ("pending", "rejected", "example"), "unknown status")


def exception_errors(screen, groups):
    owners = {}
    errors = {}
    for name, group in groups.items():
        for sample in group["samples"]:
            key = (screen, group["condition"], sample)
            owner = owners.setdefault(key, name)
            fields = different_fields(groups[owner], group)
            if fields:
                reason = f"{screen}/{group['condition']} {owner} / {name}: {', '.join(fields)}"
                for label in (owner, name):
                    errors.setdefault(label, []).append(reason)
    return errors


def different_fields(left, right):
    fields = [k for k in ("kind", "condition", "incomplete") if left[k] != right[k]]
    if set(left["songs"]) != set(right["songs"]):
        fields.append("songs")
    return fields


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


def merge(values, groups, charts):
    candidates = defaultdict(set)
    reverse = defaultdict(set)
    for key, value in values:
        candidates[key].add(value)
        reverse[value].add(key)
    conflicts = {k for k, v in candidates.items() if len(v) > 1}
    for keys in reverse.values():
        if len({charts[k]["song"] for k in keys}) > 1:
            conflicts.update(keys)
    for group in groups.values():
        for sample in group["samples"]:
            conflicts.update(reverse.get(sample, ()))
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
                    else "異曲または例外と同一値",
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
    local = work / "exceptions.json"
    if local.exists():
        for name, definition in read(local).items():
            group = definition.copy()
            sources = group.pop("approved_sources")
            captures = {row["source"]: row for row in rows}
            samples = set()
            for source, digest in sources.items():
                capture = captures[source]
                require(
                    capture["digest"] == digest and "hash" in capture,
                    "invalid exception capture",
                )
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
    candidates, conflicts, near = merge(values, groups, charts)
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
