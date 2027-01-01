"""Pure, offline image measurements for unapproved select proposals.

No application state, OCR libraries, runtime configuration, or master lookup.
The provisional confidence limits are local to this proposal tool; they are
not recognition/approval limits for legacy, shadow or hybrid.
"""

from hashlib import sha256
from pathlib import Path, PureWindowsPath
import stat

import numpy as np
from PIL import Image

from src.select_addon import parse
from src.select_ahash16 import registration_hash

SLOTS = ("nov", "adv", "exh", "APPEND")
DIMENSIONS = {
    "jacket.png": (384, 384),
    "levels.png": (488, 112),
    "difficulty.png": (84, 72),
    "title.png": (384, 68),
    "title_right.png": (408, 42),
}
LEGACY_BOX = (16, 17, 368, 369)
TAB_X = (44, 158, 273, 387)
DIGIT_X = (47, 162, 276, 391)
DIGIT_WIDTH = 27
DIGIT_HEIGHT = 50
TITLE_BOXES = (("title.png", (2, 3, 382, 31)),
               ("title.png", (2, 35, 382, 64)),
               ("title_right.png", (2, 5, 406, 35)))
# Conservative initial limits. Real-image calibration/independent evaluation
# may justify changes; they are recorded in every output for reproducibility.
TAB_MIN_BRIGHTNESS = .12
TAB_MIN_MARGIN = .07
DIGIT_BLANK_MAX = .05
DIGIT_MIN_INK = .008
DIGIT_MIN_PEAK = .20
DIGIT_MAX_MSE = .025
DIGIT_MIN_MARGIN = .01
RIGHT_MAX_MSE = .015  # Slot-name limit (unchanged).
RIGHT_LEVEL_MAX_MSE = .010
# Symmetric white-ink energy error: sum((a-b)^2) / sum(max(a,b)^2).
# Prevent dim/sparse missing glyphs from passing a whole-ROI MSE cap.
RIGHT_LEVEL_MAX_RELATIVE_MSE = .04
RIGHT_LEVEL_MIN_MEAN = .04
RIGHT_MIN_MARGIN = .006
RIGHT_MIN_PEAK = .20
RIGHT_MIN_CONTRAST = .20
RIGHT_LEVEL_BOX = (15, 6, 67, 49)
RIGHT_SLOT_BOX = (4, 50, 80, 64)
RIGHT_MIN_INK = .008
RIGHT_BLANK_MAX = .05
RIGHT_MAX_INK_FRACTION = .95
TITLE_MIN_PIXELS = 6
TITLE_MAX_FRACTION = .95
TITLE_MIN_PEAK = 10
MAX_CALIBRATION_BYTES = 32 * 1024 * 1024
MAX_TEMPLATE_BYTES = 16 * 1024 * 1024
MAX_REFERENCES = 1024


def settings():
    return {
        "legacy_box": list(LEGACY_BOX),
        "tab_boxes": [[x, 4, x + 62, 16] for x in TAB_X],
        "tab_min_brightness": TAB_MIN_BRIGHTNESS,
        "tab_min_margin": TAB_MIN_MARGIN,
        "digit_x": list(DIGIT_X), "digit_y": [20, 70],
        "digit_width": DIGIT_WIDTH, "digit_floor": 155, "digit_scale": 85,
        "digit_blank_max": DIGIT_BLANK_MAX, "digit_min_ink": DIGIT_MIN_INK,
        "digit_min_peak": DIGIT_MIN_PEAK, "digit_max_mse": DIGIT_MAX_MSE,
        "digit_min_margin": DIGIT_MIN_MARGIN, "digit_shift": [-1, 0, 1],
        "title_boxes": [[name, list(box)] for name, box in TITLE_BOXES],
        "title_floor": 90, "title_ceiling": 145,
        "title_min_pixels": TITLE_MIN_PIXELS, "title_max_fraction": TITLE_MAX_FRACTION,
        "title_min_peak": TITLE_MIN_PEAK,
        "right_level_box": list(RIGHT_LEVEL_BOX), "right_slot_box": list(RIGHT_SLOT_BOX),
        "right_floor": 155, "right_scale": 85,
        "right_min_ink": RIGHT_MIN_INK, "right_blank_max": RIGHT_BLANK_MAX,
        "right_max_ink_fraction": RIGHT_MAX_INK_FRACTION,
        "right_max_mse": RIGHT_MAX_MSE, "right_slot_max_mse": RIGHT_MAX_MSE,
        "right_level_max_mse": RIGHT_LEVEL_MAX_MSE,
        "right_level_max_relative_mse": RIGHT_LEVEL_MAX_RELATIVE_MSE,
        "right_level_min_mean": RIGHT_LEVEL_MIN_MEAN,
        "right_level_relative_mse": "sum_squared_error/sum_squared_pixelwise_max",
        "right_min_margin": RIGHT_MIN_MARGIN,
        "right_min_peak": RIGHT_MIN_PEAK, "right_min_contrast": RIGHT_MIN_CONTRAST,
        "max_references": MAX_REFERENCES,
    }


def legacy_hash(image):
    """Equivalent to imagehash.average_hash on the existing 352x352 ROI."""
    if image.size != DIMENSIONS["jacket.png"]:
        raise ValueError("bad jacket size")
    pixels = image.crop(LEGACY_BOX).convert("L").resize((8, 8), Image.Resampling.LANCZOS).tobytes()
    total = sum(pixels)
    value = 0
    for pixel in pixels:
        value = (value << 1) | (pixel * 64 > total)
    return f"{value:016x}"


def tab_measure(image):
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    sums = [int(rgb[4:16, x:x+62].sum(dtype=np.int64)) for x in TAB_X]
    order = sorted(range(4), key=lambda idx: (-sums[idx], idx))
    top, runner = (sums[idx] for idx in order[:2])
    divisor = 62 * 12 * 3 * 255
    brightness = top / divisor
    margin = (top - runner) / divisor
    slot = None
    if top == runner:
        status = "tie"
    elif brightness < TAB_MIN_BRIGHTNESS:
        status = "dark"
    elif margin < TAB_MIN_MARGIN:
        status = "ambiguous"
    else:
        status = "matched"
        slot = SLOTS[order[0]]
    return slot, {"status": status, "rgb_sums": sums, "margin": top-runner,
                  "normalized_margin": margin, "brightness": brightness}


def digit_crop(image, slot, position):
    if slot not in SLOTS or position not in ("tens", "ones"):
        raise ValueError("invalid digit reference slot/position")
    x = DIGIT_X[SLOTS.index(slot)] + (DIGIT_WIDTH if position == "ones" else 0)
    rgb = np.asarray(image.crop((x, 20, x+DIGIT_WIDTH, 70)).convert("RGB"), dtype=np.float32)
    return np.clip((rgb.min(axis=2) - np.float32(155)) / np.float32(85), 0, 1)


def _digit_ink(crop):
    return float(crop.mean()), float(crop.max())


def _valid_ink(crop):
    mean, peak = _digit_ink(crop)
    # Flat or near-empty bright fields cannot supply evidence of glyphs.
    return mean >= DIGIT_MIN_INK and peak >= DIGIT_MIN_PEAK and float(crop.min()) < peak


def _ordinary(path):
    path = Path(path).absolute()
    for component in reversed((path, *path.parents)):
        info = component.lstat()
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("linked calibration/template path forbidden")
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("calibration/template must be a regular file")
    return path


def _bounded_bytes(path, limit):
    path = _ordinary(path)
    if path.stat().st_size > limit:
        raise ValueError("calibration/template input too large")
    with path.open("rb") as stream:
        payload = stream.read(limit+1)
    if len(payload) > limit:
        raise ValueError("calibration/template input too large")
    return payload


def _check_reference(root, name):
    if not isinstance(name, str) or not name:
        raise ValueError("template image path required")
    path = Path(name)
    windows_path = PureWindowsPath(name)
    if (path.is_absolute() or windows_path.is_absolute() or windows_path.drive
            or ".." in path.parts or ".." in windows_path.parts):
        raise ValueError("template must be within calibration directory")
    resolved = _ordinary(root / path)
    if not resolved.resolve().is_relative_to(root):
        raise ValueError("template outside calibration directory")
    return resolved


def _right_feature(image):
    # Suppress colored backgrounds using the same white-ink transform as
    # the left-side digits; do not compare whole-badge RGB.
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    return np.clip((rgb.min(axis=2) - np.float32(155)) / np.float32(85), 0, 1)


def _right_region(feature, box):
    x0, y0, x1, y1 = box
    return feature[y0:y1, x0:x1]


def _right_region_valid(region, *, min_mean=RIGHT_MIN_INK):
    return (float(region.max()) >= RIGHT_MIN_PEAK
            and float(np.ptp(region)) >= RIGHT_MIN_CONTRAST
            and float(region.mean()) >= min_mean
            and int(np.count_nonzero(region > RIGHT_BLANK_MAX))
            < RIGHT_MAX_INK_FRACTION * int(region.size))


def _right_valid(feature):
    return (_right_region_valid(_right_region(feature, RIGHT_LEVEL_BOX),
                                min_mean=RIGHT_LEVEL_MIN_MEAN)
            or _right_region_valid(_right_region(feature, RIGHT_SLOT_BOX)))


def load_calibration(path, read_png, *, read_bytes=None, decode_png=None):
    """Read explicit local reference images only. Never write them.

    Missing digits leave nonblank cells unverified, instead of treating an
    incomplete template family as proof that a displayed digit matches.
    Duplicate JSON keys and malformed labels are rejected. The optional right
    badge examples are independent labels, not derived from the master.
    """
    path = _ordinary(path)
    consume = read_bytes if read_bytes is not None else _bounded_bytes
    raw = consume(path, MAX_CALIBRATION_BYTES)
    data = parse(raw)
    if not isinstance(data, dict) or set(data) - {"digits", "right"} or "digits" not in data:
        raise ValueError("invalid calibration fields")
    if not isinstance(data["digits"], dict) or not set(data["digits"]) <= set("0123456789"):
        raise ValueError("invalid calibration digit keys")
    if not isinstance(data.get("right", []), list):
        raise ValueError("invalid right template list")
    if any(not isinstance(refs, list) or not refs for refs in data["digits"].values()):
        raise ValueError("digit template list required")
    if sum(map(len, data["digits"].values())) + len(data.get("right", [])) > MAX_REFERENCES:
        raise ValueError("too many calibration references")
    root = path.resolve().parent
    identity = {"json_sha256": sha256(raw).hexdigest(), "templates": [], "settings": settings()}
    cache = {}

    def reference(name, size):
        ref = _check_reference(root, name)
        key = (ref, size)
        if key not in cache:
            payload = consume(ref, MAX_TEMPLATE_BYTES)
            before = sha256(payload).hexdigest()
            # The CLI passes its strict decoder, so hashing and decoding use
            # precisely the same payload. Keep a checked path-reader fallback
            # for callers/tests using the original two-argument interface.
            if decode_png is not None:
                image = decode_png(payload, size).convert("RGB")
            else:
                image = read_png(ref, size).convert("RGB")
                if sha256(consume(ref, MAX_TEMPLATE_BYTES)).hexdigest() != before:
                    raise ValueError("template modified during calibration load")
            if image.size != size:
                raise ValueError("invalid template dimensions")
            cache[key] = (image, before, sha256(image.tobytes()).hexdigest())
        return cache[key]

    digits = {}
    for key, refs in sorted(data["digits"].items()):
        if not isinstance(refs, list) or not refs:
            raise ValueError("digit template list required")
        samples = []
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) != {"image", "slot", "position"}:
                raise ValueError("invalid digit reference")
            image, raw_hash, pixels_hash = reference(ref["image"], DIMENSIONS["levels.png"])
            crop = digit_crop(image, ref["slot"], ref["position"])
            if not _valid_ink(crop):
                raise ValueError("digit template lacks visible glyph")
            samples.append(crop)
            identity["templates"].append({"digit": int(key), **ref,
                                          "sha256": raw_hash, "pixels_sha256": pixels_hash})
        digits[int(key)] = samples
    right = {}
    for ref in data.get("right", []):
        if not isinstance(ref, dict) or set(ref) != {"image", "slot", "level"}:
            raise ValueError("invalid right reference")
        if ref["slot"] not in SLOTS or type(ref["level"]) is not int or not 1 <= ref["level"] <= 99:
            raise ValueError("invalid right label")
        image, raw_hash, pixels_hash = reference(ref["image"], DIMENSIONS["difficulty.png"])
        feature = _right_feature(image)
        # A legacy JSON may contain colored badges without usable white ink
        # in either new region. Preserve the input and record which parts
        # can actually serve as evidence; never use low-signal templates.
        right.setdefault((ref["slot"], ref["level"]), []).append(feature)
        identity["templates"].append({
            "right": True, **ref, "sha256": raw_hash, "pixels_sha256": pixels_hash,
            "valid_slot": _right_region_valid(_right_region(feature, RIGHT_SLOT_BOX)),
            "valid_level": _right_region_valid(_right_region(feature, RIGHT_LEVEL_BOX),
                                               min_mean=RIGHT_LEVEL_MIN_MEAN),
        })
    identity["complete_digits"] = set(digits) == set(range(10))
    identity["right_labels"] = len(right)
    return {"identity": identity, "digits": digits, "right": right}


def empty_calibration():
    return {"identity": {"json_sha256": None, "templates": [], "settings": settings(),
                         "complete_digits": False, "right_labels": 0}, "digits": {}, "right": {}}


def _shifted(crop):
    """Horizontal shifts, zero padding; no wraparound or silent resize."""
    left, right = np.zeros_like(crop), np.zeros_like(crop)
    left[:, :-1] = crop[:, 1:]
    right[:, 1:] = crop[:, :-1]
    return (left, crop, right)


def recognize_digit(crop, digits):
    mean, peak = _digit_ink(crop)
    details = {"status": "blank", "value": None, "mean": mean, "peak": peak,
               "best_digit": None, "mse": None, "margin": None}
    if peak <= DIGIT_BLANK_MAX:
        return details
    if not _valid_ink(crop):
        details["status"] = "low_signal"
        return details
    if set(digits) != set(range(10)):
        details["status"] = "uncalibrated"
        return details
    variants = _shifted(crop)
    ranked = sorted((min(float(np.mean((candidate - template)**2, dtype=np.float64))
                        for candidate in variants for template in templates), digit)
                    for digit, templates in digits.items())
    best, digit = ranked[0]
    gap = ranked[1][0] - best
    details.update(best_digit=digit, mse=best, margin=gap)
    if best <= DIGIT_MAX_MSE and gap >= DIGIT_MIN_MARGIN:
        details.update(status="recognized", value=digit)
    else:
        details["status"] = "uncertain"
    return details


def levels_measure(image, digits):
    values, details = [], []
    reasons = []
    for slot in SLOTS:
        parts = [recognize_digit(digit_crop(image, slot, position), digits)
                 for position in ("tens", "ones")]
        statuses = [part["status"] for part in parts]
        value = None
        if statuses == ["blank", "blank"]:
            status = "blank"
        elif "uncalibrated" in statuses:
            status = "uncalibrated"
            reasons.append("digit_calibration_incomplete")
        elif "blank" in statuses:
            status = "partial"
            reasons.append("level_partial")
        elif statuses == ["recognized", "recognized"]:
            value = 10 * parts[0]["value"] + parts[1]["value"]
            if value == 0:
                value = None
                status = "zero_level"
                reasons.append("level_zero")
            else:
                status = "recognized"
        else:
            status = "uncertain"
            reasons.append("level_uncertain")
        values.append(value)
        details.append({"slot": slot, "level": value, "status": status,
                        "leading_zero": parts[0]["value"] == 0, "digits": parts})
    return values, details, reasons


def _right_reference_groups(references, box, label_index):
    """Use only the same component-wise valid reference ink as recognition."""
    min_mean = RIGHT_LEVEL_MIN_MEAN if label_index == 1 else RIGHT_MIN_INK
    groups = {}
    for label, samples in references.items():
        for sample in samples:
            template = _right_region(sample, box)
            if _right_region_valid(template, min_mean=min_mean):
                groups.setdefault(label[label_index], []).append(template)
    return groups


def right_reference_coverage(references, slot, level):
    """Report expected-label coverage independently of the current pixels.

    The slot label and the whole two-digit level label are independent.  A
    keyed sample without valid ink in that component does not cover it.  Even
    a covered label needs another valid label for the margin test.  This is
    diagnostic metadata only, not a substitute for ``right_measure``.
    """
    result = {}
    for name, expected, box, index in (("slot", slot, RIGHT_SLOT_BOX, 0),
                                       ("level", level, RIGHT_LEVEL_BOX, 1)):
        groups = _right_reference_groups(references, box, index)
        count = len(groups.get(expected, ())) if expected is not None else None
        if expected is None:
            status, reason = "unavailable", "expected_value_unavailable"
        elif not count:
            status, reason = "outside_calibration", "expected_reference_unavailable"
        elif len(groups) < 2:
            status, reason = "calibration_incomplete", "right_calibration_incomplete"
        else:
            status, reason = "covered", None
        result[name] = {"expected": expected,
                        "reference_available": bool(count) if count is not None else None,
                        "valid_reference_count": count, "valid_label_count": len(groups),
                        "coverage_status": status, "coverage_reason": reason}
    return result


def _right_component(feature, references, box, label_index):
    """Rank independent labels, not individual samples or slot/level pairs."""
    region = _right_region(feature, box)
    is_level = label_index == 1
    mse_limit = RIGHT_LEVEL_MAX_MSE if is_level else RIGHT_MAX_MSE
    relative_limit = RIGHT_LEVEL_MAX_RELATIVE_MSE if is_level else None
    min_mean = RIGHT_LEVEL_MIN_MEAN if is_level else RIGHT_MIN_INK
    groups = _right_reference_groups(references, box, label_index)
    details = {"status": "unverified", "reason": None, "value": None,
               "best_label": None, "mse": None, "margin": None,
               "mse_limit": mse_limit, "relative_mse": None,
               "relative_mse_limit": relative_limit, "min_mean": min_mean,
               "runner_up_label": None, "runner_up_mse": None,
               "label_count": len(groups), "best_reference_count": 0,
               "mean": float(region.mean()), "peak": float(region.max())}
    if not _right_region_valid(region, min_mean=min_mean):
        details["reason"] = "right_low_signal"
        return details
    if len(groups) < 2:
        details["reason"] = ("right_calibration_incomplete" if references
                             else "right_calibration_missing")
        return details
    def distance(template):
        mse = float(np.mean((region - template)**2, dtype=np.float64))
        if not is_level:
            return mse, 0.0
        # Both regions passed the ink check. Normalizing by their union
        # energy catches small/dim glyph differences that are diluted over
        # the ROI. Use the *same* template for absolute and relative error.
        energy = float(np.mean(np.maximum(region, template)**2, dtype=np.float64))
        return mse, mse / energy

    ranked = sorted((min(distance(template) for template in templates), label)
                    for label, templates in groups.items())
    (best, relative), label = ranked[0]
    runner_mse = ranked[1][0][0]
    gap = runner_mse - best
    details.update(best_label=label, mse=best, margin=gap,
                   relative_mse=relative if is_level else None,
                   runner_up_label=ranked[1][1], runner_up_mse=runner_mse,
                   best_reference_count=len(groups[label]))
    if (best <= mse_limit and gap >= RIGHT_MIN_MARGIN
            and (relative_limit is None or relative <= relative_limit)):
        details.update(status="recognized", value=label)
    else:
        details["reason"] = "right_uncertain"
    return details


def right_measure(image, references, slot, level):
    feature = _right_feature(image)
    slot_detail = _right_component(feature, references, RIGHT_SLOT_BOX, 0)
    level_detail = _right_component(feature, references, RIGHT_LEVEL_BOX, 1)
    measured_slot, measured_level = slot_detail["value"], level_detail["value"]
    # A trusted mismatch on either dimension is enough to disqualify an
    # anchor; one correct dimension cannot compensate for a missing other.
    details = {"status": "unverified", "reason": "right_unverified",
               "matched_slot": measured_slot, "matched_level": measured_level,
               "slot_details": slot_detail, "level_details": level_detail}
    if ((slot is not None and measured_slot is not None and measured_slot != slot)
            or (level is not None and measured_level is not None and measured_level != level)):
        details.update(status="conflict", reason="right_conflict")
    elif slot is not None and level is not None and (measured_slot, measured_level) == (slot, level):
        details.update(status="match", reason=None)
    elif not references:
        details["reason"] = "right_calibration_missing"
    elif slot is None or level is None:
        details["reason"] = "left_unverified"
    details["visual_review_required"] = details["status"] != "match"
    return details


def title_features(images):
    features = []
    for name, box in TITLE_BOXES:
        gray = np.asarray(images[name].crop(box).convert("L"), dtype=np.int16)
        clipped = np.clip(gray-90, 0, 145).astype(np.uint8)
        count = int(np.count_nonzero(clipped))
        # No positive cosine evidence for blank or flat/fully bright fields.
        if (count < TITLE_MIN_PIXELS or count >= TITLE_MAX_FRACTION * clipped.size
                or clipped.max() < TITLE_MIN_PEAK):
            return None
        features.append(clipped.ravel())
    return tuple(features)


def analyze_images(images, calibration):
    """Compute a complete JSON-safe row plus private title vectors.

    ``levels`` None alone means either blank or unknown; ``level_details``
    separates these cases and ``reasons`` blocks all unknowns. Optional right
    calibration can detect a clear conflict; unverified is never a match.
    """
    calibration = calibration if calibration is not None else empty_calibration()
    result = {"slot": None, "levels": [None] * 4, "slot_details": {},
              "level_details": [], "right_check": {"status": "unverified", "reason": "images_unverified",
                                                       "visual_review_required": True},
              "hash8": None, "hash16": None, "features": None, "reasons": []}
    bad = [name for name, size in DIMENSIONS.items() if name not in images or images[name].size != size]
    if bad:
        result["reasons"] = [f"invalid_image:{name}" for name in bad]
        return result
    result["hash8"] = legacy_hash(images["jacket.png"])
    try:
        result["hash16"] = registration_hash(images["jacket.png"])
    except ValueError:
        result["reasons"].append("flat_jacket")
    result["slot"], result["slot_details"] = tab_measure(images["levels.png"])
    if result["slot"] is None:
        result["reasons"].append("slot_" + result["slot_details"]["status"])
    result["levels"], result["level_details"], reasons = levels_measure(images["levels.png"], calibration["digits"])
    result["reasons"].extend(reasons)
    selected_level = result["levels"][SLOTS.index(result["slot"])] if result["slot"] else None
    if result["slot"] is not None and selected_level is None:
        result["reasons"].append("selected_level_unverified")
    result["right_check"] = right_measure(images["difficulty.png"], calibration["right"], result["slot"], selected_level)
    if result["right_check"]["status"] == "conflict":
        result["reasons"].append("right_conflict")
    result["features"] = title_features(images)
    if result["features"] is None:
        result["reasons"].append("title_unverified")
    result["reasons"] = sorted(set(result["reasons"]))
    return result
