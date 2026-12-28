"""Generated images, temporary SQLite stores, offscreen widgets. No game IO."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from PIL import Image

from src.accounts import Accounts, DEFAULT_ID, AccountError
from src.classes import detect_mode, difficulty, clear_lamp
from src.config_dialog import ConfigDialog, ImageImportWorker, _ImageImportSelectionDialog
from src.database_sqlite import SQLiteDatabase
from src.image_import_scope import ImageImportScope, scan_image_import, verified_image_stream
from src import image_import_scope


class Fixture:
    """Use real isolated SQLite stores but substitute the OCR-facing adapter."""

    def __init__(self, paths):
        self.account_paths = paths
        paths.score_db.parent.mkdir(parents=True, exist_ok=True)
        self.db = SQLiteDatabase(str(paths.score_db))
        self.added = []

    def add(self, result, commit=False):
        self.added.append(result)
        self.db.insert_personal_result(dict(title=result.title, difficulty=result.difficulty.value,
            lamp=result.lamp.value, score=result.score, timestamp=result.timestamp,
            detect_mode=result.detect_mode.value, image_path=result.image_path))
        if commit:
            self.db.commit()
        return True

    def commit(self):
        self.db.commit()

    @contextmanager
    def result_batch(self):
        before = len(self.added)
        try:
            yield
            self.db.commit()
        except Exception:
            self.db.rollback()
            del self.added[before:]
            raise


class ImageImportScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp).resolve()
        self.accounts = Accounts(self.root / "accounts.json")
        self.a = self.accounts.add("A", share_with=DEFAULT_ID)
        self.b = self.accounts.add("B")
        self.c = self.accounts.add("C", share_with=self.b.id)
        self.accounts.save()
        self.folder = self.root / "共有 画像"
        self.folder.mkdir()
        self.default = self.image("sdvx_20261227_000001.png", 1)
        self.a_image = self.image(f"sdvx_20261227_000002_{self.a.id}.png", 2)
        self.b_image = self.image(f"sdvx_20261227_000003_{self.b.id}.png", 3)
        self.c_image = self.image(f"sdvx_20261227_000004_{self.c.id}.png", 4)
        self.legacy = self.image("legacy external.jpg", 5)
        self.a_unlinked = self.image(f"sdvx_20261227_000006_{self.a.id}.png", 6)
        self.b_unlinked = self.image(f"sdvx_20261227_000007_{self.b.id}.png", 7)
        self.conflict = self.image("conflicting.png", 8)
        self.seed(DEFAULT_ID, self.default, self.a_image, self.conflict)
        self.seed(self.b.id, self.b_image, self.c_image, self.conflict)

    def image(self, name, color):
        path = self.folder / name
        Image.new("RGB", (1080, 1920), (color, color, color)).save(path)
        os.utime(path, (1700000000 + color, 1700000000 + color))
        return path.resolve()

    def seed(self, account_id, *paths):
        db = Fixture(self.accounts.paths(account_id))
        try:
            for path in paths:
                db.db.insert_personal_result(dict(title="synthetic", difficulty=2, lamp=2,
                    score=9000000, timestamp=1700000000, detect_mode=4, image_path=str(path)))
            db.db.commit()
        finally:
            db.db.close()

    def bound(self, account_id):
        self.accounts.select(account_id)
        self.accounts.save()
        db = Fixture(self.accounts.paths(account_id))
        self.addCleanup(db.db.close)
        return db

    def plan(self, bound):
        return scan_image_import(ImageImportScope.for_database(bound), self.folder)

    def worker(self, bound, *, prompt=False):
        reader = Mock()
        reader.detect_screen.return_value = detect_mode.result
        reader.read_from_result.return_value = {"title": "synthetic", "difficulty": difficulty.exhaust,
                                               "lamp": clear_lamp.clear, "score": 9100000}
        worker = ImageImportWorker(str(self.folder), bound, reader, prompt_for_unverified=prompt)
        return worker, reader

    def test_current_store_only_auto_and_same_store_groups(self):
        expected = {DEFAULT_ID: {self.default, self.a_image}, self.a.id: {self.default, self.a_image},
                    self.b.id: {self.b_image, self.c_image}, self.c.id: {self.b_image, self.c_image}}
        before = {p: p.read_bytes() for p in (self.accounts.paths(DEFAULT_ID).score_db,
                                             self.accounts.paths(self.b.id).score_db)}
        for account, values in expected.items():
            with self.subTest(account=account):
                plan = self.plan(self.bound(account))
                self.assertTrue(plan.complete)
                self.assertEqual({x.path for x in plan.automatic}, values)
                self.assertIn(self.conflict, {x.path for x in plan.review})
        for p, data in before.items():
            self.assertEqual(p.read_bytes(), data)
        self.assertFalse((self.root / "accounts" / self.a.id / "sdvx_helper.db").exists())
        self.assertFalse((self.root / "accounts" / self.c.id / "sdvx_helper.db").exists())

    def test_moved_owner_uses_historical_store_reference_before_filename(self):
        self.accounts.edit(self.b.id, "B moved", "#abcdef", share_with=DEFAULT_ID)
        self.accounts.save()
        default_group = self.plan(self.bound(self.b.id))
        reasons = {x.path:x.reason for x in default_group.entries}
        self.assertEqual(reasons[self.b_image], "foreign_store")
        self.assertEqual(reasons[self.c_image], "foreign_store")
        self.assertEqual(reasons[self.b_unlinked], "same_group_unlinked")
        self.assertNotIn(self.b_unlinked, {x.path for x in default_group.automatic})
        old_store = self.plan(self.bound(self.c.id))
        self.assertEqual({x.path for x in old_store.automatic}, {self.b_image, self.c_image})

    def test_deleted_owner_retained_store_reference_and_unknown_suffix(self):
        d = self.accounts.add("Deleted")
        image = self.image(f"sdvx_20261227_000009_{d.id}.png", 9)
        unlinked = self.image(f"sdvx_20261227_000010_{d.id}.png", 10)
        self.seed(d.id, image)
        self.accounts.delete(d.id)
        self.accounts.save()
        plan = self.plan(self.bound(DEFAULT_ID))
        reasons = {x.path:x.reason for x in plan.entries}
        self.assertEqual(reasons[image], "foreign_store")
        self.assertEqual(reasons[unlinked], "other_or_unknown_account")

    def test_legacy_relative_and_conflicting_references(self):
        image = self.image("legacy-linked.png", 9)
        self.seed(DEFAULT_ID, image.relative_to(self.root))
        plan = self.plan(self.bound(self.a.id))
        reasons = {x.path:x.reason for x in plan.entries}
        self.assertEqual(reasons[image], "owned")
        self.assertEqual(reasons[self.conflict], "multiple_stores")
        self.assertEqual(reasons[self.legacy], "legacy_or_external")

    def test_incomplete_db_inspection_disables_auto(self):
        d = self.accounts.add("Unreadable")
        self.accounts.save()
        file = self.accounts.paths(d.id).score_db
        file.parent.mkdir(parents=True)
        file.write_bytes(b"synthetic invalid SQLite")
        bound = self.bound(self.a.id)
        plan = self.plan(bound)
        self.assertFalse(plan.complete)
        self.assertFalse(plan.automatic)
        self.assertEqual(file.read_bytes(), b"synthetic invalid SQLite")
        worker, reader = self.worker(bound)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 0)
        self.assertEqual(bound.added, [])

    def test_worker_automatic_ocr_only_current_store(self):
        bound = self.bound(self.a.id)
        worker, reader = self.worker(bound)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 2)
        self.assertEqual({Path(r.image_path).resolve() for r in bound.added}, {self.default, self.a_image})
        self.assertNotIn(self.b_image, {Path(r.image_path).resolve() for r in bound.added})

    def test_windows_handle_stat_may_differ_from_path_stat(self):
        bound = self.bound(self.a.id)
        worker, reader = self.worker(bound)
        real_fstat = os.fstat
        def handle_stat(fd):
            info = real_fstat(fd)
            # Windows CRT handle stat may expose different device/inode,
            # link count and timestamp precision than path stat.
            return SimpleNamespace(st_mode=info.st_mode, st_dev=0, st_ino=0,
                st_nlink=1, st_size=info.st_size,
                st_mtime_ns=(info.st_mtime_ns // 1_000_000_000) * 1_000_000_000,
                st_ctime_ns=(info.st_ctime_ns // 1_000_000_000) * 1_000_000_000)
        with patch("os.fstat", side_effect=handle_stat):
            worker.run()
        self.assertEqual(reader.update_screen.call_count, 2)
        self.assertEqual({Path(r.image_path).resolve() for r in bound.added},
                         {self.default, self.a_image})

    def test_same_metadata_different_bytes_cannot_pass_approval(self):
        bound = self.bound(self.a.id)
        plan = self.plan(bound)
        entry = next(e for e in plan.automatic if e.path == self.a_image)
        metadata = image_import_scope._path_identity(entry.path)
        payload = bytearray(entry.path.read_bytes())
        payload[-1] ^= 1  # change exact bytes with same size
        entry.path.write_bytes(payload)
        # Even if a filesystem exposes unchanged path metadata, the
        # bytes actually opened must match the approved digest.
        with patch.object(image_import_scope, "_path_identity", return_value=metadata):
            with self.assertRaises(OSError):
                verified_image_stream(entry.path, entry.identity)

    def test_file_changed_after_ocr_cannot_be_saved(self):
        bound = self.bound(self.a.id)
        worker, reader = self.worker(bound)
        data = reader.read_from_result.return_value
        metadata = image_import_scope._path_identity(self.a_image)
        original = image_import_scope._path_identity
        def metadata_for(path):
            return metadata if Path(path) == self.a_image else original(path)
        changed = False
        def result():
            nonlocal changed
            if not changed:
                # default sorts first; change only the file currently
                # being OCRed on the second call below.
                changed = True
            else:
                payload = bytearray(self.a_image.read_bytes())
                payload[-1] ^= 1
                self.a_image.write_bytes(payload)
            return data
        reader.read_from_result.side_effect = result
        with patch.object(image_import_scope, "_path_identity", side_effect=metadata_for):
            worker.run()
        self.assertEqual(reader.update_screen.call_count, 2)
        self.assertEqual({Path(r.image_path).resolve() for r in bound.added}, {self.default})

    def test_explicit_manual_selection_and_persisted_reference(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound, prompt=True)
        def choose(plan):
            self.assertTrue(worker.approve_selection(plan, [self.legacy]))
        worker.selection_required.connect(choose, Qt.DirectConnection)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 3)
        self.assertIn(self.legacy, {Path(r.image_path).resolve() for r in bound.added})
        # A manually approved old image is now explicitly linked.
        self.assertIn(self.legacy, {e.path for e in self.plan(bound).automatic})
        with closing(sqlite3.connect(str(self.accounts.paths(self.b.id).score_db))) as other:
            self.assertEqual(other.execute("SELECT COUNT(*) FROM personal_results").fetchone()[0], 3)

    def test_manual_foreign_explicit_consent_creates_conflict_not_automatic(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound, prompt=True)
        worker.selection_required.connect(
            lambda plan: worker.approve_selection(plan, [self.b_image]), Qt.DirectConnection)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 3)
        self.assertEqual(next(e.reason for e in self.plan(bound).entries if e.path == self.b_image),
                         "multiple_stores")

    def test_new_or_replaced_file_after_confirmation_is_not_imported(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound, prompt=True)
        def choose(plan):
            self.image("new external.png", 9)
            self.image(self.legacy.name, 10)
            self.assertTrue(worker.approve_selection(plan, [self.legacy]))
        worker.selection_required.connect(choose, Qt.DirectConnection)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 2)
        self.assertNotIn(self.legacy, {Path(r.image_path).resolve() for r in bound.added})

    def test_db_ownership_changed_during_confirmation_is_not_imported(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound, prompt=True)
        def choose(plan):
            self.seed(self.b.id, self.default, self.legacy)
            self.assertTrue(worker.approve_selection(plan, [self.legacy]))
        worker.selection_required.connect(choose, Qt.DirectConnection)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 1)
        self.assertEqual({Path(r.image_path).resolve() for r in bound.added}, {self.a_image})

    def test_wrong_db_binding_or_changed_registry_rejected(self):
        bound = self.bound(self.a.id)
        self.accounts.select(self.b.id)
        self.accounts.save()
        with self.assertRaises(AccountError):
            ImageImportScope.for_database(bound)
        worker, reader = self.worker(bound)
        worker.run()
        self.assertEqual(reader.update_screen.call_count, 0)

    def test_cancellation_unblocks_waiting_worker(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound, prompt=True)
        waiting = threading.Event()
        worker.selection_required.connect(lambda plan: waiting.set(), Qt.DirectConnection)
        worker.start()
        try:
            self.assertTrue(waiting.wait(5))
            worker.cancel()
            self.assertTrue(worker.wait(5000))
        finally:
            worker.cancel()
            worker.wait(5000)
        self.assertEqual(reader.update_screen.call_count, 0)
        self.assertEqual(bound.added, [])

    def test_cancel_before_scan_does_not_inspect_or_import(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound, prompt=True)
        worker.cancel()
        with patch("src.config_dialog.scan_image_import") as scan:
            worker.run()
        scan.assert_not_called()
        self.assertEqual(reader.update_screen.call_count, 0)

    def test_no_prompt_revalidates_original_ownership(self):
        bound = self.bound(DEFAULT_ID)
        worker, reader = self.worker(bound)
        scans = 0
        def race(scope, folder, **kwargs):
            nonlocal scans
            scans += 1
            result = scan_image_import(scope, folder, **kwargs)
            if scans == 1:
                self.seed(self.b.id, self.default)
            return result
        with patch("src.config_dialog.scan_image_import", side_effect=race):
            worker.run()
        self.assertEqual(scans, 2)
        self.assertEqual({Path(r.image_path).resolve() for r in bound.added},
                         {self.a_image})
        self.assertEqual(reader.update_screen.call_count, 1)

    def test_selection_slot_exception_and_failed_approval_wake_worker(self):
        bound = self.bound(DEFAULT_ID)
        plan = self.plan(bound)
        worker = Mock()
        worker._cancelled = False
        dialog = SimpleNamespace(sender=lambda: worker, _img_worker=worker,
                                 config=SimpleNamespace(language="ja"))
        with patch("src.config_dialog._ImageImportSelectionDialog", side_effect=RuntimeError("synthetic")):
            ConfigDialog._on_img_import_selection(dialog, plan)
        worker.cancel.assert_called_once()
        worker.reset_mock()
        fake_ui = Mock()
        fake_ui.exec.return_value = QDialog.Accepted
        fake_ui.selected_paths.return_value = (self.legacy,)
        worker.approve_selection.return_value = False
        with patch("src.config_dialog._ImageImportSelectionDialog", return_value=fake_ui):
            ConfigDialog._on_img_import_selection(dialog, plan)
        worker.cancel.assert_called_once()

    def test_dialog_default_and_explicit_selection(self):
        plan = self.plan(self.bound(DEFAULT_ID))
        dialog = _ImageImportSelectionDialog(plan, True)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.selected_paths(), ())
        dialog._select_legacy()
        self.assertIn(self.legacy, dialog.selected_paths())
        self.assertNotIn(self.b_image, dialog.selected_paths())
        item = next(item for e, item in dialog._items if e.path == self.b_image)
        item.setCheckState(Qt.Checked)
        with patch("src.config_dialog.QMessageBox.question", return_value=QMessageBox.No):
            dialog._confirm()
        self.assertNotEqual(dialog.result(), QDialog.Accepted)
        with patch("src.config_dialog.QMessageBox.question", return_value=QMessageBox.Yes):
            dialog._confirm()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertIn(self.b_image, dialog.selected_paths())

    def test_dialog_zero_selection_asks_no_foreign_confirmation(self):
        plan = self.plan(self.bound(DEFAULT_ID))
        dialog = _ImageImportSelectionDialog(plan, False)
        self.addCleanup(dialog.deleteLater)
        with patch("src.config_dialog.QMessageBox.question") as question:
            dialog._confirm()
        question.assert_not_called()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(dialog.selected_paths(), ())


if __name__ == "__main__":
    unittest.main()
