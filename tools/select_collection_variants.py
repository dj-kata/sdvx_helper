"""Opt-in, local authorization of one specific EXH/APPEND display pair.

No references are bundled and no authorization escapes the horizontal route.
The legacy master ranking independently establishes the official chart's
identity; it can never authorize an observation without its approved RGB crops.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from src.select_addon import parse, valid_hash
from tools import select_propose as proposal
from tools.select_collection_capture import (
    BOXES, Detector, _RECAPTURE_CENTER, _recapture_same, crop_digest, load_calibration,
)
from tools.select_propose_image import legacy_hash
from tools.select_propose_match import (
    MAX_OLD_DISTANCE, MIN_OLD_GAP, _legacy_index, _master_levels, _ranking,
)

ENV = "SDVX_COLLECTION_VARIANTS"
ANCHORS = ("nov", "exh", "APPEND")


def _require(value, message):
    if not value:
        raise ValueError(message)


@dataclass(frozen=True)
class _Reference:
    digest: bytes
    geometry: tuple
    levels: tuple
    parts: dict | None = None


def _approved_outer_only(parts, reference):
    """Prove the approved image changed only outside the jacket's center.

    Unlike the general recapture comparison, an approved reference may show
    clipped text: all four other original crops, including the exact text
    positions and all level-tab pixels, must then be byte-for-byte identical.
    This is local authorization only, never a duplicate-capture rule.
    """
    if any(parts[name].tobytes() != reference[name].tobytes()
           for name in BOXES if name != "jacket"):
        return False
    center = parts["jacket"].crop(_RECAPTURE_CENTER)
    if center.tobytes() != reference["jacket"].crop(_RECAPTURE_CENTER).tobytes():
        return False
    # Keep the recapture guard against blank or flat center evidence.
    return bool(np.std(np.asarray(center.convert("L"))) >= 12)


@dataclass(frozen=True)
class VariantPolicy:
    """Prepared authorization for one song, pinned to reviewed source frames."""

    root: Path
    references: tuple
    calibration_identity: dict | None = None

    def establishes(self, ob):
        if (ob.slot not in (0, 2, 3) or ob.kind != "song"
                or getattr(ob, "parts", None) is None or ob.sig is None):
            return False
        ref = self.references[{0: 0, 2: 1, 3: 2}[ob.slot]]
        if ob.geometry != ref.geometry or tuple(ob.levels) != ref.levels:
            return False
        # Recompute current full-resolution data rather than accepting a
        # stale/copied signature. An exact still can be approved even for
        # clipped text; if the jacket alone changes outside its center,
        # identical original text crops can still establish that position.
        try:
            digest = crop_digest(ob.parts)
            if digest != getattr(ob.sig, "exact_key", None):
                return False
            if digest == ref.digest:
                return True
            if ref.parts is None or crop_digest(ref.parts) != ref.digest:
                return False
            if _approved_outer_only(ob.parts, ref.parts):
                return True
            # Existing full-text fallback: identical badge and central RGB
            # (including BEST), unchanged level digits and complete,
            # position-matched title panes. No translation or substring match.
            return _recapture_same(ob.parts, ref.parts)
        except (OSError, TypeError, ValueError, AttributeError):
            return False


def load_policy(config_path):
    """Read a file and its relative inputs from an isolated local directory."""
    path = proposal.safe_path(config_path)
    root = path.parent
    _require(not root.is_relative_to(proposal.REPO) and not proposal.REPO.is_relative_to(root),
             "variant authorization must be in a separate private directory")
    data = parse(proposal.read_bytes(path, 16 * 1024))
    _require(isinstance(data, dict) and set(data) == {"version", "calibration", "references"}
             and type(data["version"]) is int and data["version"] == 1,
             "invalid variant authorization schema/version")
    _require(isinstance(data["references"], dict) and set(data["references"]) == set(ANCHORS),
             "NOV, EXH and APPEND references are required")

    def local(name):
        _require(isinstance(name, str) and name, "invalid private input path")
        relative = Path(name)
        _require(not relative.is_absolute() and not relative.drive and ".." not in relative.parts,
                 "variant input must be a relative path inside its private directory")
        return proposal.safe_path(root / relative)

    calibration = load_calibration(local(data["calibration"]))
    master, charts, _ = proposal.load_master()
    index = _legacy_index(master, charts, ())
    references = []
    song = None
    for slot_index, slot in zip((0, 2, 3), ANCHORS, strict=True):
        entry = data["references"][slot]
        _require(isinstance(entry, dict) and set(entry) == {"official_key", "image", "sha256"}
                 and valid_hash(entry["official_key"]) and valid_hash(entry["sha256"]),
                 "invalid chart reference record")
        key = entry["official_key"]
        chart = charts.get(key)
        _require(chart is not None and chart["slot"] == slot
                 and (song is None or chart["song"] == song),
                 "authorized official charts must name the same song and their exact slots")
        song = chart["song"]
        payload = proposal.read_bytes(local(entry["image"]), proposal.MAX_PNG_BYTES)
        _require(sha256(payload).hexdigest() == entry["sha256"],
                 "authorized reference image bytes changed")
        with Image.open(BytesIO(payload), formats=("PNG", "WEBP")) as image:
            _require(getattr(image, "n_frames", 1) == 1 and image.width * image.height <= 16_777_216,
                     "variant reference must be one bounded still frame")
            ob = Detector(calibration).observe(image)
        levels = _master_levels(master, song)
        _require(ob.kind == "song" and ob.slot == slot_index and ob.levels == levels and levels[3],
                 "variant reference disagrees with official chart slot/levels")
        # Use a positive, uniquely ranked matching record for every anchor.
        # A missing/ambiguous candidate must not authorize future movement.
        ranked = _ranking(index, slot, int(legacy_hash(ob.parts["jacket"]), 16))
        _require(len(ranked) >= 2 and ranked[0]["key"] == key
                 and ranked[0]["distance"] <= MAX_OLD_DISTANCE
                 and ranked[1]["distance"] - ranked[0]["distance"] >= MIN_OLD_GAP,
                 "variant reference lacks unique official chart evidence")
        references.append(_Reference(crop_digest(ob.parts), ob.geometry, levels, ob.parts))
    _require(len({item.geometry for item in references}) == 1
             and len({item.digest for item in references}) == 3,
             "variant references must be distinct frames from one input geometry")
    return VariantPolicy(root, tuple(references), calibration["identity"])
