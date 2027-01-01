"""Exercise publication with isolated files. Never open Explorer or inject keys."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import pack_collector as pack, pack_export as export


class Export(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.base / "日本語 配布先"
        self.local = self.base / "local"
        self.local.mkdir()
        self.home.mkdir()
        self.source = self.local / "original.zip"
        self.source.write_bytes(b"verified copy transport fixture")
        self.expected = export.digest(self.source)
        self.monitor = pack.Monitor()
        self.enterContext(patch.object(export.time, "strftime", return_value="20270101-183850"))

    def publish(self, complete=True):
        return export.publish(self.source, self.expected, complete, self.home, self.monitor)

    def test_separate_and_collision(self):
        with chdir(self.local):
            first = self.publish()
            self.assertEqual(first, self.home / "提出用/pack-20270101-183850.zip")
            self.assertFalse((self.home / "途中停止").exists())
            paths = [first, self.publish(), self.publish()]
            self.assertEqual([p.name[-6:] for p in paths[1:]], ["02.zip", "03.zip"])
            part = self.publish(False)
            self.assertEqual(part, self.home / "途中停止/partial-20270101-183850.zip")
            self.assertEqual(set(first.parent.iterdir()), set(paths))
            self.assertEqual(set(part.parent.iterdir()), {part})
            for item in paths + [part, self.source]:
                self.assertEqual(export.digest(item), self.expected)
            self.assertEqual(set(self.local.iterdir()), {self.source})

    def test_race_after_copy(self):
        commit = export._commit
        def competitor(stage, final, *args):
            if not final.stem.endswith("-02"):
                final.write_bytes(b"someone else")
            commit(stage, final, *args)
        with patch.object(export, "_commit", competitor):
            path = self.publish()
        self.assertTrue(path.name.endswith("-02.zip"))
        self.assertEqual((path.parent / "pack-20270101-183850.zip").read_bytes(), b"someone else")

    def test_existing_file_and_link(self):
        elsewhere = self.base / "outside"
        elsewhere.mkdir()
        for complete, name in ((True, "提出用"), (False, "途中停止")):
            folder = self.home / name
            folder.write_bytes(b"keep")
            self.assertEqual(self.publish(complete), self.source)
            self.assertEqual(folder.read_bytes(), b"keep")
            folder.unlink()
            if os.name == "nt":
                subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(folder), str(elsewhere)],
                               check=True, capture_output=True)
                self.assertTrue(folder.is_junction())
            else:
                folder.symlink_to(elsewhere, target_is_directory=True)
            self.assertEqual(self.publish(complete), self.source)
            self.assertEqual(list(elsewhere.iterdir()), [])
            self.assertEqual(self.monitor.fallback, "directory")

    def test_no_privileges(self):
        with patch.object(os, "mkdir", side_effect=PermissionError):
            self.assertEqual(self.publish(), self.source)
        self.assertEqual(self.monitor.export_location, "local")
        self.assertEqual(self.monitor.fallback, "directory")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_interrupted_full_or_corrupt(self):
        for trouble in (KeyboardInterrupt(), OSError(28, "full"), None):
            def broken(src, out):
                out.write(src.read(4))
                if trouble:
                    raise trouble
            with self.subTest(trouble=trouble), patch.object(export.shutil, "copyfileobj", broken):
                self.assertEqual(self.publish(), self.source)
                self.assertEqual(self.monitor.fallback, "copy" if trouble else "integrity")
                self.assertEqual(export.digest(self.source), self.expected)
                self.assertEqual(list(self.home.rglob("*")), [self.home / "提出用"])

    def test_post_commit_corruption(self):
        commit = export._commit
        def corrupt(stage, final, *args):
            commit(stage, final, *args)
            final.write_bytes(b"bad")
        with patch.object(export, "_commit", corrupt):
            self.assertEqual(self.publish(), self.source)
        self.assertEqual(self.monitor.copy_check, "failed")
        self.assertEqual(list(self.home.rglob("*.zip")), [])

    def test_different_volumes_never_rename_source(self):
        commit = export._commit
        def check(stage, final, *args):
            self.assertEqual(stage.parent, self.home)
            self.assertNotEqual(stage.parent, self.local)
            self.assertNotEqual(stage.suffix, ".zip")
            commit(stage, final, *args)
        with patch.object(export, "_commit", check):
            self.assertNotEqual(self.publish(), self.source)
        self.assertTrue(self.source.exists())

    def test_frozen_home_and_open_after_live(self):
        running = []
        def live(root, cal, commit, monitor):
            self.assertEqual(monitor.destination, self.home)
            monitor.output = self.publish()
            monitor.export_kind = "complete"
            running.append("disarmed")
            return 0
        with chdir(self.local), patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)}), \
                patch.object(pack.sys, "frozen", True, create=True), \
                patch.object(pack.sys, "executable", str(self.home / "PackCollector.exe")), \
                patch.object(pack, "live", live), patch.object(pack, "check_calibration"), \
                patch.object(pack, "version", return_value="a"*40), patch("builtins.input", return_value=""), \
                patch.object(os, "startfile", create=True, side_effect=lambda path: running.append(path)), \
                redirect_stdout(StringIO()):
            self.assertEqual(pack.main([]), 0)
        self.assertEqual(running, ["disarmed", str(self.home / "提出用")])

    def test_fallback_and_explorer_failure(self):
        (self.home / "提出用").touch()
        self.monitor.output = self.publish()
        with patch.object(os, "startfile", create=True, side_effect=OSError("PRIVATE")) as start, \
                patch("builtins.input", return_value=""), redirect_stdout(StringIO()) as out:
            pack.finish(self.local, self.monitor)
        start.assert_called_once_with(str(self.local))
        self.assertIn(str(self.local), out.getvalue())
        data = (self.local / "diagnostics.txt").read_text(encoding="utf-8-sig")
        for value in ("explorer_open: failed", "export: ok", "export_fallback: True", "export_location: local"):
            self.assertIn(value, data)
        self.assertNotIn(str(self.local), data)
        self.assertNotIn("PRIVATE", data + out.getvalue())
        self.assertEqual(list(self.local.glob("*.zip")), [self.source])

    def test_partial_and_diagnostics(self):
        for key in ("", "o", "d"):
            root = self.local / ("trial-" + key)
            root.mkdir()
            self.monitor.output = self.publish(False)
            with patch.object(os, "startfile", create=True) as start, patch("builtins.input", return_value=key), \
                    redirect_stdout(StringIO()):
                pack.finish(root, self.monitor)
            if key:
                start.assert_called_once_with(str(root if key == "d" else self.home / "途中停止"))
            else:
                start.assert_not_called()
            self.assertTrue((root / "diagnostics.txt").exists())

    def test_source_runs_stay_local(self):
        self.assertEqual(export.publish(self.source, self.expected, True, None, self.monitor), self.source)
        self.assertEqual(list(self.home.iterdir()), [])
