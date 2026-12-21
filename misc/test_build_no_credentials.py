"""Regression tests for secret-free packaging; no credentials or cx_Freeze needed."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch


SETUP = Path(__file__).resolve().parents[1] / "setup.py"
FIXTURE = "synthetic-test-data-not-a-credential"


class FakeFreezeCommand:
    called = False

    def run(self):
        self.called = True
        stage = Path("build/sdvx_helper_freeze")
        stage.mkdir(parents=True)
        (stage / "public-file.txt").write_text("built", encoding="utf-8")


class BuildWithoutCredentialsTest(unittest.TestCase):
    def setup_module(self, root):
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
            self.assertEqual(options["include_files"], [])
            self.assertTrue({"src.portal_secret", "src.credentials", "src.credentials_encrypted"}
                            <= set(options["excludes"]))
            self.assertNotIn("src.storage", options["includes"])
            self.assertFalse((root / "build").exists())
            with chdir(root):
                module["build_exe"]().run()
            self.assertTrue((root / "sdvx_helper/public-file.txt").is_file())
            self.assertFalse((root / "build/portal_secret.txt").exists())
            self.assertFalse((root / "build/jacket_webhooks.env").exists())

    def test_stale_private_build_or_destination_refused_and_not_erased(self):
        for path in (
            "build/sdvx_helper_freeze/PORTAL_SECRET.TXT",
            "sdvx_helper/jacket_webhooks.env",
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
