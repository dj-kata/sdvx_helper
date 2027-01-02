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

from src.portal_distribution import CLIENT_FILE, MAX_SIZE, decode_client, encode_client
from src.play_calibration_resource import BUNDLED_PROFILE_NAME, BUNDLED_PROFILE_SHA256

DENIED = re.compile(r"^\.env($|\.)|^(?:portal_secret|params_secret|credentials|credentials_encrypted|jacket_webhooks)\.|^(?:config|accounts)\.json$|^accounts$|\.(?:db|sqlite|sqlite3)(?:-(?:wal|shm|journal))?$|\.(?:log|jsonl)$", re.I)


def portal_patterns(z, required):
    member = f"sdvx_helper/{CLIENT_FILE}"
    copies = [entry for entry in z.infolist() if entry.filename == member]
    if not copies and required is False:
        return ()
    if required is False or len(copies) != 1 or copies[0].file_size > MAX_SIZE:
        raise ValueError("Unexpected or missing Portal resource")
    value = decode_client(z.read(copies[0]))
    return tuple(value.encode(fmt) for fmt in ("utf-8", "utf-16-le", "utf-16-be"))


def reject_plaintext(z, entry, patterns):
    # A match may straddle a read boundary. Do not print offending strings/paths.
    overlap = max(map(len, patterns)) - 1
    tail = b""
    with z.open(entry) as stream:
        while chunk := stream.read(1024 * 1024):
            data = tail + chunk
            if any(pattern in data for pattern in patterns):
                raise ValueError("Plaintext Portal value in distribution")
            tail = data[-overlap:] if overlap else b""


def inspect_members(z, depth=0, patterns=()):
    members = []
    if any(pattern in z.comment for pattern in patterns):
        raise ValueError("Plaintext Portal value in ZIP comment")
    for entry in z.infolist():
        name = PurePosixPath(entry.filename.replace("\\", "/"))
        assert not name.is_absolute() and ".." not in name.parts and not any(":" in p for p in name.parts)
        if name.name.casefold() == CLIENT_FILE.casefold():
            if depth or entry.filename != f"sdvx_helper/{CLIENT_FILE}":
                raise ValueError("Unexpected Portal resource path")
        if any(pattern in entry.filename.encode() or pattern in entry.comment or pattern in entry.extra
               for pattern in patterns):
            raise ValueError("Plaintext Portal value in ZIP metadata")
        if entry.is_dir():
            continue
        assert not DENIED.search(name.name), "unexpected private file name"
        assert not any(p.casefold() in {"log", "logs", "sdvx-captures", "accounts"} for p in name.parts[:-1])
        assert name.name.casefold() not in {"s2b-r9.json", "s2b-r26.json", "validation-profile.json", "validation-revision.txt"}
        assert not (depth and name.name.casefold() == BUNDLED_PROFILE_NAME.casefold()), "nested calibration copy"
        members.append(str(name))
        if patterns:
            reject_plaintext(z, entry, patterns)
        if name.suffix.casefold() == ".zip":
            assert depth < 2, "unexpected ZIP nesting depth"
            assert entry.file_size <= 512 * 2**20
            with ZipFile(io.BytesIO(z.read(entry))) as nested:
                inspect_members(nested, depth + 1, patterns)
    assert len(members) == len(set(n.casefold() for n in members))
    assert z.testzip() is None
    return members


MASTER_MEMBER = "sdvx_helper/resources/musiclistv4.sdvxh"


def verify_music_master(z):
    # Never let a new install replace the compatibility file used by old clients.
    from src.musiclist_v4 import bounded, verify
    names = [Path(n.replace(chr(92), "/")).name.casefold() for n in z.namelist()]
    if {"musiclistv2.sdvxh", "musiclistv3.sdvxh"}.intersection(names):
        raise ValueError("Legacy master in new ZIP")
    expected = Path(__file__).resolve().parents[1] / "resources/musiclistv4.sdvxh"
    data = bounded(expected)
    if (names.count("musiclistv4.sdvxh") != 1 or MASTER_MEMBER not in z.namelist()
            or z.getinfo(MASTER_MEMBER).file_size != len(data) or z.read(MASTER_MEMBER) != data):
        raise ValueError("Missing or stale music master")
    verify(data)


def inspect(path, *, portal_required=False):
    with ZipFile(path) as z:
        members = inspect_members(z, patterns=portal_patterns(z, portal_required))
        verify_music_master(z)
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


def create_account_smoke_fixture(work):
    """Synthetic SQLite stores, never a user's data or a package input."""
    from src.accounts import Accounts
    from src.classes import clear_lamp, detect_mode, difficulty
    from src.database_sqlite import SQLiteDatabase

    accounts = Accounts(work / "accounts.json")
    fixture = accounts.add("Synthetic account B")
    accounts.select(fixture.id)
    accounts.save()
    default_path = accounts.paths("default").score_db
    active_path = accounts.paths().score_db
    active_path.parent.mkdir(parents=True)
    for path, title, score in (
        (default_path, "synthetic default only", 7100000),
        (active_path, "synthetic active only", 9200000),
    ):
        db = SQLiteDatabase(str(path))
        try:
            db.insert_personal_result({
                "title": title, "difficulty": difficulty.exhaust.value,
                "lamp": clear_lamp.clear.value, "score": score,
                "exscore": 100, "level": 17, "timestamp": int(time.time()),
                "detect_mode": detect_mode.result.value,
            })
            db.commit()
        finally:
            db.close()
    return default_path, active_path


def check_account_overlay(port):
    """Read the public overlay WS from the actual disposable executable."""
    from websockets.sync.client import connect

    deadline = time.monotonic() + 12
    with connect(f"ws://127.0.0.1:{port}", open_timeout=2, proxy=None) as peer:
        while time.monotonic() < deadline:
            event = json.loads(peer.recv(timeout=max(.1, deadline - time.monotonic())))
            if event.get("type") != "today_results":
                continue
            items = event["data"]["items"]
            if not items:
                # An explicit empty snapshot can precede the first real one.
                continue
            assert [(item["title"], item["score"]) for item in items] == [
                ("synthetic active only", 9200000)
            ], "Account overlay published the wrong score store"
            return
    raise AssertionError("Account overlay did not publish active score history")


def smoke(zip_path, unrelated=False, cleanup_case=None):
    from websockets.sync.client import connect

    account_fixture = unrelated and cleanup_case is None
    with tempfile.TemporaryDirectory(prefix="sdvx-standard-") as tmp:
        root = Path(tmp)
        install = root / "配布 版"
        install.mkdir()
        with ZipFile(zip_path) as z:
            z.extractall(install)
        app = install / "sdvx_helper"
        # Synthetic cases only on a verification archive with no resource.
        # Never materialize a real bundled value as a plaintext legacy file.
        client = app / CLIENT_FILE
        if cleanup_case is not None and client.exists():
            raise ValueError("Cleanup fixtures require a verify-only package")
        if cleanup_case is None and not client.exists():
            cleanup_case = "matching" if unrelated else "absent"
        work = root / "別 作業" if unrelated else app
        work.mkdir(exist_ok=True)
        legacy = app / "portal_secret.txt"
        expected_legacy = None
        expected_resource = None
        if cleanup_case is not None:
            fixture = "smoke-test-only-portal-value"
            old = fixture.encode() + b"\r\n"
            if cleanup_case in ("matching", "different"):
                expected_resource = encode_client(fixture)
                if cleanup_case == "different":
                    old = b"other-synthetic-legacy-value"
            elif cleanup_case == "invalid":
                expected_resource = b"invalid-synthetic-resource"
            elif cleanup_case != "absent":
                raise ValueError("Unknown cleanup fixture")
            if expected_resource is not None:
                client.write_bytes(expected_resource)
            legacy.write_bytes(old)
            if cleanup_case != "matching":
                expected_legacy = old
            protected = app / "portal_secret.txt.bak"
            protected.write_bytes(old)
            if unrelated:
                cwd_legacy = work / legacy.name
                cwd_legacy.write_bytes(old)
        with socket.socket() as probe, socket.socket() as overlay_probe:
            probe.bind(("127.0.0.1", 0))
            overlay_probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            overlay_port = overlay_probe.getsockname()[1]
        if account_fixture:
            default_db, active_db = create_account_smoke_fixture(work)
            untouched_default = default_db.read_bytes()
        # Only the disposable copy has this configuration; never modify the ZIP.
        (work / "config.json").write_text(json.dumps({
            "developer_api_enabled": True, "developer_api_port": port,
            "websocket_data_port": overlay_port,
            "capture_method": "direct_window", "obs_control_enabled": False,
            "game_overlay_enabled": False, "autosave_image": False,
            "portal_token": "", "rivals": [],
        }), encoding="utf-8")
        env = os.environ.copy()
        for key in ("SDVX_PLAY_SCORE_CALIBRATION", "SDVX_PLAY_SCORE_DIAGNOSTICS", "SDVX_CAPTURE_DIAGNOSTICS", "SDVXH_SELECT_MODE"):
            env.pop(key, None)
        env.pop("maya2_key", None)
        # No real update/download or Portal connection during this synthetic smoke.
        env.update(QT_QPA_PLATFORM="offscreen", HTTPS_PROXY="http://127.0.0.1:1",
                   HTTP_PROXY="http://127.0.0.1:1", ALL_PROXY="http://127.0.0.1:1",
                   NO_PROXY="localhost,127.0.0.1")
        # Never forward native output (which bypasses Python stream redirection).
        # Only fixed, checked smoke results are printed by this verifier.
        env.pop("SDVX_PORTAL_DISTRIBUTABLE_VALUE", None)
        proc = subprocess.Popen([str(app / "sdvx_helper.exe")], cwd=work, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
            if not connected:
                stages = work / "log/startup.log"
                if stages.exists():
                    for line in stages.read_text("ascii").splitlines():
                        if re.fullmatch(r"[0-9. ]+ [a-z-]+", line):
                            print("Startup phase", line)
            assert connected, f"normal executable did not expose play endpoint (unrelated_cwd={unrelated}, exit={proc.poll()})"
            assert f"[bundled] loaded SHA-256={BUNDLED_PROFILE_SHA256}" in text
            if account_fixture:
                check_account_overlay(overlay_port)
                assert default_db.read_bytes() == untouched_default, "Unused default database changed"
                assert active_db.is_file(), "Active score store absent"
                print("Frozen account fixture: independent active score history and unchanged default database verified")
            if cleanup_case is not None:
                if expected_legacy is None:
                    assert not legacy.exists(), "duplicate legacy file remains"
                else:
                    assert legacy.read_bytes() == expected_legacy, "nonmatching legacy file changed"
                if expected_resource is None:
                    assert not client.exists(), "absent bundled resource created"
                else:
                    assert client.read_bytes() == expected_resource, "bundled client changed"
                assert protected.read_bytes() == old, "backup legacy file changed"
                if unrelated:
                    assert cwd_legacy.read_bytes() == old, "other working directory changed"
                print(f"Frozen Portal legacy cleanup: {cleanup_case} passed")
            if client.exists():
                portal_log = (work / "log/portal_manager.log").read_text(encoding="utf-8", errors="replace")
                if cleanup_case == "invalid":
                    assert "Portal client resource invalid" in portal_log
                    assert "Portal client resource loaded" not in portal_log
                else:
                    assert "Portal client resource loaded" in portal_log, "frozen Portal resource was not loaded"
                    print("Frozen Portal client resource loaded (value not logged)")
            print(f"Normal exe started; play subscribed; [bundled] hash matched; unrelated_cwd={unrelated}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=15)



def check_update_copy(zip_path):
    """Exercise the existing updater's robocopy flags, with dummy runtime data.

    No updater restart, installation, or real existing environment is involved.
    """
    with ZipFile(zip_path) as archive:
        profile = archive.read(f"sdvx_helper/{BUNDLED_PROFILE_NAME}")
        master = archive.read(MASTER_MEMBER)
        # Non-main verification artifacts deliberately omit the resource. Use synthetic
        # bytes for the isolated updater-copy check, never for the artifact.
        resource_path = f"sdvx_helper/{CLIENT_FILE}"
        client = (archive.read(resource_path) if resource_path in archive.namelist()
                  else encode_client("synthetic-copy-test-portal-value"))
    for old_profile in (None, b"old-package-profile"):
        with tempfile.TemporaryDirectory(prefix="sdvx-update-copy-") as tmp:
            root = Path(tmp)
            source, dest = root / "new source", root / "old dest"
            source.mkdir()
            dest.mkdir()
            (source / "resources").mkdir()
            (dest / "resources").mkdir()
            (source / "resources/musiclistv4.sdvxh").write_bytes(master)
            old_master = dest / "resources/musiclistv2.sdvxh"
            old_v3 = dest / "resources/musiclistv3.sdvxh"
            old_v3.write_bytes(b"old v3")
            old_master.write_bytes(b"legacy music data")
            (source / BUNDLED_PROFILE_NAME).write_bytes(profile)
            (source / "version.txt").write_text("v.2.1.0")
            (dest / "version.txt").write_text("old")
            if old_profile is not None:
                (dest / BUNDLED_PROFILE_NAME).write_bytes(old_profile)
            (source / CLIENT_FILE).write_bytes(client)
            legacy = dest / "portal_secret.txt"
            legacy.write_bytes(b"synthetic-old-local-file")
            (dest / CLIENT_FILE).write_bytes(encode_client("synthetic-old-resource"))
            personal = dest / "custom calibration.json"
            personal.write_bytes(b"dummy-user-calibration")
            registry = dest / "accounts.json"
            registry.write_bytes(b"synthetic registry")
            account_db = dest / "accounts" / "synthetic" / "sdvx_helper.db"
            account_db.parent.mkdir(parents=True)
            account_db.write_bytes(b"synthetic account database")
            # Same replacement options as src/update.py on #58. version.txt
            # is copied separately by the existing restart script.
            copied = subprocess.run(["robocopy", str(source), str(dest), "/E",
                                     "/COPY:DAT", "/IS", "/IT", "/R:5", "/W:2",
                                     "/XF", "version.txt"], capture_output=True, timeout=30)
            assert (dest / "resources/musiclistv4.sdvxh").read_bytes() == master
            assert old_v3.read_bytes() == b"old v3"
            assert old_master.read_bytes() == b"legacy music data"
            assert copied.returncode < 8, f"robocopy failure: {copied.returncode}"
            assert (dest / BUNDLED_PROFILE_NAME).read_bytes() == profile
            assert personal.read_bytes() == b"dummy-user-calibration"
            assert registry.read_bytes() == b"synthetic registry"
            assert account_db.read_bytes() == b"synthetic account database"
            assert (dest / CLIENT_FILE).read_bytes() == client
            assert legacy.read_bytes() == b"synthetic-old-local-file"
            assert (dest / "version.txt").read_text() == "old"
    print("Updater copy flags: standard and Portal resource replaced; external profile, legacy Portal file and account stores preserved")


def main():
    assert __debug__
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--portal-required", action="store_true",
                        help="verify a trusted main or formal package containing the distributable resource")
    args = parser.parse_args()
    inspect(args.archive, portal_required=args.portal_required)
    if args.smoke:
        check_update_copy(args.archive)
        smoke(args.archive)
        smoke(args.archive, unrelated=True)
        if not args.portal_required:
            smoke(args.archive, unrelated=True, cleanup_case="different")
            smoke(args.archive, unrelated=True, cleanup_case="invalid")


if __name__ == "__main__":
    main()
