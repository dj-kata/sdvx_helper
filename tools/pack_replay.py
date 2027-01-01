"""Offline boundary regression for verified automatic ZIPs. No live adapters.

Replay an explicit F8 before each recorded group. Timing is synthetic, never
evidence about the user's actions, Spout transitions or a real submission.
"""
import argparse
from hashlib import file_digest
from itertools import groupby
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from tools import pack_archive as archive, pack_manual, select_collection_capture as cap
from tools.select_propose import require, safe_path


def _sha(path):
    with safe_path(path).open("rb") as stream:
        return file_digest(stream, "sha256").digest()


def replay(path, *, reverse=False):
    """Verify originals, test grouping and round-trip privately, return no pixels."""
    before = _sha(path)
    with TemporaryDirectory(prefix="sdvx-replay-") as tmp:
        root = safe_path(Path(tmp))
        source = root / "source"
        source.mkdir()
        original = archive._read(path, source)
        require(original["schema"] == "sdvx-pack-v1" and 0 < original["songs"] <= pack_manual.LIMIT,
                "expected a nonempty automatic pack within the manual limit")
        groups, folders, results = [], [], []
        for song, charts in groupby(original["captures"], key=lambda row: row["song"]):
            ordered = list(charts)
            if reverse:
                ordered.reverse()
            levels = tuple(ordered[0]["levels"])
            group = []
            for index, row in enumerate(ordered):
                folder = source / row["path"]
                signature = cap.Signature.make(cap.read_parts(folder))
                if not index:
                    decision = pack_manual.explicit_boundary(groups, signature, levels)
                    results.append(dict(song=song, slot=row["slot"], evidence=decision))
                elif not all(prior.same_song(signature) for prior in group):
                    results[-1]["within_song_mismatch"] = row["slot"]
                group.append(signature)
                # Replace metadata in a temporary copy only, not in the source ZIP.
                # Four synthetic observations 300ms apart model a settled still.
                meta = folder / "meta.json"
                value = json.loads(meta.read_bytes())
                value.update(simulated=True, stability="live_stable", stable=True,
                             source=dict(method="spout", collection_mode="manual",
                                         manual_song=song, manual_start="F8" if not index else "continuation",
                                         stable_frames=4, stable_ms=900))
                meta.write_bytes(archive._encode(value))
                folders.append(folder)
            groups.append((levels, group))
        report = dict(simulation=True, order="reverse" if reverse else "original",
                      groups=results, charts=len(folders), roundtrip=False)
        if all(r["evidence"] in pack_manual.ACCEPTED_BOUNDARIES
               and "within_song_mismatch" not in r for r in results):
            reason = "manual_observed" if original["complete"] else "manual_partial"
            bundle = archive.build(root, folders, reason, "0"*40, original["calibration"],
                                   simulated=True, manual=True)
            checked = archive.extract(bundle, root / "rechecked", simulated=True)
            require(not checked["complete"] and checked["simulated"]
                    and checked["observed_complete"] == original["complete"]
                    and checked["charts"] == len(folders) and checked["songs"] == len(groups),
                    "unexpected replay result")
            report["roundtrip"] = True
    require(before == _sha(path), "source ZIP changed during replay")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="+")
    parser.add_argument("--reverse", action="store_true", help="reverse slots within each song")
    args = parser.parse_args()
    ok = True
    for number, path in enumerate(args.archive, 1):
        try:
            result = replay(path, reverse=args.reverse)
        except (OSError, ValueError, BadZipFile, KeyError, TypeError, RuntimeError, EOFError):
            result = dict(simulation=True, roundtrip=False, error="archive_or_replay_invalid")
        print(json.dumps(dict(index=number, **result)), flush=True)
        ok &= result["roundtrip"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
