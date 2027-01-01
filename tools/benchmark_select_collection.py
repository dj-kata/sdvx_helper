"""Synthetic scale benchmark for PR6; creates only an isolated temporary tree.

Example: python -B -m tools.benchmark_select_collection --records 8629

32 generated pixel patterns are shared by read-only hardlinks in the scale
fixture. No game frames, networking, automation, registrations or user files.
The benchmark measures a warm/cache-friendly filesystem, not an HDD or a
collection with thousands of distinct real PNGs. Durable-save timing ends at
successful capture commit; it excludes the intentional post-save freshness
wait, actual game input, and Spout/GUI.
"""
from argparse import ArgumentParser
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import json
import os
import time

from tools import demo_select_propose as demo
from tools import select_collection_capture as collection
from tests.test_select_collection_capture import frame


def milliseconds(samples):
    order = sorted(samples)
    return {"median_ms": round(median(order)*1000, 3),
            "p95_ms": round(order[max(0, (95*len(order)+99)//100-1)]*1000, 3)}


def memory():
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except ImportError:
        return None


def measure(records):
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        root = base/"collection"
        with collection.Catalog(base/"seed") as catalog:
            fixtures = []
            for i in range(32):
                parts = collection.crops(frame(seed=i+1, title_seed=27+i))
                sig = collection.Signature.make(parts)
                path = catalog.save(parts, sig, {"method": "image", "stable_frames": 1})
                fixtures.append((path, sig))
        root.mkdir()
        for i in range(records):
            target = root/f"chart_{i:05}"
            target.mkdir()
            for path in fixtures[i % len(fixtures)][0].iterdir():
                os.link(path, target/path.name)
        demo.calibration(base)
        detector = collection.Detector(collection.load_calibration(base/"calibration.json"))
        for trial in range(2):
            t = time.perf_counter()
            with collection.Catalog(root) as catalog:
                rebuild = time.perf_counter()-t
                assert len(catalog.paths) == records+trial*12
                lookup, save, detect = [], [], []
                for i in range(32):
                    t = time.perf_counter()
                    assert catalog.duplicate(fixtures[i % min(records, 32)][1])
                    lookup.append(time.perf_counter()-t)
                for i in range(12):
                    src = frame(seed=40+i, title_seed=40+i)
                    t = time.perf_counter()
                    ob = detector.observe(src)
                    detect.append(time.perf_counter()-t)
                    assert ob.kind == "song", ob.reason
                    t = time.perf_counter()
                    catalog.save(ob.parts, ob.sig, {"method": "image", "stable_frames": 1},
                                 force=True, slot=ob.slot, levels=ob.levels)
                    save.append(time.perf_counter()-t)
                print(json.dumps({
                    "records_rebuilt": records+trial*12,
                    "rebuild_seconds": round(rebuild, 3),
                    "peak_rss_platform_units": memory(),  # KiB on Linux
                    "duplicate_lookup": milliseconds(lookup),
                    "detector": milliseconds(detect),
                    "capture_commit": milliseconds(save),
                }, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--records", type=int, default=8629)
    args = p.parse_args()
    if not 1 <= args.records <= 8629:
        p.error("records must be 1..8629")
    measure(args.records)
