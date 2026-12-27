"""Exercise the GNU make packaging boundary on Linux/WSL using dummy files.

No SDK, credentials, Windows executable, or network access is used.
Run explicitly: python3 -B misc/verify_make_packaging.py
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from zipfile import ZipFile
import hashlib


MAKEFILE = Path(__file__).resolve().parents[1] / "Makefile"
PROFILE = MAKEFILE.parent / "misc/calibration/s2b-r26.json"
PROFILE_NAME = "play-score-calibration.json"
PROFILE_SHA256 = "9936ec5f19980678a23a88e955e67536316a9f53080b6c992faf60e0116b2eb0"


class MakePackaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copyfile(MAKEFILE, self.root / "Makefile")
        self.runtime = self.root / "sdvx_helper"
        self.dest = self.root / "local" / "sdvx_helper"
        self.old_zip = self.root / "sdvx_helper.zip"
        shutil.copyfile(PROFILE, self.root / "origin.json")
        self.runtime.mkdir()
        self.dest.mkdir(parents=True)
        (self.runtime / ".built").touch()
        (self.runtime / "sdvx_helper.db").write_bytes(b"old-dummy-db")
        (self.runtime / "config.json").write_text('{"demo": true}', encoding="utf-8")
        (self.runtime / "log").mkdir()
        (self.runtime / "log" / "local.log").write_bytes(b"old-dummy-log")
        (self.dest / "sdvx_helper.db").write_bytes(b"sync-dummy-db")
        (self.dest / "jacket_webhooks.env").write_bytes(b"dummy-runtime-sidecar")
        for folder in (self.runtime, self.dest):
            (folder / "accounts.json").write_bytes(b"synthetic registry")
            account_db = folder / "accounts" / "synthetic" / "sdvx_helper.db"
            account_db.parent.mkdir(parents=True)
            account_db.write_bytes(b"synthetic account DB")
        self.stubs = self.root / "stubs"
        self.stubs.mkdir()
        self.stub("uv", """import os, sys, hashlib, shutil
from pathlib import Path
expected = ["run", "setup.py", "build_exe"]
if sys.argv[1:4] != expected or len(sys.argv) != 5:
    raise SystemExit(8)
Path("freeze-was-called").touch()
if os.getenv("STUB_FAILURE") == "build":
    raise SystemExit(17)
stage = Path(sys.argv[4].removeprefix("--build-exe="))
assert len(stage.parts) == 2 and stage.parent.name.startswith(".sdvx-package.")
stage.mkdir()
profile = Path("origin.json")
assert hashlib.sha256(profile.read_bytes()).hexdigest() == "9936ec5f19980678a23a88e955e67536316a9f53080b6c992faf60e0116b2eb0"
shutil.copyfile(profile, stage / "play-score-calibration.json")
(stage / "sdvx_helper.exe").write_bytes(b"new-dummy-exe")
""")
        self.stub("archive", """import os, sys
from pathlib import Path
from zipfile import ZipFile
import hashlib
with ZipFile(sys.argv[1], "w") as output:
    for path in Path(sys.argv[2]).rglob("*"):
        if path.is_file():
            output.write(path)
if os.getenv("STUB_FAILURE") == "archive":
    raise SystemExit(18)
""")
        self.stub("sync", """import os, shutil, sys
from pathlib import Path
if sys.argv[1:4] == ["-av", "--checksum", "--"] and len(sys.argv) == 6:
    shutil.copy2(sys.argv[4], sys.argv[5])
elif sys.argv[1:3] == ["-av", "--"] and len(sys.argv) == 5:
    if os.getenv("STUB_FAILURE") == "sync":
        raise SystemExit(19)
    # Simulate rsync quick-check skipping a corrupt same-size/same-mtime profile.
    dest = Path(sys.argv[4]) / "play-score-calibration.json"
    if os.getenv("STUB_FAILURE") == "same-size-time":
        assert dest.stat().st_size == (Path(sys.argv[3]) / dest.name).stat().st_size
        data = dest.read_bytes()
        shutil.copytree(sys.argv[3], sys.argv[4], dirs_exist_ok=True)
        dest.write_bytes(data)
    else:
        shutil.copytree(sys.argv[3], sys.argv[4], dirs_exist_ok=True)
else:
    raise SystemExit(9)
""")

    def stub(self, name, body):
        path = self.stubs / name
        path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
        path.chmod(0o700)

    def make(self, goal, fail=""):
        result = subprocess.run(
            ["make", goal, f"WUV={self.stubs / 'uv'}", f"ZIP={self.stubs / 'archive'}",
             f"RSYNC={self.stubs / 'sync'}", "SYNC_DEST=local"],
            env={"PATH": os.environ["PATH"], "STUB_FAILURE": fail},
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
        )
        self.assertTrue((self.root / "freeze-was-called").is_file(), result.stderr)
        self.assertEqual((self.runtime / "sdvx_helper.db").read_bytes(), b"old-dummy-db")
        self.assertEqual((self.runtime / "log" / "local.log").read_bytes(), b"old-dummy-log")
        self.assertEqual((self.dest / "sdvx_helper.db").read_bytes(), b"sync-dummy-db")
        self.assertEqual((self.dest / "jacket_webhooks.env").read_bytes(), b"dummy-runtime-sidecar")
        for folder in (self.runtime, self.dest):
            self.assertEqual((folder / "accounts.json").read_bytes(), b"synthetic registry")
            self.assertEqual((folder / "accounts" / "synthetic" / "sdvx_helper.db").read_bytes(), b"synthetic account DB")
        self.assertEqual(list(self.root.glob(".sdvx-package.*")), [])
        return result

    def assert_clean_zip(self):
        with ZipFile(self.old_zip) as archive:
            self.assertEqual(set(archive.namelist()), {"sdvx_helper/sdvx_helper.exe", f"sdvx_helper/{PROFILE_NAME}"})
            self.assertEqual(hashlib.sha256(archive.read(f"sdvx_helper/{PROFILE_NAME}")).hexdigest(), PROFILE_SHA256)
            self.assertEqual(archive.read("sdvx_helper/sdvx_helper.exe"), b"new-dummy-exe")

    def test_zip_only_regeneration_uses_clean_stage_without_copying_old_runtime(self):
        result = self.make("sdvx_helper.zip")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean_zip()

    def test_normal_build_keeps_previous_zip_on_freeze_or_archive_failure(self):
        for fail in ("build", "archive"):
            with self.subTest(fail=fail):
                self.old_zip.write_bytes(b"old-public-zip")
                result = self.make("all", fail)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.old_zip.read_bytes(), b"old-public-zip")

    def test_build_sync_copies_only_clean_payload_and_keeps_destination_data(self):
        (self.dest / PROFILE_NAME).write_bytes(b"previous package profile")
        (self.dest / "my-external.json").write_bytes(b"my profile")
        result = self.make("build-sync")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dest / PROFILE_NAME).read_bytes(), PROFILE.read_bytes())
        self.assertEqual((self.dest / "my-external.json").read_bytes(), b"my profile")
        self.assert_clean_zip()
        self.assertEqual((self.dest / "sdvx_helper.exe").read_bytes(), b"new-dummy-exe")
        self.assertFalse((self.dest / "config.json").exists())
        self.assertFalse((self.dest / "log").exists())

    def test_sync_quick_check_cannot_leave_corrupt_standard(self):
        reserved = self.dest / PROFILE_NAME
        reserved.write_bytes(b"x" * len(PROFILE.read_bytes()))
        personal = self.dest / "my-external.json"
        personal.write_bytes(b"my profile")
        result = self.make("build-sync", "same-size-time")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reserved.read_bytes(), PROFILE.read_bytes())
        self.assertEqual(personal.read_bytes(), b"my profile")
        self.assert_clean_zip()

    def test_dist_includes_pinned_profile_and_exe(self):
        result = self.make("dist")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean_zip()
        self.assertEqual((self.root / "to_bin" / PROFILE_NAME).read_bytes(), PROFILE.read_bytes())
        self.assertTrue((self.root / "to_bin/sdvx_helper.exe").is_file())

    def test_corrupt_or_missing_profile_keeps_prior_zip(self):
        self.old_zip.write_bytes(b"old-public-zip")
        for content in (b"corrupt", None):
            path = self.root / "origin.json"
            if content is None:
                path.unlink()
            else:
                path.write_bytes(content)
            self.assertNotEqual(self.make("all").returncode, 0)
            self.assertEqual(self.old_zip.read_bytes(), b"old-public-zip")

    def test_sync_failure_does_not_replace_previous_public_zip(self):
        self.old_zip.write_bytes(b"old-public-zip")
        result = self.make("build-sync", "sync")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.old_zip.read_bytes(), b"old-public-zip")


if __name__ == "__main__":
    unittest.main(verbosity=2)
