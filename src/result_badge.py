"""Result badge text only: nine native RGB crops, top-to-bottom in BADGES order."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

from src.classes import difficulty

BADGES = ("NOV", "ADV", "EXH", "MXM", "INF", "GRV", "HVN", "VVD", "XCD")
SLOTS = (difficulty.novice, difficulty.advanced, difficulty.exhaust) + (difficulty.maximum,) * 6
SIZE = 62 * 21 * 3
DIGEST = "df39bb0a680f20e38d0cc3f925a9a019a6acc857c0ea9df86bbadf6af8addfc0"


def read_templates(path):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Invalid result badge references")
    templates = np.frombuffer(raw, dtype=np.uint8).reshape(len(BADGES), SIZE).astype(np.int16)
    templates.flags.writeable = False
    return templates


@lru_cache(maxsize=1)
def templates():
    root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    try:
        return read_templates(root / "resources/result_badges.rgb")
    except (OSError, ValueError):
        return None


def identify(crop):
    refs = templates()
    if refs is None or crop.size != (62, 21):
        return None
    rgb = crop if crop.mode == "RGB" else crop.convert("RGB")
    pixels = np.asarray(rgb, dtype=np.int16).reshape(SIZE)
    totals = np.abs(refs - pixels).sum(axis=1, dtype=np.int32)
    nearest = int(totals.argmin())
    # Compare the exact numerator; 3906 channels per template.
    return SLOTS[nearest] if totals[nearest] <= 12 * SIZE else None
