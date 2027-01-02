"""Build, verify or reproduce a v4 file without extracting to disk."""
import argparse
from pathlib import Path

from src.musiclist_v4 import ADDON, V3, LIMITS, atomic_write, bounded, digest, encode, verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--verify", type=Path)
    modes.add_argument("--from-v4", type=Path)
    modes.add_argument("--v3", type=Path)
    parser.add_argument("--addon", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.verify:
        if args.out or args.addon:
            parser.error("verify is read-only")
        raw = bounded(args.verify)
    else:
        if not args.out or (args.v3 and not args.addon):
            parser.error("--out and either --from-v4 or --v3 with --addon required")
        for source in (args.addon, args.v3, args.from_v4):
            if source and args.out.resolve() == source.resolve():
                parser.error("choose a distinct output")
        old = verify(bounded(args.from_v4)) if args.from_v4 else None
        raw = encode(old.v3 if old else bounded(args.v3, LIMITS[V3]),
                     bounded(args.addon, LIMITS[ADDON]) if args.addon else old.addon)
    bundle = verify(raw)
    if args.out:
        atomic_write(args.out, raw)
    print(bundle.sha, len(raw), digest(bundle.v3), digest(bundle.addon),
          bundle.counts, bundle.exceptions, "approval=null")


if __name__ == "__main__":
    main()
