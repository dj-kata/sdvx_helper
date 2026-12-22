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


def scan(root, work):
    rows = []
    html = ['<meta charset="utf-8"><title>Select review</title><table>']
    for folder in sorted(root.rglob("chart_*")):
        if not folder.is_dir():
            continue
        files = sorted(folder.glob("*.png"))
        digest = sha256()
        images = []
        for path in files:
            digest.update(
                path.name.encode() + b"\\0" + sha256(path.read_bytes()).digest()
            )
            images.append(
                f'<figure><img height="96" src="{escape(path.resolve().as_uri())}"><figcaption>{escape(path.name)}</figcaption></figure>'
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
        html.append(
            "<tr><td>"
            + escape(str(row))
            + "</td><td>"
            + "</td><td>".join(images)
            + "</td></tr>"
        )
    (work / "review.html").write_text("".join(html) + "</table>", encoding="utf8")
    return rows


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


def reports(work, charts, rows, candidates, conflicts, groups, near, assign):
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
    write(work / "charts.json", listing)
    write(work / "missing.json", missing)
    write(
        work / "review.json",
        {
            "captures": rows,
            "exceptions": groups,
            "conflicts": {k: candidates[k] for k in conflicts},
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
        sum(
            r.get("status", "pending") == "pending" and "exception" not in r
            for r in rows
        ),
    )


def add_group(groups, name, group):
    """Keep compression variants together when the reviewed membership agrees."""
    old = groups.setdefault(name, group)
    require(
        all(old[k] == group[k] for k in ("kind", "condition", "incomplete"))
        and set(old["songs"]) == set(group["songs"]),
        f"group conflict {name}",
    )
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
    rows = scan(root, work)
    decisions = work / "decisions.json"
    values = list(approved(rows, read(decisions) if decisions.exists() else {}, charts))
    groups = {}
    for path in ([output] if output.exists() else []) + list(inputs):
        data = read(path)
        validate(data, header, charts)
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
                capture.update(exception=name, status="exception")
                samples.add(capture["hash"])
            group["samples"] = sorted(samples)
            validate(dict(header, normal={}, exceptions={name: group}), header, charts)
            add_group(groups, name, group)
    candidates, conflicts, near = merge(values, groups, charts)
    reports(work, charts, rows, candidates, conflicts, groups, near, assign)
    require(not conflicts, "resolve conflicts in review.json")
    data = dict(header, normal=dict(values), exceptions=groups)
    write(output, data, lambda obj: validate(obj, header, charts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("inputs", type=Path, nargs="*")
    parser.add_argument("--assign", type=Path)
    args = parser.parse_args()
    require(args.root.is_dir(), "missing capture directory")
    run(**vars(args))
