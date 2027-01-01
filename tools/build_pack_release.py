"""Offline base verification and local owner-only calibration packaging."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from tools.pack_input import NAME, TEMPLATE, Settings, load
from tools.build_pack_calibration import load_bundle, stage_profile
from tools.select_propose import require, safe_path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_base(app):
    require((app / NAME).is_file() and (app / NAME).read_bytes() == TEMPLATE, "nonstandard INI")
    spout = app / "lib/SpoutGL"
    for name in ("PackCollector.exe", "pack_guide.txt", "commit.txt", "lib/SpoutGL/Spout.dll",
                 "lib/PySide6/plugins/platforms/qwindows.dll"):
        require((app / name).is_file(), "missing runtime: " + name)
    require(any(spout.glob("_spoutgl*.pyd")), "missing SpoutGL extension")
    require(re.fullmatch(rb"[0-9a-f]{40}\n", (app / "commit.txt").read_bytes()), "invalid commit")
    for member in app.rglob("*"):
        name = member.name.casefold()
        require(not member.is_symlink() and not member.is_junction()
                and name not in {"calibration", "config.json", "accounts.json", "accounts",
                                 "log", "logs", "captures", "right.json", "portal-client.dat"}
                and not name.startswith((".env", "portal_secret", "credentials_encrypted"))
                and not name.endswith((".log", ".db", ".sqlite", ".sqlite3", ".jsonl")),
                "unexpected private or linked file")


def check_exe(app, arg, *, missing=False):
    result = subprocess.run([str(app / "PackCollector.exe"), arg], cwd=app.parent, timeout=180)
    if missing:
        require(result.returncode != 0, "missing calibration accepted")
    else:
        result.check_returncode()


def emit(app, output, *, calibrated):
    require(output.suffix.lower() == ".zip", "zip required")
    sidecar = output.with_suffix(".zip.sha256")
    require(not output.exists() and not sidecar.exists(), "output already exists")
    require(not output.resolve().is_relative_to(app.resolve()), "output inside distribution")
    with TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        archive = work / "pack.zip"
        with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
            for member in sorted(app.rglob("*")):
                if member.is_file():
                    bundle.write(member, Path("PackCollector") / member.relative_to(app))
        # Test only a disposable extraction, never archive runtime output.
        unpacked = work / "日本語 動作確認"
        with ZipFile(archive) as bundle:
            bundle.extractall(unpacked)
        test = unpacked / "PackCollector"
        require((test / NAME).read_bytes() == TEMPLATE, "incorrect distribution settings")
        require(load(test) == Settings(config_source="ini"), "incorrect collector defaults")
        if calibrated:
            load_bundle(test / "calibration/right.json")
            check_exe(test, "--check-calibration")
        else:
            validate_base(test)
            check_exe(test, "--self-test")
            check_exe(test, "--check-calibration", missing=True)
            from tools.demo_select_propose import calibration
            calibration(work)
            stage_profile(work / "calibration.json", test / "calibration")
            check_exe(test, "--check-calibration")
        checksum = digest(archive)
        with archive.open("rb") as src, output.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        with sidecar.open("x", encoding="utf-8") as stream:
            stream.write(f"{checksum}  {output.name}\n")
        print("SHA-256:", checksum)


def prepare(base, expected, profile, output):
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        # Validate the exact archive to be executed against a separately checked build log.
        with safe_path(base).open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == expected,
                    "base SHA-256 mismatch")
            stream.seek(0)
            with ZipFile(stream) as bundle:
                for name in bundle.namelist():
                    require(name.startswith("PackCollector/") and "\\" not in name
                            and ":" not in name and ".." not in name.split("/"), "bad path")
                bundle.extractall(work)
        app = work / "PackCollector"
        validate_base(app)
        print("Profile ID:", stage_profile(profile, app / "calibration"))
        emit(app, output, calibrated=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("profile", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--allow-redistribution", action="store_true", required=True)
    args = parser.parse_args()
    require(sys.platform == "win32", "use Windows")
    prepare(args.base, args.sha256, args.profile, args.output)


if __name__ == "__main__":
    main()
