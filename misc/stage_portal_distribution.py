"""Add the distributable client resource to a fresh trusted package stage."""
import os
from pathlib import Path

from src.portal_distribution import CLIENT_FILE, encode_client, read_client


def stage(app: Path) -> None:
    stage_value(app, os.environ.get("SDVX_PORTAL_DISTRIBUTABLE_VALUE", ""))


def stage_value(app: Path, value: str) -> None:
    if app.name != "sdvx_helper" or not (app / "sdvx_helper.exe").is_file():
        raise ValueError("No frozen application")
    blob = encode_client(value)
    with (app / CLIENT_FILE).open("xb") as target:
        target.write(blob)
    if read_client(app) != value:
        raise ValueError("Portal resource verification failed")


if __name__ == "__main__":
    try:
        stage(Path(os.environ["RUNNER_TEMP"]) / "regular-package" / "sdvx_helper")
    except (KeyError, ValueError, OSError):
        raise SystemExit("Portal staging failed. Check the distributable value and fresh build directory.") from None
