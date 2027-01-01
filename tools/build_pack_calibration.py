"""Private owner staging and collector checks. Never copy a directory of originals."""
import hashlib
import io
import json
from pathlib import Path

from PIL import Image

from tools.select_collection_capture import load_calibration
from tools.select_propose import decode_png, read_bytes, require, safe_path
from tools.select_propose_image import DIMENSIONS, MAX_TEMPLATE_BYTES, SLOTS


def load_bundle(path: Path):
    """Verify the fixed, content-addressed layout before opening an input session."""
    path = safe_path(path)
    require(path.name == "right.json", "unexpected profile")
    refs = safe_path(path.parent / "refs")
    require(set(path.parent.iterdir()) == {path, refs}, "unexpected calibration files")
    data = load_calibration(path)
    identity = data["identity"]
    rows = identity["templates"]
    require(identity["complete_digits"], "missing digits")
    for key in ("valid_slot", "valid_level"):
        require({r["slot"] for r in rows if r.get(key)} == set(SLOTS), "missing right references")
    require(all(r["image"] == f"refs/{r['sha256']}.png" for r in rows), "invalid reference")
    require(set(refs.iterdir()) == {path.parent / r["image"] for r in rows}, "unexpected refs")
    return data


def stage_profile(source: Path, destination: Path):
    """Rebuild from validated labels and RGB pixels, excluding paths and metadata."""
    source = safe_path(source)
    identity = load_calibration(source)["identity"]
    destination.mkdir()
    (destination / "refs").mkdir()
    profile = {"digits": {}, "right": []}
    for row in identity["templates"]:
        payload = read_bytes(source.parent / row["image"], MAX_TEMPLATE_BYTES)
        require(hashlib.sha256(payload).hexdigest() == row["sha256"], "reference changed")
        size = DIMENSIONS["difficulty.png" if row.get("right") else "levels.png"]
        pixels = decode_png(payload, size).tobytes()
        buffer = io.BytesIO()
        Image.frombytes("RGB", size, pixels).save(buffer, format="PNG")
        raw = buffer.getvalue()
        name = f"refs/{hashlib.sha256(raw).hexdigest()}.png"
        (destination / name).write_bytes(raw)
        ref = {"image": name, "slot": row["slot"]}
        if row.get("right"):
            profile["right"].append(dict(ref, level=row["level"]))
        else:
            entries = profile["digits"].setdefault(str(row["digit"]), [])
            entries.append(dict(ref, position=row["position"]))
    target = destination / "right.json"
    target.write_text(json.dumps(profile, sort_keys=True) + "\n", encoding="ascii", newline="\n")
    cleaned = load_bundle(target)["identity"]
    require([r["pixels_sha256"] for r in identity["templates"]] ==
            [r["pixels_sha256"] for r in cleaned["templates"]], "pixel mismatch")
    return cleaned["json_sha256"]
