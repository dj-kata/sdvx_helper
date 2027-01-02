"""Shared select addon schema. No writes or application dependencies."""

import json
import re
from hashlib import sha256
from itertools import combinations

SLOTS = {"nov": "novice", "adv": "advanced", "exh": "exhaust", "APPEND": "maximum"}


EXCEPTION_RADIUS = 16


def within_exception(distance):
    return 0 <= distance <= EXCEPTION_RADIUS


def exception_applies(group, condition):
    # Missing condition means the union, never a reason to discard a sample.
    return condition in (None, "", "all") or group["condition"] in ("all", condition)


def exception_conflicts(values, groups, confirmed=None):
    """Normal registrations are global. Only local evidence can bind slots."""
    samples = [(name, int(h, 16)) for name, g in groups.items()
               if exception_applies(g, None) for h in g["samples"]]
    for key, value in values:
        if confirmed and key in confirmed:
            yield key, confirmed[key], "same chart"
        number = int(value, 16)
        for name, sample in samples:
            distance = (number ^ sample).bit_count()
            if within_exception(distance):
                yield key, name, f"distance={distance}"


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
    return parse(path.read_bytes())


def parse(payload: bytes):
    return json.loads(payload.decode("utf-8-sig"), object_pairs_hook=unique)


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
    # Index by sample first so an all-region definition is checked against
    # every overlapping regional rule, regardless of submission order.
    owners = {}
    for name, group in groups.items():
        for sample in group["samples"]:
            owners.setdefault(sample, set()).add(name)
    errors = {}
    for names in owners.values():
        for owner, name in combinations(sorted(names), 2):
            left, right = groups[owner], groups[name]
            conditions = {left["condition"], right["condition"]}
            if len(conditions) > 1 and "all" not in conditions:
                continue
            fields = different_fields(left, right, compare_condition=False)
            if fields:
                scope = "/".join(sorted(conditions))
                reason = f"{screen}/{scope} {owner} / {name}: {', '.join(fields)}"
                for label in (owner, name):
                    errors.setdefault(label, []).append(reason)
    return errors


def different_fields(left, right, *, compare_condition=True):
    fields = [k for k in ("kind", "incomplete") if left[k] != right[k]]
    if compare_condition and left["condition"] != right["condition"]:
        fields.append("condition")
    if set(left["songs"]) != set(right["songs"]):
        fields.append("songs")
    return fields
