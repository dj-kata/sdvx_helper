"""合成データ限定。Windows CI では実際の削除処理を一時フォルダで確認する。"""
from contextlib import chdir
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src import portal_cleanup as cleanup
from src import portal_distribution
from src.portal_distribution import CLIENT_FILE, encode_client, MAX_SIZE


FIXTURE = "synthetic-only-旧版"
DATA = FIXTURE.encode()


class PortalCleanupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(portal_distribution, "_runtime_required", False))
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.app = root / "日本語 配布"
        self.app.mkdir()
        self.exe = self.app / "sdvx_helper.exe"
        self.exe.touch()
        self.client = self.app / CLIENT_FILE
        self.client.write_bytes(encode_client(FIXTURE))
        self.old = self.app / "portal_secret.txt"
        self.old.write_bytes(DATA)
        self.cwd_old = root / self.old.name
        self.cwd_old.write_bytes(DATA)
        self.enterContext(chdir(root))
        self.enterContext(patch.object(sys, "executable", str(self.exe)))
        self.enterContext(patch.object(sys, "frozen", True, create=True))
        if sys.platform != "win32":
            # 非Windowsではカーネルの呼び出しだけを置換。照合とファイル読取は本体を通す。
            api = Mock()
            api.CreateFileW.side_effect = self.open_fake
            api.SetFileInformationByHandle.side_effect = self.dispose_fake
            self.enterContext(patch.object(ctypes, "WinDLL", return_value=api, create=True))
            self.enterContext(patch.object(os, "O_BINARY", 0, create=True))
            crt = SimpleNamespace(open_osfhandle=lambda handle, flags: handle)
            self.enterContext(patch.dict(sys.modules, {"msvcrt": crt}))
            self.enterContext(patch.object(sys, "platform", "win32"))

    def open_fake(self, path, access, share, security, creation, flags, template):
        self.assertEqual(Path(path), self.old)
        self.assertEqual((access, share, creation, flags), (0x80010000, 0, 3, 0x00200000))
        return os.open(path, os.O_RDONLY)

    def dispose_fake(self, fd, info, buffer, length):
        self.assertTrue(os.path.samestat(os.fstat(fd), self.old.lstat()))
        self.assertEqual((info, length, ctypes.string_at(buffer, length)), (4, 1, b"\x01"))
        self.old.unlink()
        return True

    def test_single_value_only_and_second_start(self):
        protected = [self.app / name for name in (".env", "config.json", "result.db", "portal_secret.txt.bak")]
        for file in protected:
            file.write_bytes(DATA)
        for ending in (b"", b"\n", b"\r\n"):
            with self.subTest(ending=ending):
                self.old.write_bytes(DATA + ending)
                self.assertTrue(cleanup.cleanup_legacy_portal_file())
                self.assertFalse(self.old.exists())
                self.assertFalse(cleanup.cleanup_legacy_portal_file())
                for file in protected + [self.cwd_old]:
                    self.assertEqual(file.read_bytes(), DATA)
                self.assertEqual(self.client.read_bytes(), encode_client(FIXTURE))

    def test_edits_malformed_and_different_values_stay(self):
        for data in (b"", b"other", DATA + b" ", b" " + DATA, DATA + b"\nother",
                     DATA + b"\n\n", DATA + b"\r", b"\xff", b"x" * (MAX_SIZE + 1)):
            with self.subTest(size=len(data)):
                self.old.write_bytes(data)
                self.assertFalse(cleanup.cleanup_legacy_portal_file())
                self.assertEqual(self.old.read_bytes(), data)

    def test_client_invalid_absent_or_rotated(self):
        Path(CLIENT_FILE).write_bytes(encode_client(FIXTURE))
        for data in (b"broken", b"", encode_client("new-dummy"), None):
            self.client.unlink()
            if data is not None:
                self.client.write_bytes(data)
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
            self.assertEqual(self.old.read_bytes(), DATA)

    def test_non_release_entry_points(self):
        with patch.object(sys, "frozen", False):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        for name in ("sdvx_helper.exe", str(self.app / "another.exe")):
            with patch.object(sys, "executable", name):
                self.assertFalse(cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.old.read_bytes(), DATA)

    def test_directories_and_links_are_not_removed(self):
        for path in (self.old, self.client):
            other = path.with_suffix(".hold")
            path.rename(other)
            path.mkdir()
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
            path.rmdir()
            path.hardlink_to(other)
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
            self.assertTrue(path.samefile(other))
            path.unlink()
            if os.name != "nt":
                path.symlink_to(other)
                self.assertFalse(cleanup.cleanup_legacy_portal_file())
                self.assertTrue(path.is_symlink())
                path.unlink()
            other.rename(path)
        self.assertEqual(self.old.read_bytes(), DATA)

    def test_reparse_and_unidentified_files_are_excluded(self):
        info = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_ino=9, st_size=4,
                               st_dev=1, st_mtime_ns=1, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with self.assertRaises(ValueError):
            cleanup._file_id(info)
        info.st_file_attributes = info.st_ino = 0
        with self.assertRaises(ValueError):
            cleanup._file_id(info)

    def test_replacement_even_with_same_bytes(self):
        original = cleanup._remove_windows
        def replace(path, identity, value):
            path.rename(path.with_suffix(".orig"))
            path.write_bytes(DATA)
            return original(path, identity, value)
        with patch.object(cleanup, "_remove_windows", replace):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.old.read_bytes(), DATA)

    def test_resource_changes_during_cleanup(self):
        read = os.read
        def rotate(fd, count):
            data = read(fd, count)
            self.client.write_bytes(encode_client("changed-dummy"))
            return data
        with patch.object(os, "read", rotate):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.old.read_bytes(), DATA)

    def test_client_replaced_during_resource_read_is_not_eligible(self):
        original = cleanup.read_client

        def replace(app):
            value = original(app)
            self.client.rename(self.client.with_suffix(".orig"))
            self.client.write_bytes(encode_client(FIXTURE))
            return value

        with patch.object(cleanup, "read_client", replace):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.old.read_bytes(), DATA)

    def test_short_read_cannot_drop_trailing_data(self):
        self.old.write_bytes(DATA + b"\nsecond")
        with patch.object(os, "read", return_value=DATA):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.old.read_bytes(), DATA + b"\nsecond")

    def test_locked_or_inaccessible_file(self):
        api = Mock()
        api.CreateFileW.return_value = wintypes.HANDLE(-1).value
        with patch.object(ctypes, "WinDLL", return_value=api):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
            api.SetFileInformationByHandle.assert_not_called()
        with patch.object(cleanup, "_remove_windows", side_effect=PermissionError):
            self.assertFalse(cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.old.read_bytes(), DATA)
        self.assertTrue(cleanup.cleanup_legacy_portal_file())


if __name__ == "__main__":
    unittest.main()
