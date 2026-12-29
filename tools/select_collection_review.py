"""Freeze a local capture set and open PR4/PR5 without registering anything.

Each review round owns a byte-for-byte PNG/meta snapshot. Reusing a round
requires identical source inventory, configuration and independently validated
PR4/PR5 inputs. A new round never modifies an earlier review or capture.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile

from tools import select_propose as proposal
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs, _registration_safe_root
from src.select_addon import parse
from tools.select_collection_capture import REVIEW_MARKER as MARKER, REVIEW_PREPARING


def _fingerprint(payload):
    return hashlib.sha256(payload).hexdigest()


def _manifest(root):
    """Capture every PR4 input (including invalid/missing chart directories)."""
    _registration_safe_root(root)
    rows = []
    for folder in proposal.discover(root):
        source = folder.relative_to(root).as_posix()
        if folder.is_file():
            data = proposal.read_bytes(folder, proposal.MAX_PNG_BYTES)
            rows.append({"source": source, "type": "file", "sha256": _fingerprint(data)})
            continue
        proposal.require(folder.is_dir(), "non-ordinary capture")
        files = []
        if proposal.is_manual_path(folder, root):
            # Keep the complete manual record, including invalid extra
            # ordinary files, so freezing cannot turn invalid into valid.
            paths = sorted(folder.iterdir())
            proposal.require(all(path.is_file() for path in paths),
                             "invalid manual capture structure")
        else:
            paths = sorted((*folder.glob("*.png"), folder / "meta.json",
                            folder / proposal.MANUAL_META))
        for path in paths:
            if not path.exists():
                continue
            limit = proposal.MAX_JSON_BYTES if path.suffix == ".json" else proposal.MAX_PNG_BYTES
            data = proposal.read_bytes(path, limit)
            files.append({"name": path.name, "sha256": _fingerprint(data)})
        rows.append({"source": source, "type": "directory", "files": files})
    return rows


def _copy(root, snapshot, manifest):
    snapshot.mkdir()
    for row in manifest:
        src, dest = root / row["source"], snapshot / row["source"]
        if row["type"] == "file":
            dest.parent.mkdir(parents=True, exist_ok=True)
            proposal.safe_path(dest.parent)
            data = proposal.read_bytes(src, proposal.MAX_PNG_BYTES)
            proposal.require(_fingerprint(data) == row["sha256"], "capture changed during snapshot")
            with dest.open("xb") as out:
                out.write(data)
        else:
            dest.mkdir(parents=True, exist_ok=True)
            proposal.safe_path(dest)
            for f in row["files"]:
                limit = proposal.MAX_JSON_BYTES if f["name"].endswith(".json") else proposal.MAX_PNG_BYTES
                data = proposal.read_bytes(src / f["name"], limit)
                proposal.require(_fingerprint(data) == f["sha256"], "capture changed during snapshot")
                with (dest / f["name"]).open("xb") as out:
                    out.write(data)
    proposal.require(_manifest(snapshot) == manifest and _manifest(root) == manifest,
                     "capture set changed while freezing; repeat with stable source")


def _config(calibration, addon, condition, synthetic_master):
    cal = proposal.load_calibration(calibration, proposal.read_png,
                                    read_bytes=proposal.read_bytes, decode_png=proposal.decode_png)
    _, charts, header = proposal.load_master(synthetic_master)
    _, addon_id = proposal.load_addon(addon, header, charts)
    identity = {"calibration": cal["identity"], "master": header, "addon": addon_id,
                "condition": condition, "settings": proposal.SETTINGS,
                "paths": {"calibration": str(calibration), "addon": str(addon) if addon else None,
                          "synthetic_master": str(synthetic_master) if synthetic_master else None}}
    protected = tuple(calibration.parent / p["image"] for p in cal["identity"]["templates"])
    return identity, protected


def review_round(root, rounds, calibration, *, addon=None, condition=None,
                 synthetic_master=None, status=print):
    """Return (ReviewSession, round_path, resumed). No GUI or PR1 writes here."""
    root, calibration = proposal.safe_path(root), proposal.safe_path(calibration)
    rounds = proposal.safe_path(rounds, missing=True)
    addon = proposal.safe_path(addon) if addon else None
    synthetic_master = proposal.safe_path(synthetic_master) if synthetic_master else None
    proposal.require(root.is_dir(), "capture root must exist")
    config, templates = _config(calibration, addon, condition, synthetic_master)
    protected = (root, proposal.REPO, calibration, proposal.MASTER, addon.parent if addon else None,
                 synthetic_master, *templates)
    proposal.require(not any(proposal.overlap(rounds, proposal.safe_path(p))
                             for p in protected if p is not None),
                     "review output overlaps capture, repository or calibration/addon")
    markers = ("review_state.json", "decisions.json", "demo-decisions.json",
               "proposals.json", "addon.json", "export.json", "addon.transaction",
               "addon.next", "local_approvals.json", ".collector.lock",
               "collection-progress.json", MARKER, REVIEW_PREPARING)
    proposal.require(not any((parent / name).exists() or (parent / name).is_symlink()
                             for parent in (rounds, *rounds.parents) for name in markers),
                     "review rounds folder overlaps an existing work/result")
    proposal.require(proposal.safe_path(rounds.parent).is_dir(), "review parent must exist")
    rounds.mkdir(exist_ok=True)
    proposal.require(proposal.safe_path(rounds).is_dir(), "invalid review directory")
    status("収集集合と参照設定を照合中（画像のSHA-256）")
    inventory = _manifest(root)
    proposal.require(bool(inventory), "撮影がありません")
    identity = {"schema": 1, "source_root": str(root), "inventory": inventory, "config": config}
    # Only ordinary completed rounds with this exact identity can be reused.
    for candidate in sorted(rounds.glob("round-*"), reverse=True):
        try:
            candidate = proposal.safe_path(candidate)
            if not candidate.is_dir() or not (candidate / MARKER).is_file():
                continue
            given = parse(proposal.read_bytes(candidate / MARKER, 8 * proposal.MAX_JSON_BYTES))
            if given != identity or _manifest(candidate / "captures") != inventory:
                continue
            status("同一収集集合の既存レビューを再検証中")
            inputs = load_inputs(candidate / "captures", candidate / "report" / "proposals.json",
                                 calibration, addon=addon, condition=condition,
                                 synthetic_master=synthetic_master)
            session = ReviewSession(inputs, candidate / "work", resume=True)
            proposal.require(_manifest(root) == inventory and _config(calibration, addon, condition,
                             synthetic_master)[0] == config, "source/settings changed during resume")
            return session, candidate, True
        except (OSError, ValueError, KeyError, TypeError, UnicodeError) as exc:
            status("既存レビューは再利用しません: " + str(exc))
    path = Path(tempfile.mkdtemp(prefix="round-", dir=rounds))
    # Reserve even a failed or interrupted preparation. The completed
    # identity marker remains last and is required for resume.
    with (path / REVIEW_PREPARING).open("x", encoding="utf-8") as out:
        out.write("ReviewNew snapshot preparation\n")
    snapshot = path / "captures"
    status("新規の隔離レビュー集合へコピー中")
    _copy(root, snapshot, inventory)
    status("固定集合でPR4仮提案を生成中（承認・登録はしません）")
    proposal.run(snapshot, path / "report", calibration, addon=addon, condition=condition,
                 synthetic_master=synthetic_master)
    status("PR5入力の再検証と新規作業先を準備中")
    inputs = load_inputs(snapshot, path / "report" / "proposals.json", calibration,
                         addon=addon, condition=condition, synthetic_master=synthetic_master)
    proposal.require(_manifest(snapshot) == inventory and _manifest(root) == inventory
                     and _config(calibration, addon, condition, synthetic_master)[0] == config,
                     "source/settings changed while preparing review")
    session = ReviewSession(inputs, path / "work")
    # Marker last: partial copies/results cannot be resumed.
    with (path / MARKER).open("x", encoding="utf-8", newline="\n") as out:
        json.dump(identity, out, ensure_ascii=False, sort_keys=True, allow_nan=False)
        out.write("\n")
    (path / REVIEW_PREPARING).unlink()
    return session, path, False
