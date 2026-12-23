"""Inspect and optionally smoke-start the normal, non-validation Windows ZIP."""
import argparse
from hashlib import sha256, file_digest
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import struct
import subprocess
import tempfile
import time
from zipfile import ZipFile

from src.play_calibration_resource import BUNDLED_PROFILE_NAME, BUNDLED_PROFILE_SHA256

DENIED = re.compile(r"^\.env($|\.)|^(?:portal_secret|params_secret|credentials|credentials_encrypted|jacket_webhooks)\.|^config\.json$|\.(?:db|sqlite|sqlite3)(?:-(?:wal|shm|journal))?$|\.(?:log|jsonl)$", re.I)


def inspect_members(z, depth=0):
    members = []
    for entry in z.infolist():
        name = PurePosixPath(entry.filename.replace("\\", "/"))
        assert not name.is_absolute() and ".." not in name.parts and not any(":" in p for p in name.parts)
        if entry.is_dir():
            continue
        assert not DENIED.search(name.name), "unexpected private file name"
        assert not any(p.casefold() in {"log", "logs", "sdvx-captures"} for p in name.parts[:-1])
        assert name.name.casefold() not in {"s2b-r9.json", "s2b-r26.json", "validation-profile.json", "validation-revision.txt"}
        members.append(str(name))
        if depth < 2 and name.suffix.casefold() == ".zip":
            assert entry.file_size <= 512 * 2**20
            with ZipFile(io.BytesIO(z.read(entry))) as nested:
                inspect_members(nested, depth + 1)
    assert len(members) == len(set(n.casefold() for n in members))
    assert z.testzip() is None
    return members


def inspect(path):
    with ZipFile(path) as z:
        members = inspect_members(z)
        standard = f"sdvx_helper/{BUNDLED_PROFILE_NAME}"
        assert [m for m in members if m.endswith("/" + BUNDLED_PROFILE_NAME)] == [standard]
        assert sha256(z.read(standard)).hexdigest() == BUNDLED_PROFILE_SHA256
        with z.open("sdvx_helper/sdvx_helper.exe") as exe:
            header = exe.read(64)
            assert header[:2] == b"MZ"
            exe.seek(struct.unpack_from("<I", header, 60)[0])
            assert exe.read(6) == b"PE\0\0\x64\x86"
    with path.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
    print(f"Normal ZIP: {len(members)} files, x64 PE, {standard} SHA-256={BUNDLED_PROFILE_SHA256}; "
          f"CRC and private-path checks passed (including nested ZIPs). ZIP SHA-256={digest}")


def smoke(zip_path, unrelated=False):
    from websockets.sync.client import connect

    with tempfile.TemporaryDirectory(prefix="sdvx-standard-") as tmp:
        root = Path(tmp)
        install = root / "配布 版"
        install.mkdir()
        with ZipFile(zip_path) as z:
            z.extractall(install)
        app = install / "sdvx_helper"
        work = root / "別 作業" if unrelated else app
        work.mkdir(exist_ok=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        # Only the disposable copy has this configuration; never modify the ZIP.
        (work / "config.json").write_text(json.dumps({
            "developer_api_enabled": True, "developer_api_port": port,
            "capture_method": "direct_window", "obs_control_enabled": False,
            "game_overlay_enabled": False, "autosave_image": False,
            "portal_token": "", "rivals": [],
        }), encoding="utf-8")
        env = os.environ.copy()
        for key in ("SDVX_PLAY_SCORE_CALIBRATION", "SDVX_PLAY_SCORE_DIAGNOSTICS", "SDVX_CAPTURE_DIAGNOSTICS", "SDVXH_SELECT_MODE"):
            env.pop(key, None)
        # No real update/download or Portal connection during this synthetic smoke.
        env.update(QT_QPA_PLATFORM="offscreen", HTTPS_PROXY="http://127.0.0.1:1",
                   HTTP_PROXY="http://127.0.0.1:1", ALL_PROXY="http://127.0.0.1:1",
                   NO_PROXY="localhost,127.0.0.1")
        proc = subprocess.Popen([str(app / "sdvx_helper.exe")], cwd=work, env=env)
        try:
            deadline = time.monotonic() + 35
            connected = False
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    with connect(f"ws://127.0.0.1:{port}/api/v1?topics=play", open_timeout=1, proxy=None) as peer:
                        event = json.loads(peer.recv(timeout=2))
                        assert event["type"] == "play" and event["data"]["score"] is None
                        connected = True
                    break
                except (OSError, TimeoutError):
                    time.sleep(.25)
            log = work / "log/sdvx_helper.log"
            text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
            assert connected, f"normal executable did not expose play endpoint (unrelated_cwd={unrelated}, exit={proc.poll()})"
            assert f"[bundled] loaded SHA-256={BUNDLED_PROFILE_SHA256}" in text
            print(f"Normal exe started; play subscribed; [bundled] hash matched; unrelated_cwd={unrelated}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=15)


def main():
    assert __debug__
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    inspect(args.archive)
    if args.smoke:
        smoke(args.archive)
        smoke(args.archive, unrelated=True)


if __name__ == "__main__":
    main()
