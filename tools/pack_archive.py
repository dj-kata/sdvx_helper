"""Offline hand-off for a single Pack Collector run. No master edits or upload.

The hashes detect accidental corruption, not the identity of a submitter.
A recipient must still review the original crops. Never extract arbitrary paths.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

from src.select_addon import parse
from tools import select_collection_capture as cap
from tools import pack_manual
from tools import select_propose as proposal
from tools.select_capture import capture_digest
from tools.select_collection import MAX_COUNT, QUALITY_MS
from tools.select_propose import require

VERSION = "1.0"
_NAMES = tuple(sorted(proposal.SIZES)) + ("meta.json",)
_PNG_LIMIT = 1024 * 1024
_META_LIMIT = 16384


def _encode(data):
    return (json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _chart(index):
    return f"captures/chart_{index:05d}"


def _clean_png(raw, size):
    # Keep the original bytes/digest but reject metadata-bearing images. The
    # game's BEST SCORE, EX and lamp rectangles are outside cap.BOXES. Keep
    # the existing jacket/BEST artwork. Non-game overlays need visual review.
    image = proposal.decode_png(raw, size)
    require(raw[24:26] == b"\x08\x02", "expected 8-bit RGB")
    pos = 8
    while pos < len(raw):
        kind = raw[pos+4:pos+8]
        require(kind in (b"IHDR", b"IDAT", b"IEND"), "unexpected PNG chunk")
        pos += int.from_bytes(raw[pos:pos+4], "big") + 12
        if kind == b"IEND":
            break
    require(pos == len(raw) and raw[-8:-4] == b"IEND", "unexpected PNG trailer")
    return image


def _capture(data, simulated, manual=False):
    meta = parse(data["meta.json"])
    require(type(meta["schema"]) is int and meta["schema"] == 1
            and meta["stability"] == ("live_stable" if manual else "input_wait") and meta["transition"] is False
            and meta.get("stable", True) is True and meta.get("switching", False) is False
            and meta.get("in_transition", False) is False
            and not {"capture_only", "requires_manual_link"} & meta.keys(), "not an All capture")
    source = meta["source"]
    if manual:
        require(meta.get("stable") is True and source["method"] == "spout"
                and source["collection_mode"] == "manual"
                and not {"quality_origin", "elapsed_ms", "quality_ms"} & source.keys()
                and type(source["manual_song"]) is int and 1 <= source["manual_song"] <= pack_manual.LIMIT
                and type(source["stable_frames"]) is int and source["stable_frames"] >= 3
                and type(source["stable_ms"]) is int
                and 600 <= source["stable_ms"] <= 400 * (source["stable_frames"]-1),
                "invalid manual observation")
    else:
        require(cap._timed_capture(source, limit_ms=5000) and source["collection_mode"] == "all"
                and source["quality_ms"] == QUALITY_MS, "unexpected timing")
    slot, levels = meta["observed_slot"], meta["observed_levels"]
    require(slot in cap.SLOTS and len(levels) == 4 and levels[cap.SLOTS.index(slot)] is not None
            and all((i == 3 and v is None) or (type(v) is int and 1 <= v <= 20)
                    for i, v in enumerate(levels)), "invalid slot")
    digest = capture_digest((n, data[n]) for n in sorted(proposal.SIZES))
    require(meta["png_digest"] == digest, "capture digest mismatch")
    imgs = {n: _clean_png(data[n], size) for n, size in proposal.SIZES.items()}
    require(cap.tab_measure(imgs["levels.png"])[0] == slot, "selected tab mismatch")
    low = cap.JacketQuality(*cap.quality_scores(imgs["jacket.png"]), 0).low
    if manual:
        require(not low or source["stable_ms"] >= 900, "premature low-quality capture")
        fields = {k: source[k] for k in ("method", "collection_mode", "manual_song",
                                         "stable_ms", "stable_frames")}
        if "manual_start" in source:
            require(source["manual_start"] in ("F8", "continuation"), "invalid manual start")
            fields["manual_start"] = source["manual_start"]
        data["meta.json"] = _encode(dict(schema=1, transition=False, stability="live_stable",
                                         stable=True, source=fields, observed_slot=slot,
                                         observed_levels=levels, png_digest=digest, simulated=simulated))
        signature = cap.Signature.make({k[:-4]: v for k, v in imgs.items()})
        require(all(cap._ink(pane) for pane in signature.titles), "missing manual identity")
        boundary = {"manual_start": fields["manual_start"]} if "manual_start" in fields else {}
        return dict(slot=cap.SLOTS.index(slot)+1, difficulty=slot, levels=levels,
                    **boundary, song=source["manual_song"], stable_ms=source["stable_ms"],
                    stable_frames=source["stable_frames"], signature=signature,
                    low_quality=low, png_digest=digest,
                    sha256={n: sha256(data[n]).hexdigest() for n in _NAMES})
    # Do not copy free-form source, geometry, user, timestamps or local paths.
    timing = {k: source[k] for k in ("method", "collection_mode", "quality_origin",
                                     "elapsed_ms", "quality_ms")}
    data["meta.json"] = _encode(dict(schema=1, transition=False, stability="input_wait",
                                     source=timing, observed_slot=slot, observed_levels=levels,
                                     png_digest=digest, simulated=simulated))
    return dict(slot=cap.SLOTS.index(slot)+1, difficulty=slot, levels=levels,
                origin=timing["quality_origin"], frame_ms=timing["elapsed_ms"],
                low_quality=low, png_digest=digest,
                sha256={n: sha256(data[n]).hexdigest() for n in _NAMES})


MANUAL_SCHEMA_V1 = "sdvx-pack-manual-v1"
MANUAL_SCHEMA = "sdvx-pack-manual-v2"


def _manual_manifest(rows, reason, commit, calibration, simulated, doubles):
    allowed = {"manual_observed", "manual_partial", "manual_boundary", "disconnect",
               "fresh", "lost", "screen", "focus", "interrupt", "input", "error", "limit", "f9"}
    require(reason in allowed and rows and doubles == [], "invalid manual stop")
    explicit = any("manual_start" in row for row in rows)
    require(not explicit or all("manual_start" in row for row in rows), "mixed manual schema")
    anchors, group, low = [], [], []
    groups = []
    slots = set()
    for i, row in enumerate(rows, 1):
        sig = row.pop("signature")
        new = row["song"] == len(anchors)+1
        if explicit:
            require(row["manual_start"] == ("F8" if new else "continuation"), "manual start mismatch")
        if new:
            require(not slots, "incomplete prior song")
            if explicit:
                require(pack_manual.explicit_boundary(groups, sig, row["levels"])
                        in pack_manual.ACCEPTED_BOUNDARIES, "manual boundary")
            elif anchors:
                require(pack_manual.different(anchors[-1], sig)
                        and not any(old.same_song(sig) for old in anchors[:-1]), "manual boundary")
            anchors.append(sig)
            group = []
            levels = row["levels"]
            groups.append((levels, group))
            slots = {j for j, level in enumerate(levels, 1) if level is not None}
        require(row["song"] == len(anchors) and row["levels"] == levels
                and row["slot"] in slots and all(prev.same_song(sig) for prev in group),
                "inconsistent manual song")
        group.append(sig)
        slots.remove(row["slot"])
        row.update(order=i, path=_chart(i))
        if row["low_quality"]:
            low.append(i)
    observed = reason == "manual_observed"
    require(not observed or not slots, "incomplete observed song")
    return dict(schema=MANUAL_SCHEMA if explicit else MANUAL_SCHEMA_V1, version=VERSION, commit=commit, calibration=calibration,
                simulated=simulated, complete=False, observed_complete=observed, reason=reason,
                songs=len(anchors), charts=len(rows), captures=rows, low_quality=low,
                last_missing_slots=sorted(slots), possible_double_moves=[], review_count=len(low))


def _manifest(rows, reason, commit, calibration, simulated, doubles, manual=False):
    require(re.fullmatch("[a-z0-9_]{1,64}", reason) and re.fullmatch("[0-9a-f]{40}", commit)
            and re.fullmatch("[0-9a-f]{64}", calibration) and type(simulated) is bool,
            "invalid run identifier")
    require(len(rows) <= MAX_COUNT*4 and (rows or reason != "boundary"), "invalid capture count")
    if manual:
        return _manual_manifest(rows, reason, commit, calibration, simulated, doubles)
    song, slots, low = 0, set(), []
    for i, row in enumerate(rows, 1):
        origin = row["origin"]
        require((i == 1) == (origin == "F8_release"), "mixed runs")
        if origin in ("F8_release", "DOWN"):
            require(not slots, "incomplete song before DOWN")
            song += 1
            levels = row["levels"]
            slots = {j for j, level in enumerate(levels, 1) if level is not None}
        require(row["levels"] == levels and row["slot"] in slots, "inconsistent song")
        slots.remove(row["slot"])
        row.update(order=i, path=_chart(i), song=song)
        if row["low_quality"]:
            low.append(i)
    require(song <= MAX_COUNT and (not slots or reason != "boundary"), "incomplete at boundary")
    require(doubles == sorted(set(doubles))
            and all(type(x) is int and 2 <= x <= song + int(reason != "boundary") for x in doubles),
            "invalid movement warning")
    return dict(schema="sdvx-pack-v1", version=VERSION, commit=commit, calibration=calibration,
                simulated=simulated, complete=reason == "boundary", reason=reason,
                songs=song, charts=len(rows), captures=rows, low_quality=low,
                possible_double_moves=doubles, review_count=len(low) + len(doubles))


def build(root, captures, reason, commit, calibration, simulated=False, *, songs=None, suspects=(), manual=False):
    """Package committed chart directories in capture order, never the session tree."""
    root = proposal.safe_path(root)
    rows = []
    label = ("SIMULATION-" if simulated else "") + ("pack" if reason == "boundary" else "partial")
    if manual:
        label = ("SIMULATION-" if simulated else "") + ("manual" if reason == "manual_observed" else "partial")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = root / f"{label}-{stamp}-{uuid4().hex[:8]}.zip"
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)/"pending"
        with ZipFile(stage, "x") as z:
            for i, folder in enumerate(captures, 1):
                folder = proposal.safe_path(folder)
                require(folder.name.startswith("chart_") and set(p.name for p in folder.iterdir())
                        == set(_NAMES), "unexpected capture input")
                data = {n: proposal.read_bytes(folder/n, _META_LIMIT if n == "meta.json"
                                               else _PNG_LIMIT) for n in _NAMES}
                rows.append(_capture(data, simulated, manual))
                for name, body in data.items():
                    z.writestr(f"{_chart(i)}/{name}", body)
            manifest = _manifest(rows, reason, commit, calibration, simulated,
                                 [s["song"] for s in suspects], manual)
            require(songs is None or list(songs) == [r["song"] for r in rows], "song order mismatch")
            z.writestr("manifest.json", _encode(manifest))
        verify(stage)
        # rename() on Windows refuses a pre-existing destination; never replace.
        if os.name == "nt":
            stage.rename(target)
        else:
            os.link(stage, target)
    return target


def _read(path, output=None, simulated=None):
    with ZipFile(proposal.safe_path(path)) as z:
        items = z.infolist()
        count, remainder = divmod(len(items)-1, len(_NAMES))
        require(not remainder and 0 <= count <= 4*MAX_COUNT, "unexpected archive size")
        names = [f"{_chart(i)}/{n}" for i in range(1, count+1) for n in _NAMES]
        names.append("manifest.json")
        require(not z.comment and all(f.orig_filename == name and f.compress_type == ZIP_STORED
                    and f.compress_size == f.file_size and not f.comment
                    for f, name in zip(items, names)), "unexpected archive entries")
        require(items[-1].file_size <= proposal.MAX_JSON_BYTES*2, "manifest too large")
        raw = z.read("manifest.json")
        m = parse(raw)
        require(isinstance(m, dict) and type(m.get("simulated")) is bool and (simulated is None or m["simulated"] is simulated),
                "simulation flag mismatch")
        manual = m.get("schema") in (MANUAL_SCHEMA, MANUAL_SCHEMA_V1)
        require(not manual or count <= pack_manual.LIMIT * 4, "too many manual charts")
        rows = []
        for i in range(1, count+1):
            data = {}
            for name in _NAMES:
                key = f"{_chart(i)}/{name}"
                limit = _META_LIMIT if name == "meta.json" else _PNG_LIMIT
                require(z.getinfo(key).file_size <= limit, "oversized entry")
                data[name] = z.read(key)
            meta = data["meta.json"]
            rows.append(_capture(data, m["simulated"], manual))
            require(meta == data["meta.json"], "unexpected metadata")
            if output is not None:
                folder = output / _chart(i)
                folder.mkdir(parents=True)
                for name in _NAMES:
                    (folder/name).write_bytes(data[name])
        check = _manifest(rows, m["reason"], m["commit"], m["calibration"],
                          m["simulated"], m["possible_double_moves"], manual)
        require(raw == _encode(check), "manifest mismatch")
        if output is not None:
            (output/"manifest.json").write_bytes(raw)
        return check


def verify(path):
    return _read(path)


def extract(path, destination, *, simulated=False):
    """Only generated local names. An invalid bundle never becomes a proposal input."""
    dest = proposal.safe_path(destination, missing=True)
    if dest.exists():
        raise FileExistsError(dest)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)/"verified"
        stage.mkdir()
        manifest = _read(path, stage, simulated)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        stage.rename(dest)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--simulated", action="store_true")
    args = parser.parse_args()
    result = extract(args.archive, args.destination, simulated=args.simulated)
    print(result["reason"], result["songs"], result["charts"], result["review_count"])
