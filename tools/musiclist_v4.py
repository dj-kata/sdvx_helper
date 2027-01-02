"""Build, verify or reproduce a v4 file without extracting to disk."""
import argparse
import sys
from pathlib import Path

from src.musiclist_v4 import ADDON, APPROVAL, V3, LIMITS, atomic_write, bounded, digest, encode, verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", type=Path)
    modes.add_argument("--from-v4", type=Path)
    parser.add_argument("--v3", type=Path)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--addon", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.verify:
        if args.out or args.addon or args.v3:
            parser.error("verify is read-only")
        raw = bounded(args.verify)
    else:
        if not args.out or not (args.from_v4 or (args.v3 and args.addon)):
            parser.error("--out and either --from-v4 or --v3 with --addon required")
        for source in (args.addon, args.v3, args.from_v4, args.approval):
            if source and args.out.resolve() == source.resolve():
                parser.error("choose a distinct output")
        old = verify(bounded(args.from_v4)) if args.from_v4 else None
        v3 = bounded(args.v3, LIMITS[V3]) if args.v3 else old.v3
        addon = bounded(args.addon, LIMITS[ADDON]) if args.addon else old.addon
        approval = b"null"
        if args.approval:
            approval = bounded(args.approval, LIMITS[APPROVAL])
        elif old:
            if (old.v3, old.addon) == (v3, addon):
                approval = old.approval_raw
            else:
                print("v3/addon changed: resetting approval to null", file=sys.stderr)
        raw = encode(v3, addon, approval)
    bundle = verify(raw)
    if args.out:
        atomic_write(args.out, raw)
    print(bundle.sha, len(raw), digest(bundle.v3), digest(bundle.addon),
          bundle.counts, bundle.exceptions,
          "approval=null" if bundle.approval is None else "approval=object (not authorised)")


if __name__ == "__main__":
    main()
