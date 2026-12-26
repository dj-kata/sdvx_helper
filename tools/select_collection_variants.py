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
    BOXES, Detector, _RECAPTURE_CENTER, _collection_text_masks, _matching_text_shift,
    _recapture_panes_match, _similar_text_position, crop_digest, load_calibration,
)
from tools.select_propose_image import (
    SLOTS, TITLE_BOXES, DIGIT_X, DIGIT_WIDTH, DIGIT_HEIGHT, TAB_X,
    digit_crop, legacy_hash, tab_measure,
)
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


# The new path is deliberately conservative: a small photometric change
# cannot turn a high-contrast stroke into background, nor excuse even one
# unexplained strongly colored pixel. These are local approval limits, NOT
# OCR, global title matching or duplicate-capture thresholds.
_WEAK_RGB = 6
_PANES = ("left title", "artist", "right title")


@dataclass(frozen=True)
class VariantEvidence:
    approved: bool
    reason: str
    trackable: bool = False  # wait only; never save or send a key


def _weak_rgb(a, b):
    return np.max(np.abs(np.asarray(a, dtype=np.int16) -
                         np.asarray(b, dtype=np.int16))) <= _WEAK_RGB


def _glyph_support(gray, background):
    # Reference-position foreground from full resolution, not a resized
    # hash or a substring. Use local row contrast as well as brightness
    # so low-amplitude background shading cannot count as letters.
    return (gray >= 75) & (gray - background >= 28)


def _positioned_glyphs(a, b):
    if not _weak_rgb(a, b):
        return False
    current = np.asarray(a.convert("L"), dtype=np.int16)
    reference = np.asarray(b.convert("L"), dtype=np.int16)
    # Pin the contrast threshold to the approved row. Measuring the two
    # backgrounds independently can make a changed background pixel move
    # the median and flip *unchanged* borderline ink elsewhere in the row.
    # A shared threshold keeps equal RGB pixels equal while still requiring
    # actual ink-position equality and the original per-channel RGB bound.
    background = np.median(reference, axis=1, keepdims=True)
    x, y = _glyph_support(current, background), _glyph_support(reference, background)
    rows, cols = np.nonzero(x)
    return (len(cols) >= 45 and np.ptp(cols) >= 12 and np.ptp(rows) >= 5
            and np.array_equal(x, y))


def _level_evidence(parts, reference):
    a, b = parts["levels"], reference["levels"]
    # A tab contrast/background difference cannot change its selected slot.
    # The reference and live observations have already passed Detector;
    # compare the independently rendered tab and each digit again.
    if tab_measure(a)[0] != tab_measure(b)[0]:
        return "selected level tab changed"
    for slot in SLOTS:
        for position in ("tens", "ones"):
            x, y = digit_crop(a, slot, position), digit_crop(b, slot, position)
            if (np.max(np.abs(x-y)) > _WEAK_RGB/85 + 1e-6
                    or not np.array_equal(x > .5, y > .5)):
                return "level digit position/shape changed"
    if not _weak_rgb(a, b):
        return "level background/appearance differs beyond weak RGB limit"
    return None


def _region_evidence(parts, reference):
    # R31's outer-only path remains independent. For a nonexact title/level
    # background, the full RGB crops bound changes outside glyph subregions
    # too. Compare each named pane independently, at its original position.
    level_problem = _level_evidence(parts, reference)
    pane_ok = []
    for file, box in TITLE_BOXES:
        a, b = parts[file.removesuffix(".png")].crop(box), reference[file.removesuffix(".png")].crop(box)
        pane_ok.append(_positioned_glyphs(a, b))
    whole_weak = all(_weak_rgb(parts[name], reference[name]) for name in ("title", "title_right"))
    if level_problem is None and all(pane_ok) and whole_weak:
        return VariantEvidence(True, "static glyph positions; weak background differences")
    # Preserve the old full-text path for complete masks, but not strong
    # isolated RGB changes that disappear during resizing. Do not reuse the
    # clip-status exclusion newly enabled for general collection titles.
    masks = _collection_text_masks(parts, clipped_status=False)
    approved_masks = _collection_text_masks(reference, clipped_status=False)
    if level_problem is None and whole_weak and _recapture_panes_match(masks, approved_masks):
        return VariantEvidence(True, "complete stationary title panes; weak background differences")
    # Waiting is allowed only with the independently fixed artwork, badge,
    # slot/level digits, artist and both titles consistent with this reference.
    # A shift is never approved, even if the overlapping visible text matches.
    shifted = [False, False, False]
    for i in (0, 2):
        if not pane_ok[i]:
            shifted[i] = (not _similar_text_position(approved_masks[i], masks[i])
                          and _matching_text_shift(approved_masks[i], masks[i]))
    surroundings_weak = True
    for name in ("title", "title_right"):
        a, b = parts[name], reference[name]
        outside = np.ones((a.height, a.width), dtype=bool)
        for file, (x, y, right, bottom) in TITLE_BOXES:
            if file == name + ".png":
                outside[y:bottom, x:right] = False
        diff = np.abs(np.asarray(a, dtype=np.int16)-np.asarray(b, dtype=np.int16))
        surroundings_weak &= bool(np.max(diff[outside]) <= _WEAK_RGB)
    trackable = (level_problem is None and surroundings_weak and pane_ok[1]
                 and all(pane_ok[i] or shifted[i] for i in (0, 2)) and any(shifted))
    bad = [name for name, ok in zip(_PANES, pane_ok, strict=True) if not ok]
    if trackable:
        return VariantEvidence(False, "reference title position differs (possible marquee); "
                               + ", ".join(bad), True)
    problems = [level_problem] if level_problem else []
    if bad:
        problems.append("reference glyph/position or RGB differs: " + ", ".join(bad))
    if not surroundings_weak:
        problems.append("title surrounding background/appearance differs beyond weak RGB limit")
    return VariantEvidence(False, "; ".join(problems) or "reference appearance not confirmed")


def _rgb_stats(current, reference, mask=None):
    a, b = np.asarray(current, dtype=np.int16), np.asarray(reference, dtype=np.int16)
    if a.shape != b.shape or a.ndim != 3 or a.shape[2] != 3:
        raise ValueError("RGB comparison needs equal three-channel crops")
    delta = np.max(np.abs(a - b), axis=2)
    if mask is not None:
        delta = delta[mask]
    return {"pixels": int(delta.size),
            "max_rgb": int(delta.max(initial=0)),
            "changed": int(np.count_nonzero(delta)),
            "over_weak_rgb": int(np.count_nonzero(delta > _WEAK_RGB))}


def _pane_stats(a, b):
    # Exactly the same reference row median as the approval gate. Counts
    # describe evidence, not a new threshold or a substitute for the RGB gate.
    current = np.asarray(a.convert("L"), dtype=np.int16)
    reference = np.asarray(b.convert("L"), dtype=np.int16)
    baseline = np.median(reference, axis=1, keepdims=True)
    x = _glyph_support(current, baseline)
    y = _glyph_support(reference, baseline)
    return {"rgb": _rgb_stats(a, b),
            "glyph_changed": int(np.count_nonzero(x != y)),
            "current_glyph_pixels": int(x.sum()),
            "reference_glyph_pixels": int(y.sum()),
            "background": _rgb_stats(a, b, ~(x | y)),
            "max_row_median_delta": float(np.abs(
                np.median(current, axis=1, keepdims=True) - baseline).max(initial=0))}


def _geometry_stats(geometry):
    if geometry is None:
        return None
    size, bounds, flip_y, rotation = geometry
    return {"input_size": list(size), "bounds": list(bounds),
            "flip_y": bool(flip_y), "rotation": int(rotation)}


def _region_stats(parts, prior):
    center = parts["jacket"].crop(_RECAPTURE_CENTER)
    report = {
        "jacket_center": _rgb_stats(center, prior["jacket"].crop(_RECAPTURE_CENTER)),
        "jacket_center_luma_std": float(np.std(np.asarray(center.convert("L")))),
        "difficulty": _rgb_stats(parts["difficulty"], prior["difficulty"]),
        "levels": _rgb_stats(parts["levels"], prior["levels"]),
        "panes": {}, "title_surroundings": {},
    }
    for label, (file, box) in zip(_PANES, TITLE_BOXES, strict=True):
        name = file.removesuffix(".png")
        report["panes"][label] = _pane_stats(parts[name].crop(box), prior[name].crop(box))
    for name in ("title", "title_right"):
        outside = np.ones((parts[name].height, parts[name].width), dtype=bool)
        for file, (x, y, right, bottom) in TITLE_BOXES:
            if file == name + ".png":
                outside[y:bottom, x:right] = False
        report["title_surroundings"][name] = _rgb_stats(parts[name], prior[name], outside)

    a, b = parts["levels"], prior["levels"]
    current_tab, current_measure = tab_measure(a)
    reference_tab, reference_measure = tab_measure(b)
    report["tabs"] = {"current": current_tab, "reference": reference_tab,
                      "current_measure": current_measure, "reference_measure": reference_measure,
                      "rgb": {}}
    outside = np.ones((a.height, a.width), dtype=bool)
    for slot, x in zip(SLOTS, TAB_X, strict=True):
        box = (x, 4, x+62, 16)
        outside[4:16, x:x+62] = False
        report["tabs"]["rgb"][slot] = _rgb_stats(a.crop(box), b.crop(box))
    report["digits"] = {}
    for slot, start in zip(SLOTS, DIGIT_X, strict=True):
        report["digits"][slot] = {}
        for i, position in enumerate(("tens", "ones")):
            left = start + i*DIGIT_WIDTH
            box = (left, 20, left+DIGIT_WIDTH, 20+DIGIT_HEIGHT)
            outside[20:20+DIGIT_HEIGHT, left:left+DIGIT_WIDTH] = False
            x, y = digit_crop(a, slot, position), digit_crop(b, slot, position)
            delta = np.abs(x-y)
            report["digits"][slot][position] = {
                "rgb": _rgb_stats(a.crop(box), b.crop(box)),
                "value_changed": int(np.count_nonzero(delta)),
                "binary_shape_changed": int(np.count_nonzero((x > .5) != (y > .5))),
                "max_normalized_delta": float(delta.max(initial=0)),
                "over_weak_value": int(np.count_nonzero(delta > _WEAK_RGB/85 + 1e-6)),
            }
    report["level_background"] = _rgb_stats(a, b, outside)
    return report


@dataclass(frozen=True)
class VariantPolicy:
    """Prepared authorization for one song, pinned to reviewed source frames."""

    root: Path
    references: tuple
    calibration_identity: dict | None = None

    def establishes(self, ob):
        return self.assess(ob).approved

    def diagnose(self, ob):
        """Read-only integer/float counts for the exact observation being saved.

        No file names, source pixels, image hashes or private configuration are
        returned. Always retain the actual assess() verdict even if ancillary
        comparison metrics fail. Never use the report to grant authorization.
        """
        evidence = self.assess(ob)
        applicable = ob.slot in (0, 2, 3) and ob.kind == "song"
        report = {"slot": SLOTS[ob.slot] if type(ob.slot) is int and ob.slot in range(4) else None,
                  "applicable": applicable, "approved": bool(evidence.approved),
                  "reason": evidence.reason, "trackable": bool(evidence.trackable)}
        if not applicable:
            return report
        ref = self.references[{0: 0, 2: 1, 3: 2}[ob.slot]]
        report["reference_levels"] = list(ref.levels)
        report["observed_levels"] = list(ob.levels) if ob.levels is not None else None
        report["levels_equal"] = tuple(ob.levels or ()) == ref.levels
        report["geometry_equal"] = ob.geometry == ref.geometry
        try:
            report["reference_geometry"] = _geometry_stats(ref.geometry)
            report["observed_geometry"] = _geometry_stats(ob.geometry)
            if ref.parts is None or crop_digest(ref.parts) != ref.digest:
                raise ValueError("reference crops unavailable/changed")
            if ob.parts is None or crop_digest(ob.parts) != getattr(ob.sig, "exact_key", None):
                raise ValueError("current crop signature invalid")
            report["regions"] = _region_stats(ob.parts, ref.parts)
        except (OSError, TypeError, ValueError, AttributeError, IndexError, KeyError):
            report["metrics_unavailable"] = True
        return report


    def assess(self, ob):
        if (ob.slot not in (0, 2, 3) or ob.kind != "song"
                or getattr(ob, "parts", None) is None or ob.sig is None):
            return VariantEvidence(False, "reference slot/selection not established")
        ref = self.references[{0: 0, 2: 1, 3: 2}[ob.slot]]
        if ob.geometry != ref.geometry:
            return VariantEvidence(False, "reference input geometry differs")
        if tuple(ob.levels or ()) != ref.levels:
            return VariantEvidence(False, "reference level list differs")
        try:
            digest = crop_digest(ob.parts)
            if digest != getattr(ob.sig, "exact_key", None):
                return VariantEvidence(False, "current crop signature differs")
            if digest == ref.digest:
                return VariantEvidence(True, "exact reference")
            if ref.parts is None or crop_digest(ref.parts) != ref.digest:
                return VariantEvidence(False, "reference crops unavailable/changed")
            parts, prior = ob.parts, ref.parts
            center = parts["jacket"].crop(_RECAPTURE_CENTER)
            if center.tobytes() != prior["jacket"].crop(_RECAPTURE_CENTER).tobytes():
                return VariantEvidence(False, "jacket center/BEST differs")
            if np.std(np.asarray(center.convert("L"))) < 12:
                return VariantEvidence(False, "jacket center insufficient signal")
            if parts["difficulty"].tobytes() != prior["difficulty"].tobytes():
                return VariantEvidence(False, "right difficulty badge differs")
            if _approved_outer_only(parts, prior):
                return VariantEvidence(True, "only jacket outer area differs")
            return _region_evidence(parts, prior)
        except (OSError, TypeError, ValueError, AttributeError, IndexError):
            return VariantEvidence(False, "reference/current crop evidence invalid")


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
