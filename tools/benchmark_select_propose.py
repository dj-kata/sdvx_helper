"""Deterministic feature-only scale benchmark for PR4; not run by CI.

All inputs are synthetic; default measures only features, and --png-inclusive
measures demo PNG decoding, matching and JSON/HTML writing.
Run: OPENBLAS_NUM_THREADS=1 python -m tools.benchmark_select_propose --count 9000
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import shutil
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from src.select_addon import SLOTS, catalog
from tools.select_propose_match import MAX_OLD_DISTANCE, MIN_OLD_GAP, propose

LENGTHS = (380 * 28, 380 * 29, 404 * 30)
SEED = 138214


def synthetic(n, concentrated):
    """Distinct raw title vectors, three slots per song, tiny per-slot jitter."""
    rng = np.random.default_rng(SEED)
    hashes = random.Random(SEED)
    master = {"titles": {}, "jacket": {"nov": {}, "adv": {}, "exh": {}, "APPEND": {}}}
    rows, labels = [], {}
    for i in range((n+2)//3):
        song = f"S{i:05}"
        levels = [3, 8, 14, 17] if concentrated else [
            int(rng.integers(1, 6)), int(rng.integers(6,11)),
            int(rng.integers(11,16)), int(rng.integers(16,21))]
        master["titles"][song] = [song, "Artist", "", *levels]
        old = hashes.getrandbits(64)
        master["jacket"]["nov"][song] = f"{old:016x}"
        # Text-like sparse 128-pixel blocks. Every song has distinct positions;
        # each of its three captures shares the broad pattern, but has distinct
        # pixel bytes (jitter). Exact duplicate grouping is not a shortcut.
        base = []
        for length in LENGTHS:
            pixels = np.zeros(length, dtype=np.uint8)
            for block in rng.choice(length // 128, 6, replace=False):
                pos = int(block)*128
                spots = rng.choice(128, 32, replace=False) + pos
                pixels[spots] = rng.integers(40,146,size=32,dtype=np.uint8)
            base.append(pixels)
        for j, slot in enumerate(("nov","adv","exh")):
            if len(rows) >= n:
                break
            source = f"chart_{i:05}_{slot}"
            features = tuple(vector.copy() for vector in base)
            for vector in features:
                vector[-1] = j + 1
            old_value = old if j == 0 else hashes.getrandbits(64)
            rows.append({"source": source, "digest": sha256(source.encode()).hexdigest(),
                         "slot": slot, "levels": levels.copy(),
                         "hash8": f"{old_value:016x}", "hash16": f"{hashes.getrandbits(256):064x}",
                         "features": features, "reasons": []})
            labels[source] = sha256((song + SLOTS[slot]).encode()).hexdigest()
    return rows, master, labels


def peak_mib():
    try:
        import resource
        import sys
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return raw / (1024**2 if sys.platform == "darwin" else 1024)
    except ImportError:
        return None


def run(n, concentrated):
    start = perf_counter()
    rows, master, labels = synthetic(n, concentrated)
    charts = catalog(master["titles"])
    generated = perf_counter()
    propose(rows, master, charts)
    matched = perf_counter()
    counts = Counter(r["status"] for r in rows)
    wrong = sum(r["proposal_key"] is not None and r["proposal_key"] != labels[r["source"]]
                for r in rows)
    feature_bytes = sum(v.nbytes for r in rows for v in r["features"])
    for r in rows:
        del r["features"]
    size = len(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    finished = perf_counter()
    return {"seed": SEED, "captures": n, "level_buckets": len({tuple(r["levels"]) for r in rows}),
            "feature_lengths": LENGTHS, "feature_bytes": feature_bytes,
            "generation_seconds": round(generated-start, 3),
            "matching_seconds": round(matched-generated, 3),
            "serialization_seconds": round(finished-matched, 3),
            "peak_process_mib": peak_mib(), "rows_json_bytes": size,
            "counts": dict(counts), "evaluation_granularity": "chart",
            "wrong_against_synthetic_labels": wrong}


def png_inclusive(n):
    """Synthetic same-level scale test with duplicate-heavy capture PNGs.

    Fixture generation is excluded, but the measured interval includes read,
    OCR, matching and both output files. Uses hardlinks when supported; this
    is not a physical HDD or unique-image throughput test.
    """
    from tools.demo_select_propose import generate
    from tools.select_propose import run as cli_run

    seed = 6154
    with TemporaryDirectory(prefix="sdvx-proposal-scale-") as tmp:
        root_tmp = Path(tmp)
        base = root_tmp / "fixture"
        generate(base)
        variants = sorted(p for p in (base / "captures").iterdir()
                          if p.name not in {"chart_missing", "chart_transition"})
        root = root_tmp / "scale"
        root.mkdir()
        rng = random.Random(seed)
        copy_fallback = False
        for i in range(n):
            target = root / f"chart_{i:05d}"
            target.mkdir()
            src = variants[rng.randrange(len(variants))]
            for image in src.glob("*.png"):
                try:
                    os.link(image, target / image.name)
                except OSError:
                    shutil.copyfile(image, target / image.name)
                    copy_fallback = True
        out = root_tmp / "proposals"
        start = perf_counter()
        result = cli_run(root, out, base / "calibration.json", synthetic_master=base / "master.json")
        elapsed = perf_counter() - start
        return {"seed": seed, "captures": n, "distinct_png_variants": len(variants),
                "fixture_creation_excluded": True, "duplicate_heavy": True,
                "copy_fallback": copy_fallback, "level_buckets": 1,
                "elapsed_seconds": round(elapsed, 3), "peak_process_mib": peak_mib(),
                "json_bytes": (out / "proposals.json").stat().st_size,
                "html_bytes": (out / "proposals.html").stat().st_size,
                "counts": result["counts"]}


def stage_counts(rows, master, labels):
    """Evaluation-only ablation; labels never enter proposal generation.

    Labels map relative source to {"digest": ..., "song": ..., "key": ...}
    for chart-level evaluation. The key must exist in the master catalog and
    identify that song. Legacy {"digest": ..., "song": ...} labels are still
    supported, but count only song matches; never mix the two granularities.
    Stage 1 counts only a unique old-distance winner (ties held, not insertion-
    order legacy); stage 2 adds the gap; stage 3 adds independent four-level
    matching. These are less guarded comparisons, never production suggestions.
    """
    result = {name: {"correct": 0, "wrong": 0, "held": 0} for name in
              ("distance_only", "with_gap", "with_levels", "full_proposal")}
    by_source = {}
    for row in rows:
        if row["source"] in by_source:
            raise ValueError("evaluation contains duplicate row source")
        by_source[row["source"]] = row
    if not set(labels) <= set(by_source):
        raise ValueError("evaluation contains unknown source")
    if any(not isinstance(label, dict) or "song" not in label for label in labels.values()):
        raise ValueError("invalid evaluation label")
    granularities = {"key" in label for label in labels.values()}
    if len(granularities) > 1:
        raise ValueError("mixed chart-level and song-only evaluation labels")
    chart_mode = True in granularities
    charts = catalog(master["titles"]) if chart_mode else None

    def identity(song, key):
        if not chart_mode:
            return song
        if song is None and key is None:
            return None
        if not isinstance(key, str) or key not in charts:
            raise ValueError("evaluation chart key not in master catalog")
        if charts[key]["song"] != song:
            raise ValueError("evaluation chart key/song mismatch")
        return key

    for source, label in sorted(labels.items()):
        row = by_source[source]
        digest = row.get("digest")
        if (not isinstance(digest, str) or len(digest) != 64
                or any(ch not in "0123456789abcdef" for ch in digest)
                or label.get("digest") != digest):
            raise ValueError("evaluation digest mismatch")
        if not isinstance(label["song"], str) or not label["song"]:
            raise ValueError("invalid evaluation label song")
        truth = identity(label["song"], label.get("key"))
        candidates = row["candidates"]
        # Check candidate identities even when a later guard holds the row.
        identities = [identity(c["song"], c.get("key")) for c in candidates]
        if chart_mode and any(k is None for k in identities):
            raise ValueError("evaluation candidate chart key missing")
        first = candidates[0] if candidates and not row.get("invalid") else None
        distance = (identities[0] if first and first["distance"] <= MAX_OLD_DISTANCE
                    and not row["candidate_tie"] else None)
        gap = distance if row["candidate_gap"] is not None and row["candidate_gap"] >= MIN_OLD_GAP else None
        levels = gap if gap is not None and tuple(row["levels"] or ()) == tuple(
            v or None for v in master["titles"][first["song"]][3:7]) else None
        full = identity(row["proposal_song"], row.get("proposal_key"))
        for name, candidate in zip(result, (distance, gap, levels, full), strict=True):
            result[name]["held" if candidate is None else "correct" if candidate == truth else "wrong"] += 1
    return result


def ambiguity_case():
    """A deliberately unidentifiable negative case, measured not calibrated."""
    titles = {s: [s, "artist", 120, 3, 8, 14, 17] for s in ("A", "B", "C")}
    legacy = {"nov": {"A": "ffffffff00000000", "B": "ffffffff0000000f", "C": "00000000ffffffff"},
              "adv": {"A": "aa55aa55aa55aa55"},
              "exh": {"A": "ffaa55aa55aa55aa"},
              "APPEND": {"A": "9988776655443322"}}
    master = {"titles": titles, "jacket": legacy}
    labels = {slot: sha256(("A" + SLOTS[slot]).encode()).hexdigest() for slot in legacy}
    outcomes = {}
    for excluded in ((), ("A",)):
        rows = [{"source": slot, "digest": sha256(("digest-"+slot).encode()).hexdigest(),
                 "slot": slot, "levels": [3,8,14,17], "hash8": values["A"],
                 "hash16": sha256(slot.encode()).hexdigest(), "reasons": [],
                 "features": tuple(np.array([0,125,7,100],dtype=np.uint8) for _ in range(3))}
                for slot, values in legacy.items()]
        propose(rows, master, catalog(titles), exclude_songs=excluded)
        count = Counter(r["status"] for r in rows)
        outcomes["exclude_A" if excluded else "normal"] = {
            "counts": dict(count),
            "evaluation_granularity": "chart",
            "correct": sum(r["proposal_key"] == labels[r["source"]] for r in rows),
            "wrong": sum(r["proposal_key"] not in (None, labels[r["source"]]) for r in rows),
            "stages": stage_counts(rows, master, {r["source"]: {"digest": r["digest"], "song": "A",
                                                               "key": labels[r["source"]]} for r in rows}),
        }
    return outcomes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=9000)
    parser.add_argument("--scenario", choices=("spread", "concentrated"), default="concentrated")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ambiguity", action="store_true",
                      help="measure one deliberately ambiguous excluded-song case")
    mode.add_argument("--png-inclusive", action="store_true",
                      help="read synthetic capture PNGs and write both output files")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("positive count required")
    if args.ambiguity:
        result = ambiguity_case()
    elif args.png_inclusive:
        result = png_inclusive(args.count)
    else:
        result = run(args.count, args.scenario == "concentrated")
    print(json.dumps(result, sort_keys=True))
