"""Offline, unapproved select-jacket proposals. No registration or GUI imports."""
from __future__ import annotations

import argparse
import bz2
from collections import Counter
from hashlib import sha256
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import pickle
import re
import stat
import struct

from PIL import Image

from src.select_addon import catalog, exception_errors, parse, validate
from src.select_ahash16 import ALGORITHM
from tools.select_capture import capture_digest
from tools.select_propose_image import LEGACY_BOX, analyze_images, load_calibration
from tools.select_propose_match import (
    MAX_OLD_DISTANCE, MIN_OLD_GAP, MIN_TITLE_SIMILARITY, NEAR_NEW_DISTANCE, propose,
)

REPO = Path(__file__).resolve().parents[1]
MASTER = REPO / "resources/musiclistv2.sdvxh"
SCHEMA = "select-jacket-proposals-v1"
SIZES = {
    "jacket.png": (384, 384),
    "levels.png": (488, 112),
    "difficulty.png": (84, 72),
    "title.png": (384, 68),
    "title_right.png": (408, 42),
}
SETTINGS = {"old_roi": list(LEGACY_BOX), "old_distance_max": MAX_OLD_DISTANCE,
            "old_gap_min": MIN_OLD_GAP, "title_cosine_min": MIN_TITLE_SIMILARITY,
            "near16_max": NEAR_NEW_DISTANCE}
MAX_PNG_BYTES = 16 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_link(info):
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, "st_file_attributes", 0) &
                 getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


def safe_path(path, *, missing=False):
    """Reject links/junctions in any existing component, including ancestors."""
    path = Path(path).absolute()
    require(not path.drive.startswith("\\"), "network/UNC path is not supported")
    for component in reversed((path, *path.parents)):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if missing:
                continue
            raise
        require(not is_link(info), "linked input/output path")
    return Path(os.path.abspath(path))


def read_bytes(path, limit):
    path = safe_path(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode), "not a regular input file")
    require(info.st_size <= limit, "input too large")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode) and
                (opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino),
                "input changed while opening")
        payload = stream.read(limit + 1)
    require(len(payload) <= limit, "input too large")
    return payload


def decode_png(payload, expected_size):
    with Image.open(BytesIO(payload)) as image:
        require(image.format == "PNG", "expected PNG")
        require(image.size == expected_size, "unexpected PNG dimensions")
        require(getattr(image, "n_frames", 1) == 1, "animated PNG")
        image.verify()
    with Image.open(BytesIO(payload)) as image:
        image.load()
        return image.convert("RGB")


def read_png(path, expected_size):
    return decode_png(read_bytes(path, MAX_PNG_BYTES), expected_size)


def overlap(a, b):
    return a == b or a in b.parents or b in a.parents


def check_output(root, out, inputs):
    # A new result directory is the commit boundary, so a failed run cannot
    # leave a previous success at its requested output location.
    require(safe_path(out, missing=True) == out, "output changed")
    require(not out.exists() and not out.is_symlink(), "output must be a new directory")
    require(safe_path(out.parent).is_dir(), "output parent must exist")
    require(not overlap(out, root), "capture root and output overlap")
    require(not overlap(out, REPO), "output must be outside repository")
    for path in inputs:
        require(not overlap(out, path), "input and output overlap")


def load_master(synthetic_master=None):
    if synthetic_master is None:
        payload = read_bytes(MASTER, MAX_JSON_BYTES)
        # This is the fixed trusted in-repository file, as in select_register.
        master = pickle.loads(bz2.decompress(payload))
    else:
        # No arbitrary pickle input. JSON is an explicit synthetic/demo path.
        payload = read_bytes(synthetic_master, MAX_JSON_BYTES)
        master = parse(payload)
    require(isinstance(master, dict) and isinstance(master.get("titles"), dict)
            and bool(master["titles"]) and isinstance(master.get("jacket"), dict), "invalid master")
    require(all(isinstance(values, dict) for values in master["jacket"].values()),
            "invalid legacy jacket mapping")
    for song, row in master["titles"].items():
        require(isinstance(song, str) and isinstance(row, (list, tuple)) and len(row) >= 7
                and isinstance(row[0], str) and all(
                    level is None or (type(level) is int and 0 <= level <= 20)
                    for level in row[3:7]), "invalid master title/level")
    charts = catalog(master["titles"])
    header = {"algorithm": ALGORITHM, "master": sha256(payload).hexdigest(),
              "version": "demo" if synthetic_master is not None else "1", "screen": "select"}
    return master, charts, header


def load_addon(path, header, charts):
    if path is None:
        return None, None
    raw = read_bytes(path, MAX_JSON_BYTES)
    data = parse(raw)
    require(isinstance(data, dict) and isinstance(data.get("normal"), dict)
            and isinstance(data.get("exceptions"), dict)
            and all(isinstance(group, dict) for group in data["exceptions"].values()),
            "invalid addon schema")
    validate(data, header, charts)
    require(not exception_errors("select", data["exceptions"]), "conflicting addon exceptions")
    return data, {"sha256": sha256(raw).hexdigest(), "version": data["version"],
                  "normal_count": len(data["normal"]), "exception_count": len(data["exceptions"])}


def discover(root):
    """Enumerate each chart directory, including linked captures as invalid rows."""
    found = []

    def onerror(exc):
        raise exc

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        parent = Path(directory)
        dirs.sort()
        # File-target or broken symlinks, and malformed chart_* files, are
        # included as invalid captures rather than silently disappearing.
        found.extend(parent / name for name in files if name.startswith("chart_"))
        for name in dirs[:]:
            path = parent / name
            linked = is_link(path.lstat())
            if name.startswith("chart_"):
                found.append(path)
            if linked:
                dirs.remove(name)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def read_capture(folder, root, calibration):
    row = {"source": folder.relative_to(root).as_posix(), "digest": None, "meta_sha256": None,
           "slot": None, "levels": None, "hash8": None, "hash16": None,
           "features": None, "reasons": [], "invalid": False, "available_images": []}
    try:
        require(safe_path(folder).is_dir(), "capture not directory")
    except (OSError, ValueError):
        row.update(invalid=True, reasons=["linked_or_unreadable_capture"])
        return row

    data = {}
    # Hash all PNG bytes in the same name order as the registration scanner.
    # Read once; even malformed images must contribute to the identity.
    try:
        def named_payloads():
            for path in sorted(folder.glob("*.png")):
                payload = read_bytes(path, MAX_PNG_BYTES)
                if path.name in SIZES:
                    data[path.name] = payload
                yield path.name, payload
        row["digest"] = capture_digest(named_payloads())
    except (OSError, ValueError):
        row.update(invalid=True, reasons=["unreadable_png"])
        return row

    images = {}
    for name, size in SIZES.items():
        if name not in data:
            row["reasons"].append("missing_" + name.removesuffix(".png"))
            row["invalid"] = True
            continue
        try:
            images[name] = decode_png(data[name], size)
            row["available_images"].append(name)
        except (OSError, ValueError, SyntaxError, EOFError, struct.error, Image.DecompressionBombError):
            row["reasons"].append("invalid_" + name.removesuffix(".png"))
            row["invalid"] = True

    meta = folder / "meta.json"
    if meta.exists() or meta.is_symlink():
        try:
            payload = read_bytes(meta, MAX_JSON_BYTES)
            row["meta_sha256"] = sha256(payload).hexdigest()
            flags = parse(payload)
            require(isinstance(flags, dict), "invalid meta")
            if (any(flags.get(k) for k in ("transition", "switching", "in_transition"))
                    or flags.get("stable") is False):
                row["reasons"].append("transition")
                row["invalid"] = True
            for key in ("transition", "switching", "in_transition", "stable"):
                if key in flags and type(flags[key]) is not bool:
                    row["reasons"].append("invalid_meta_flag")
                    row["invalid"] = True
                    break
        except (OSError, ValueError, UnicodeError):
            row["reasons"].append("invalid_meta")
            row["invalid"] = True

    if len(images) == len(SIZES):
        try:
            observation = analyze_images(images, calibration)
            reasons = row["reasons"] + observation.pop("reasons", [])
            invalid = row["invalid"] or observation.pop("invalid", False)
            row.update(observation, reasons=reasons, invalid=invalid)
        except (OSError, ValueError, Image.DecompressionBombError):
            row["reasons"].append("image_analysis_failed")
            row["invalid"] = True
    return row


def page(root, rows, counts):
    """Local links only. Never inline full images or trust text as markup."""
    chunks = ['<!doctype html><html lang="ja"><meta charset="utf-8">',
              '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src file:; style-src \'unsafe-inline\'">',
              '<title>選曲ジャケット仮提案（未承認）</title>',
              '<style>body{font:16px sans-serif}article{border-top:1px solid #999;padding:12px}img{max-width:280px;max-height:110px}figure{display:inline-block;margin:4px}pre{white-space:pre-wrap;overflow-wrap:anywhere}h2{background:#ddd}</style>',
              '<h1>選曲ジャケット仮提案（すべて未承認）</h1><p>登録・承認・配布用ではありません。</p>',
              '<pre>' + escape(json.dumps(counts, ensure_ascii=False, indent=2)) + '</pre>']
    groups = {}
    for row in rows:
        group = row.get("group_id") or row.get("proposal_song") or row["source"]
        groups.setdefault(group, []).append(row)
    ordered = sorted(groups.values(), key=lambda group: (
        not any(r["status"] in ("review", "invalid") for r in group),
        str(group[0].get("proposal_title") or group[0].get("proposal_song") or group[0]["source"]),
        group[0]["source"]))
    for group in ordered:
        pending = any(r["status"] in ("review", "invalid") for r in group)
        # An unverified badge is not evidence of conflict, so a proposal
        # can survive. Mark it even while the group is collapsed.
        badge_review = sum(r.get("proposal_key") is not None
                           and r.get("right_check", {}).get("status") == "unverified"
                           for r in group)
        labels = sorted({str(r.get("proposal_title") or r.get("proposal_song") or "曲名未確定") for r in group})
        # Expand suspect groups first, collapse routine proposals by default.
        # Detailed per-digit confidence lives in the machine-readable JSON;
        # avoid duplicating megabytes of every intermediate statistic in HTML.
        chunks.append(("<details open>" if pending else "<details>") + "<summary><h2>"
                      + escape(" / ".join(labels)) + f" ({len(group)})"
                      + (f" — 右欄未照合・要目視確認 {badge_review}件" if badge_review else "")
                      + "</h2></summary>")
        for row in group:
            chunks.append("<article><h3>" + escape(row["source"] + " — " + row["status"]) + "</h3>")
            if (row.get("proposal_key") is not None
                    and row.get("right_check", {}).get("status") == "unverified"):
                chunks.append("<p>右欄未照合・要目視確認（仮提案・未承認）</p>")
            for name in row["available_images"]:
                path = root / row["source"] / name
                # Files were validated during this run. Avoid linking a path
                # that has already turned into a link before report generation.
                try:
                    url = escape(safe_path(path).as_uri(), quote=True)
                except (OSError, ValueError):
                    continue
                chunks.append(f'<figure><a href="{url}"><img loading="lazy" src="{url}" alt="{escape(name)}"></a>'
                              f'<figcaption>{escape(name)}</figcaption></figure>')
            fields = ("digest", "slot", "levels", "right_check", "hash8", "hash16",
                      "proposal_key", "proposal_song", "proposal_title", "candidates",
                      "candidate_gap", "candidate_tie", "reasons", "evidence",
                      "evidence_count", "exception_matches", "conflict_sources", "duplicate_of")
            visible = {k: row.get(k) for k in fields}
            chunks.append("<pre>" + escape(json.dumps(visible, ensure_ascii=False, indent=2)) + "</pre></article>")
        chunks.append("</details>")
    return "\n".join(chunks) + "</html>\n"


def calculate(root, calibration_path, *, synthetic_master=None, addon_path=None, condition=None,
              exclude_songs=()):
    """Read a fresh snapshot. exclude_songs is evaluation-only, not a CLI input."""
    master, charts, header = load_master(synthetic_master)
    exclude_songs = tuple(sorted(set(exclude_songs)))
    require(set(exclude_songs) <= master["titles"].keys(), "unknown evaluation exclusion song")
    addon, addon_identity = load_addon(addon_path, header, charts)
    calibration = load_calibration(calibration_path, read_png, read_bytes=read_bytes, decode_png=decode_png)
    folders = discover(root)
    require(bool(folders), "no chart_* capture directories")
    rows = [read_capture(folder, root, calibration) for folder in folders]
    rows = propose(rows, master, charts, addon=addon, condition=condition, exclude_songs=exclude_songs)
    for row in rows:
        row.pop("features", None)
    statuses = Counter(row["status"] for row in rows)
    require(set(statuses) <= {"direct", "inferred", "review", "invalid"}, "unexpected proposal status")
    require(len(rows) == len(folders), "capture accounting mismatch")
    counts = {"total": len(rows), **{status: statuses[status] for status in ("direct", "inferred", "review", "invalid")},
              "unique_proposed_charts": len({row["proposal_key"] for row in rows if row.get("proposal_key")}),
              "review_groups": len({row.get("group_id") or row["source"] for row in rows
                                    if row["status"] in ("review", "invalid")}),
              "duplicate_captures": sum(bool(row.get("duplicate_of")) for row in rows)}
    return {"schema": SCHEMA, "approval": "unapproved",
            "master": {**header, "synthetic": synthetic_master is not None,
                       "songs": len(master["titles"]), "charts": len(charts)},
            "calibration": calibration["identity"], "addon": addon_identity,
            "settings": {**SETTINGS, "condition": condition, "evaluation_excluded_songs": sorted(exclude_songs)},
            "counts": counts, "rows": rows}


def run(root, out, calibration, *, synthetic_master=None, addon=None, condition=None):
    root, out, calibration = safe_path(root), safe_path(out, missing=True), safe_path(calibration)
    require(root.is_dir(), "capture root must be a directory")
    synthetic_master = safe_path(synthetic_master) if synthetic_master is not None else None
    addon = safe_path(addon) if addon is not None else None
    require(condition is None or re.fullmatch(r"[A-Za-z0-9_-]+", condition), "invalid display condition")
    check_output(root, out, [p for p in (calibration, synthetic_master, addon, MASTER) if p is not None])
    result = calculate(root, calibration, synthetic_master=synthetic_master, addon_path=addon, condition=condition)
    # Serialize before touching the requested output directory. Reserve it
    # exclusively; do not replace a concurrently created directory, even if
    # empty. Create JSON last (the machine-readable success record).
    html = page(root, result["rows"], result["counts"])
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    check_output(root, out, [p for p in (calibration, synthetic_master, addon, MASTER) if p is not None])
    out.mkdir(exist_ok=False)
    directory_info = out.lstat()
    written = {}

    def same_directory():
        try:
            info = safe_path(out).lstat()
            return ((info.st_dev, info.st_ino) == (directory_info.st_dev, directory_info.st_ino)
                    and stat.S_ISDIR(info.st_mode))
        except (OSError, ValueError):
            return False

    try:
        for name, content in (("proposals.html", html), ("proposals.json", encoded)):
            require(same_directory(), "output directory changed during write")
            dest = out / name
            with dest.open("x", encoding="utf-8", newline="\n") as stream:
                info = os.fstat(stream.fileno())
                written[dest] = (info.st_dev, info.st_ino)
                stream.write(content)
    except BaseException:
        # Only remove the exact files this run created, never unrelated files
        # or a path whose directory has been replaced.
        if same_directory():
            for dest, identity in reversed(list(written.items())):
                try:
                    info = dest.lstat()
                    if not is_link(info) and (info.st_dev, info.st_ino) == identity:
                        dest.unlink()
                except OSError:
                    pass
            try:
                out.rmdir()
            except OSError:
                pass
        raise
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path, help="new, nonexistent output directory outside repository and captures")
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--addon", type=Path)
    parser.add_argument("--condition")
    parser.add_argument("--synthetic-master", type=Path, help="JSON only; for synthetic evaluation/demo")
    args = parser.parse_args()
    try:
        result = run(**vars(args))
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        parser.exit(1, f"Proposal generation failed; no new successful result: {exc}\n")
    print(json.dumps(result["counts"], ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
