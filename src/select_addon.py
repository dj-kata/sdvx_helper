"""Shared select addon schema. No writes or application dependencies."""

import json
import re
from hashlib import sha256

SLOTS = {"nov": "novice", "adv": "advanced", "exh": "exhaust", "APPEND": "maximum"}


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
