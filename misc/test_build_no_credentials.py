"""Regression tests for secret-free packaging; no credentials or cx_Freeze needed."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch


from src.play_calibration_resource import (
    BUNDLED_PROFILE_NAME, SOURCE_PROFILE_PATH, verify_bundled_profile,
)

SETUP = Path(__file__).resolve().parents[1] / "setup.py"
FIXTURE = "synthetic-test-data-not-a-credential"


class FakeFreezeCommand:
    called = False
    build_exe = "build/sdvx_helper_freeze"

    def run(self):
        self.called = True
        stage = Path(self.build_exe)
        stage.mkdir(parents=True)
        (stage / "public-file.txt").write_text("built", encoding="utf-8")
        shutil.copyfile(SOURCE_PROFILE_PATH, stage / BUNDLED_PROFILE_NAME)
        (stage / "resources").mkdir()
        for name in ("musiclistv4.sdvxh", "result_badges.rgb"):
            shutil.copyfile(Path("resources") / name, stage / "resources" / name)


class BuildWithoutCredentialsTest(unittest.TestCase):
    def setup_module(self, root):
        (root / "resources").mkdir()
        (root / "resources/musiclistv2.sdvxh").write_bytes(b"old")
        (root / "resources/musiclistv3.sdvxh").write_bytes(b"previous")
        for name in ("musiclistv4.sdvxh", "result_badges.rgb"):
            shutil.copyfile(SETUP.parent / "resources" / name, root / "resources" / name)
        package = ModuleType("cx_Freeze")
        package.setup = Mock()
        package.Executable = Mock()
        build = ModuleType("cx_Freeze.command.build_exe")
        build.build_exe = FakeFreezeCommand
        (root / ".env").write_text("maya2_key=" + FIXTURE, encoding="utf-8")
        with (
            chdir(root),
            patch.dict(sys.modules, {
                "cx_Freeze": package,
                "cx_Freeze.command": ModuleType("cx_Freeze.command"),
                "cx_Freeze.command.build_exe": build,
                "PySide6": None,
            }),
            patch.dict(os.environ, {"maya2_key": FIXTURE}),
            patch("platform.machine", return_value="mock"),
            redirect_stdout(StringIO()) as output,
        ):
            module = runpy.run_path(str(SETUP))
        self.assertNotIn(FIXTURE, output.getvalue())
        return module, package.setup.call_args.kwargs["options"]["build_exe"]

    def test_keys_are_neither_written_nor_included(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, options = self.setup_module(root)
            master = Path("resources/musiclistv4.sdvxh")
            badges = Path("resources/result_badges.rgb")
            self.assertEqual(options["include_files"], [(str(SOURCE_PROFILE_PATH), BUNDLED_PROFILE_NAME),
                                                        (str(master), master.as_posix()),
                                                        (str(badges), badges.as_posix())])
            self.assertTrue({"src.portal_secret", "src.credentials", "src.credentials_encrypted"}
                            <= set(options["excludes"]))
            self.assertNotIn("src.storage", options["includes"])
            self.assertFalse((root / "build").exists())
            with chdir(root):
                module["build_exe"]().run()
            self.assertTrue((root / "sdvx_helper/public-file.txt").is_file())
            verify_bundled_profile(root / "sdvx_helper" / BUNDLED_PROFILE_NAME)
            self.assertFalse((root / "build/portal_secret.txt").exists())
            self.assertFalse((root / "build/jacket_webhooks.env").exists())

    def test_changed_result_badges_refused_before_publish(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, _ = self.setup_module(root)
            (root / "resources/result_badges.rgb").write_bytes(b"wrong")
            with chdir(root), self.assertRaisesRegex(ValueError, "Invalid result badge"):
                module["build_exe"]().run()
            self.assertFalse((root / "sdvx_helper").exists())

    def test_stale_private_build_or_destination_refused_and_not_erased(self):
        for path in (
            "build/sdvx_helper_freeze/PORTAL_SECRET.TXT",
            "sdvx_helper/jacket_webhooks.env",
            "sdvx_helper/portal-client.dat",
            "sdvx_helper/sdvx_helper.db",
            "resources/private/.env",
            "template/private/config.json",
        ):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                module, _ = self.setup_module(root)
                private = root / path
                private.parent.mkdir(parents=True, exist_ok=True)
                private.write_text(FIXTURE, encoding="utf-8")
                command = module["build_exe"]()
                with chdir(root), self.assertRaisesRegex(RuntimeError, "Private files found"):
                    command.run()
                self.assertFalse(command.called)
                self.assertEqual(private.read_text(encoding="utf-8"), FIXTURE)

    def test_custom_package_stage_does_not_read_or_write_old_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, _ = self.setup_module(root)
            old = root / "sdvx_helper"
            old.mkdir()
            (old / "sdvx_helper.db").write_text(FIXTURE, encoding="utf-8")
            command = module["build_exe"]()
            command.build_exe = "build/new-stage/sdvx_helper"
            with chdir(root):
                command.run()
            self.assertTrue((root / command.build_exe / "public-file.txt").is_file())
            self.assertEqual((old / "sdvx_helper.db").read_text(encoding="utf-8"), FIXTURE)
            self.assertFalse((old / "public-file.txt").exists())

    def test_packaging_rejects_runtime_logs_and_custom_database_names(self):
        for relative in ("log/session.log", "state/results.sqlite3", "capture/events.jsonl"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                module, _ = self.setup_module(root)
                command = module["build_exe"]()
                command.build_exe = "build/new-stage/sdvx_helper"
                bad = root / command.build_exe / relative
                bad.parent.mkdir(parents=True)
                bad.write_text(FIXTURE, encoding="utf-8")
                with chdir(root), self.assertRaisesRegex(RuntimeError, "Private files found"):
                    command.run()
                self.assertFalse(command.called)
                self.assertEqual(bad.read_text(encoding="utf-8"), FIXTURE)

    def test_missing_or_changed_bundled_origin_fails_before_build(self):
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "profile.json"
                if corrupt:
                    path.write_text("{}")
                with patch("src.play_calibration_resource.SOURCE_PROFILE_PATH", path):
                    with self.assertRaises((OSError, ValueError)):
                        self.setup_module(root)
                self.assertFalse((root / "build").exists())

    def test_missing_or_changed_frozen_profile_is_not_copied(self):
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                module, _ = self.setup_module(root)
                def incomplete(command):
                    path = root / command.build_exe
                    path.mkdir(parents=True)
                    if corrupt:
                        (path / BUNDLED_PROFILE_NAME).write_text("{}")
                with chdir(root), patch.object(FakeFreezeCommand, "run", incomplete):
                    with self.assertRaises((OSError, ValueError)):
                        module["build_exe"]().run()
                self.assertFalse((root / "sdvx_helper").exists())

    def test_private_freezer_output_not_copied(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module, _ = self.setup_module(root)

            def contaminated(_command):
                path = root / "build/sdvx_helper_freeze/lib/src"
                path.mkdir(parents=True)
                (path / "credentials.pyc").write_bytes(b"dummy")

            with chdir(root), patch.object(FakeFreezeCommand, "run", contaminated):
                with self.assertRaisesRegex(RuntimeError, "Private files found"):
                    module["build_exe"]().run()
            self.assertFalse((root / "sdvx_helper").exists())
