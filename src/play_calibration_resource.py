"""The single shipped play-score profile and its reserved distribution path."""
from hashlib import sha256
from pathlib import Path
import sys

BUNDLED_PROFILE_NAME = "play-score-calibration.json"
BUNDLED_PROFILE_SHA256 = "9936ec5f19980678a23a88e955e67536316a9f53080b6c992faf60e0116b2eb0"
SOURCE_PROFILE_PATH = Path(__file__).resolve().parents[1] / "misc/calibration/s2b-r26.json"


def bundled_profile_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / BUNDLED_PROFILE_NAME
    return SOURCE_PROFILE_PATH


def verify_bundled_profile(path: Path) -> None:
    """Fail packaging if the exact evaluated bytes are missing or changed."""
    with path.open("rb") as source:
        data = source.read(64 * 1024 + 1)
    if sha256(data).hexdigest() != BUNDLED_PROFILE_SHA256:
        raise ValueError("bundled play-score calibration SHA-256 mismatch")
