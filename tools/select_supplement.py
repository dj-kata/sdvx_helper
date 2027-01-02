"""Local #107 supplement: re-read the six approved JPEG-derived crop sets.

The test slot/margin are controlled inputs. Neither the CSV nor the registered
sample supplies pixels. No Spout observation or approval is created here.
"""
import argparse
import csv
from itertools import combinations, product
import json
from pathlib import Path
from types import SimpleNamespace

from src.musiclist_v4 import digest
from src.select_addon import parse, require, valid_hash
from src.select_ahash16 import ALGORITHM, region
from src.select_hybrid import (
    DEFAULT, NEW_ADDON, OLD_ADDON, RADIUS, SHARED_C, evaluate, limited_keys,
)
from tools import select_contributor as contributor, select_propose as io
from tools.select_review_inputs import state_fingerprint as fingerprint

SOURCES = {f"chart_import_{i:03}" for i in (2, 3, 4, 6, 8, 9)}
EXPECTED = dict(normal=23, added_old=42, added_added=66, added_old_examples=74,
                shared_normal=86, shared_added=102, shared_old_examples=118)
COUNTS = dict(actual=97, reuse_candidates=101, excluded=0, shared_actual=6, shared_missing=18,
              held=0, failed=0, reused=101)
FILES = ("root", "csv", "calibration", "ledger", "export", "old_addon", "addon")


def static(old_addon_bytes, index):
    """Compare every normal chart against other songs, not just its own slot."""
    require(digest(old_addon_bytes) == OLD_ADDON and index.header["addon_sha256"] == NEW_ADDON
            and index.condition == "jp", "wrong supplement inputs")
    limited_keys(index)
    old = parse(old_addon_bytes)
    normal = {key: value for values in index.slots.values() for key, value in values.items()}
    groups = {name: group for name, group, _ in index.groups}
    require(len(normal) == 7179 and len(old["normal"]) == 6981 and
            all(normal.get(k) == int(v, 16) for k, v in old["normal"].items())
            and {k: v for k, v in groups.items() if k != "shared_c"} == old["exceptions"],
            "registration mismatch")
    before, added = [], []
    for key, value in normal.items():
        (before if key in old["normal"] else added).append((index.charts[key]["song"], value))
    previous = [(name, h) for name, _, samples in index.groups if name != "shared_c" for h in samples]
    shared = [("shared_c", int(groups["shared_c"]["samples"][0], 16))]

    def minimum(left, right):
        pairs = combinations(left, 2) if left is right else product(left, right)
        return min((a ^ b).bit_count() for (s, a), (t, b) in pairs if s != t)

    # Every key is checked above. Repeated (song, value) pairs are identical
    # operands for the minimum; collapse only within the same population.
    before, added = sorted(set(before)), sorted(set(added))
    all_rows = before + added
    distances = dict(normal=minimum(all_rows, all_rows), added_old=minimum(added, before),
                     added_added=minimum(added, added), added_old_examples=minimum(added, previous),
                     shared_normal=minimum(shared, all_rows), shared_added=minimum(shared, added),
                     shared_old_examples=minimum(shared, previous))
    require(distances == EXPECTED, f"static minima changed: {distances}")
    return distances


def _examples(ledger, export, payload, index, old, new):
    keys = set(limited_keys(index))
    records = {r["key"]: r for r in ledger["records"]}
    require(len(records) == len(ledger["records"]) and
            records.keys() == keys | (new["normal"].keys() - old["normal"].keys()) and
            {k for k, r in records.items() if r["shared"]} == keys, "wrong ledger scope")
    csv_rows = contributor.complete_rows(index, payload)
    require({line["chart_key"] for _, line, _ in csv_rows} == records.keys(), "CSV coverage")
    actual, _, groups = contributor.reviewed(
        SimpleNamespace(addon=old), records, export["decisions"], "shared_c")
    reuse_rows, derived = contributor.reuse(records, old["normal"], set())
    for r in reuse_rows:
        r.update(status="approved", reason="official_site_confirmed")
    require(len(actual) == COUNTS["actual"] and len(derived) == COUNTS["reused"]
            and fingerprint(ledger["counts"]) == fingerprint(COUNTS)
            and groups == ledger["exceptions"] and ledger["rows"] == reuse_rows and
            old["normal"] | actual | derived == new["normal"], "wrong registration sources")
    samples = {}
    for number, line, chart in csv_rows:
        key = line["chart_key"]
        if key not in keys:
            continue
        r = records[key]
        require(r["shared"] is True and "hold" not in r and r["line"] == number and
                line["照合候補"] == "共通ジャケット候補" and
                (r["slot"], r["song"], r["level"]) == (chart["slot"], chart["song"], chart["level"]),
                "wrong shared_c chart")
        if chart["slot"] != "nov":
            require(line["撮影"] == "未撮影" and not any(line[k] for k in contributor.HEADER[8:])
                    and "source" not in r, "unexpected shared_c observation")
            continue
        source = line["撮影フォルダ"].replace(chr(92), "/").rstrip("/").removeprefix("captures/")
        require(source in SOURCES and source not in samples and source == r["source"]
                and line["撮影"] == "実写" and valid_hash(r["jpeg"]) and valid_hash(r["digest"])
                and r["jpeg"] == line["JPEG_SHA256"] and r["value"] == line["hash16"],
                "wrong or duplicate capture")
        decision, obs = export["decisions"][source], export["observations"][source]
        require(decision["status"] == "example" and decision["key"] == key
                and decision["digest"] == obs["digest"] == r["digest"]
                and obs["song"] == chart["song"] and obs["slot"] == "nov"
                and obs["meta_sha256"] is None and obs["invalid"] is False
                and obs["reason"] == decision["reason"] and decision["reason"].strip(), "review mismatch")
        samples[source] = dict(r, scale_from_csv=[line["sx"], line["sy"]])
    require(samples.keys() == SOURCES and {r["song"] for r in samples.values()} == set(SHARED_C)
            and all(len({r[field] for r in samples.values()}) == 6 for field in ("digest", "jpeg"))
            and ledger["exceptions"]["shared_c"]["approved_sources"] ==
            {source: r["digest"] for source, r in samples.items()}, "incomplete or duplicate evidence")
    return samples


def _measure(root, calibration, index, source, record, observation):
    folder = io.safe_path(root / source)
    require({p.name for p in folder.iterdir()} == set(io.SIZES), "expected five original PNG crops")
    payloads = {k: io.read_bytes(folder / k, io.MAX_PNG_BYTES) for k in sorted(io.SIZES)}
    require(io.capture_digest(payloads.items()) == record["digest"], "altered JPEG-derived crop set")
    images = {k: io.decode_png(data, io.SIZES[k]) for k, data in payloads.items()}
    row = io.analyze_images(images, calibration)
    chart = index.charts[record["key"]]
    levels = {v["slot"]: v["level"] for v in index.charts.values() if v["song"] == chart["song"]}
    require(not contributor.reading(row, chart, [levels[k] for k in ("nov", "adv", "exh", "APPEND")])
            and observation["levels"] == row["levels"], "screen reading mismatch")
    # analyze_images computes registration_hash from the actual 384x384 jacket.
    h = row["hash16"]
    require(valid_hash(h) and h == record["value"], "JPEG-derived hash mismatch")
    result = evaluate(index, int(h, 16), "nov", DEFAULT.min_tab_margin)
    hits = result["exceptions"]
    require(len(hits) == 1 and hits[0]["group"] == "shared_c" and hits[0]["distance"] <= RADIUS
            and result["reason"] == "title_required" and result["selected_key"] is None,
            "not a shared_c hold")
    return dict(key=record["key"], source=source, song=chart["song"], slot=row["slot"],
                levels=row["levels"], right_slot=row["right_check"]["matched_slot"],
                jpeg_sha256_from_csv=record["jpeg"], scale_from_csv=record["scale_from_csv"],
                crop_digest=record["digest"], review_reason_sha256=digest(observation["reason"].encode()),
                jacket_sha256=digest(payloads["jacket.png"]), hash16=h, group=hits[0]["group"],
                distance=hits[0]["distance"], reason=result["reason"], selected_key=None)


def _compute(paths, index):
    raw = {name: contributor.raw(paths[name]) for name in ("ledger", "export", "csv", "old_addon", "addon")}
    require(digest(raw["addon"]) == NEW_ADDON == index.header["addon_sha256"]
            and digest(raw["old_addon"]) == OLD_ADDON, "wrong addon")
    ledger, export = parse(raw["ledger"]), parse(raw["export"])
    calibration = io.load_calibration(paths["calibration"], io.read_png, read_bytes=io.read_bytes,
                                      decode_png=io.decode_png)
    identity = export["identity"]
    require(ledger["schema"] == "select-reuse-v1" and export["schema"] == "select-jacket-review-export-v1"
            and export["synthetic"] is False and identity["addon"]["sha256"] == OLD_ADDON
            and identity["master"]["master"] == ledger["master"] == index.header["master"]
            and identity["settings"]["condition"] == "jp"
            and ledger["export_id"] == digest(raw["export"]) and ledger["csv_sha256"] == digest(raw["csv"])
            and ledger["input_id"] == fingerprint(identity)
            and fingerprint(identity["calibration"]) == fingerprint(calibration["identity"])
            and ledger["result_id"] == fingerprint(parse(raw["addon"]))
            and valid_hash(ledger["approved_preview_sha256"]), "wrong registration evidence")
    samples = _examples(ledger, export, raw["csv"], index, parse(raw["old_addon"]), parse(raw["addon"]))
    rows = [_measure(paths["root"], calibration, index, s, samples[s], export["observations"][s])
            for s in sorted(samples)]
    print("shared_c: verifying static distances", flush=True)
    return dict(inputs={k: digest(v) for k, v in raw.items()} | {"calibration": fingerprint(calibration["identity"])},
                conditions=dict(origin="registration_jpeg_crops", independent=False, algorithm=ALGORITHM,
                                region=list(region((384, 384))), fixed_slot="nov", fixed_margin=DEFAULT.min_tab_margin,
                                condition="jp", radius=RADIUS), rows=rows, static=static(raw["old_addon"], index))


def verify(directory, index):
    """Reopen local inputs at every gate. Never trust an earlier success summary."""
    directory = io.safe_path(directory)
    manifest = parse(contributor.raw(directory / "inputs.json"))
    require(set(manifest) == set(FILES) and all(isinstance(v, str) and Path(v).is_absolute()
                                                for v in manifest.values()), "bad supplement paths")
    result = _compute({k: io.safe_path(v) for k, v in manifest.items()}, index)
    require(fingerprint(result) == fingerprint(parse(contributor.raw(directory / "results.json"))),
            "supplement changed")
    return result


def main(argv=None):
    from tools.select_independent import model
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (*FILES, "out"):
        parser.add_argument("--"+name.replace("_", "-"), type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        paths = {name: io.safe_path(getattr(args, name)) for name in FILES}
        out = io.safe_path(args.out, missing=True)
        io.check_output(paths["root"], out, [p.parent if k in ("csv", "calibration", "export", "ledger")
                                              else p for k, p in paths.items()])
        _, index = model(paths["addon"])
        result = _compute(paths, index)
        out.mkdir()
        for name, data in (("inputs", paths), ("results", result)):
            with (out / (name + ".json")).open("x", encoding="utf-8") as fp:
                json.dump(data, fp, default=str, ensure_ascii=False, indent=2)
    except (ValueError, KeyError, TypeError, OSError, csv.Error) as exc:
        parser.exit(1, f"STOP supplement: {exc}\n")
    print("shared_c: registration JPEG crops 6/6 held; not independent Spout evidence", result["static"])


if __name__ == "__main__":
    main()
