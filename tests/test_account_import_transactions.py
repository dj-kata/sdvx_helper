"""Real worker entrypoints with a SQLite reader preventing final COMMIT."""
from contextlib import closing, chdir
import os
from pathlib import Path
import pickle
import sqlite3
import tempfile
from types import SimpleNamespace, MethodType
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from src.accounts import Accounts, DEFAULT_ID
from src.classes import clear_lamp, detect_mode, difficulty
from src.config import Config
from src.config_dialog import AlllogImportWorker, ImageImportWorker, ConfigDialog
from src.result import OneResult
from src.result_database import ResultDatabase

MUSICLIST = Path("resources/musiclistv3.sdvxh").resolve()


class WorkerBatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.enterContext(patch("src.songinfo._MUSICLIST_V3_PATH", MUSICLIST))
        self.accounts = Accounts(self.root / "accounts.json")
        self.other = self.accounts.add("Independent")
        self.accounts.save()
        self.db = self.session(DEFAULT_ID)
        self.other_db = self.session(self.other.id)
        self.title = next(t for t, info in self.db.song_database._songs.items()
                          if info.get_level(difficulty.exhaust) == 17)
        self.assertTrue(self.db.add(self.result(9100000, 100)))
        self.assertTrue(self.other_db.add(self.result(9300000, 200)))
        self.db.db.execute("PRAGMA busy_timeout=0")
        self.assertEqual(self.db.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.baseline = self.snapshot(self.db)
        self.other_baseline = self.snapshot(self.other_db)

    def session(self, account_id):
        db = ResultDatabase(account_paths=self.accounts.paths(account_id), start_services=False)
        self.addCleanup(db.shutdown)
        return db

    def result(self, score, timestamp):
        return OneResult(self.title, difficulty.exhaust, clear_lamp.clear,
                         score=score, exscore=100, level=17,
                         timestamp=timestamp, detect_mode=detect_mode.result)

    def snapshot(self, db):
        return (
            [tuple(row) for row in db.db.get_all_personal_results()],
            [(r.title, r.score, r.timestamp) for r in db.results],
            [(r.title, r.score, r.timestamp) for r in db.search(title=self.title, diff=difficulty.exhaust)],
            db.get_best(title=self.title, diff=difficulty.exhaust),
            db.get_total_vf(),
            len(db.get_today_results(0)),
        )

    def worker(self, kind):
        if kind == "alllog":
            path = self.root / "alllog.pkl"
            with path.open("wb") as stream:
                pickle.dump([SimpleNamespace(title=self.title, difficulty="EXH", lamp="clear",
                             cur_score=score, cur_exscore=100,
                             date=f"2026-12-27 12:00:0{i}")
                             for i, score in enumerate((9500000, 9700000), 1)], stream)
            return AlllogImportWorker(str(path), self.db)
        folder = self.root / "external images"
        folder.mkdir(exist_ok=True)
        for i in (1, 2):
            file = folder / f"external {i}.png"
            Image.new("RGB", (1080, 1920), (i, i, i)).save(file)
            os.utime(file, (1700000000 + i, 1700000000 + i))
        reader = Mock()
        reader.detect_screen.return_value = detect_mode.result
        reader.read_from_result.side_effect = [
            {"title": self.title, "difficulty": difficulty.exhaust,
             "lamp": clear_lamp.clear, "score": score, "exscore": 100}
            for score in (9500000, 9700000)]
        worker = ImageImportWorker(str(folder), self.db, reader, prompt_for_unverified=True)
        worker.selection_required.connect(
            lambda plan: worker.approve_selection(plan, [e.path for e in plan.review]),
            Qt.ConnectionType.DirectConnection)
        return worker

    def observe(self, worker):
        finished, errors = [], []
        worker.finished.connect(lambda added, total: finished.append((added, total)))
        worker.error.connect(errors.append)
        return finished, errors

    def check_commit_failure(self, kind):
        worker = self.worker(kind)
        finished, errors = self.observe(worker)
        with closing(sqlite3.connect(self.db.db.db_path, timeout=0)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            inserted = []
            insert = self.db.db.insert_personal_result

            def successful_insert(data):
                insert(data)
                inserted.append(data["score"])

            with patch.object(self.db.db, "insert_personal_result", side_effect=successful_insert), \
                 patch.object(self.db.db, "commit", wraps=self.db.db.commit) as final_commit:
                worker.run()
            self.assertEqual(inserted, [9500000, 9700000])
            final_commit.assert_called_once_with()
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            self.assertEqual(finished, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("locked", errors[0])
            self.assertFalse(self.db.db.in_transaction)
            self.assertEqual(self.snapshot(self.db), self.baseline)
            self.assertEqual(self.snapshot(self.other_db), self.other_baseline)
            reader.rollback()
        # Normal subsequent result must not commit ghost rows.
        self.assertTrue(self.db.add(self.result(9400000, 300)))
        self.assertEqual(len(self.db.results), 2)
        saved = self.snapshot(self.db)
        self.db.shutdown()
        reopened = self.session(DEFAULT_ID)
        self.assertEqual(self.snapshot(reopened), saved)
        self.assertEqual(self.snapshot(self.other_db), self.other_baseline)
        reopened.shutdown()
        self.other_db.shutdown()
        # Reopen according to the actual persisted account selection, not
        # just an already-open independent connection.
        selection = Accounts(self.accounts.path)
        selection.select(self.other.id)
        selection.save()
        active = Accounts(self.accounts.path)
        self.assertEqual(active.active_id, self.other.id)
        switched = ResultDatabase(account_paths=active.paths(), start_services=False)
        self.addCleanup(switched.shutdown)
        self.assertEqual(self.snapshot(switched), self.other_baseline)

    def test_alllog_real_commit_failure(self):
        self.check_commit_failure("alllog")

    def test_image_real_commit_failure(self):
        self.check_commit_failure("image")

    def check_insert_failure(self, kind):
        worker = self.worker(kind)
        finished, errors = self.observe(worker)
        real_insert = self.db.db.insert_personal_result
        calls = 0

        def fail_second(data):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.OperationalError("synthetic second insert failure")
            return real_insert(data)

        with patch.object(self.db.db, "insert_personal_result", side_effect=fail_second):
            worker.run()
        self.assertEqual(calls, 2)
        self.assertEqual(finished, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("second insert failure", errors[0])
        self.assertFalse(self.db.db.in_transaction)
        self.assertEqual(self.snapshot(self.db), self.baseline)
        self.assertEqual(self.snapshot(self.other_db), self.other_baseline)

    def test_alllog_mid_batch_add_error_aborts_batch(self):
        self.check_insert_failure("alllog")

    def test_image_mid_batch_add_error_aborts_batch(self):
        self.check_insert_failure("image")

    def check_success_or_cancel(self, kind, cancel):
        worker = self.worker(kind)
        finished, errors = self.observe(worker)
        real_add = self.db.add

        def add_and_cancel(*args, **kwargs):
            result = real_add(*args, **kwargs)
            if cancel:
                worker.cancel()
            return result

        with patch.object(self.db, "add", side_effect=add_and_cancel):
            worker.run()
        self.assertEqual(errors, [])
        count = 1 if cancel else 2
        self.assertEqual(finished, [(count, 2)])
        self.assertFalse(self.db.db.in_transaction)
        self.assertEqual(len(self.db.results), count + 1)
        self.assertEqual([r.score for r in self.db.results], [9100000, 9500000, 9700000][:count + 1])
        self.assertEqual(len(self.db.db.get_all_personal_results()), count + 1)
        self.assertEqual(self.snapshot(self.other_db), self.other_baseline)
        saved = self.snapshot(self.db)
        self.db.shutdown()
        reopened = self.session(DEFAULT_ID)
        self.assertEqual(self.snapshot(reopened), saved)

    def test_alllog_success(self):
        self.check_success_or_cancel("alllog", False)

    def test_alllog_cancel_commits_partial(self):
        self.check_success_or_cancel("alllog", True)

    def test_image_success(self):
        self.check_success_or_cancel("image", False)

    def test_image_cancel_commits_partial(self):
        self.check_success_or_cancel("image", True)

    def test_alllog_invalid_row_still_skipped(self):
        worker = self.worker("alllog")
        p = Path(worker.pkl_path)
        with p.open("rb") as stream:
            rows = pickle.load(stream)
        rows[1].cur_score = "not an integer"
        with p.open("wb") as stream:
            pickle.dump(rows, stream)
        finished, errors = self.observe(worker)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(finished, [(1, 2)])
        self.assertEqual([r.score for r in self.db.results], [9100000, 9500000])

    def test_image_unknown_badge_does_not_create_a_chart(self):
        worker = self.worker("image")
        worker.screen_reader.read_from_result.side_effect = [
            dict(title=self.title, difficulty=None, lamp=clear_lamp.clear, score=9800000),
            dict(title=None, difficulty=None, lamp=clear_lamp.clear, score=9900000)]
        finished, errors = self.observe(worker)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(finished, [(0, 2)])
        self.assertEqual(self.snapshot(self.db), self.baseline)

    def test_image_ocr_error_still_skipped(self):
        worker = self.worker("image")
        worker.screen_reader.read_from_result.side_effect = [
            ValueError("synthetic bad OCR"), {
                "title": self.title, "difficulty": difficulty.exhaust,
                "lamp": clear_lamp.clear, "score": 9700000, "exscore": 100,
            }]
        finished, errors = self.observe(worker)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(finished, [(1, 2)])
        self.assertEqual([r.score for r in self.db.results], [9100000, 9700000])


    def test_import_errors_refresh_only_safe_db_and_modal_on_poison(self):
        config = Config(str(self.root / "config.json"))
        config.language = "en"
        for unsafe, busy in ((False, False), (False, True), (True, False), (True, True)):
            dialog = SimpleNamespace(
                config=config, result_database=SimpleNamespace(storage_is_unsafe=unsafe,
                                                                storage_is_busy=busy),
                import_finished=Mock(), _release_worker=Mock(),
                _alllog_cancel_btn=Mock(), _alllog_progress=Mock(), _alllog_status_label=Mock(),
                _img_cancel_btn=Mock(), _img_progress=Mock(), _img_status_label=Mock(),
            )
            dialog._report_import_failure = MethodType(ConfigDialog._report_import_failure, dialog)
            for method in (ConfigDialog._on_alllog_error, ConfigDialog._on_img_import_error):
                with self.subTest(unsafe=unsafe, busy=busy, method=method.__name__), patch.object(
                        QMessageBox, "critical") as modal:
                    dialog.import_finished.reset_mock()
                    method(dialog, "synthetic database failure")
                    modal.assert_called_once()
                    message = modal.call_args.args[2]
                    self.assertIn("synthetic database failure", message)
                    if unsafe:
                        self.assertIn("restarted", message)
                        dialog.import_finished.emit.assert_not_called()
                    elif busy:
                        self.assertIn("in progress", message)
                        dialog.import_finished.emit.assert_not_called()
                    else:
                        dialog.import_finished.emit.assert_called_once_with()

    def test_cross_job_starts_and_poisoned_manual_portal_blocked(self):
        config = Config(str(self.root / "config.json"))
        config.language = "en"
        methods = {
            "_alllog_worker": ConfigDialog._on_alllog_import,
            "_img_worker": ConfigDialog._on_result_images_import,
            "_portal_upload_worker": ConfigDialog._on_portal_upload_all,
        }
        for active in (*methods, None):
            for poison, busy in ((False, False), (False, True), (True, False)):
                if active is None and not (poison or busy):
                    continue
                dialog = SimpleNamespace(
                    **{name: object() if name == active else None for name in methods},
                    config=config, result_database=SimpleNamespace(storage_is_unsafe=poison,
                                                                    storage_is_busy=busy),
                    portal_manager=Mock(), ui=Mock(),
                    _WORKER_BUTTONS=ConfigDialog._WORKER_BUTTONS,
                )
                dialog.has_active_workers = MethodType(ConfigDialog.has_active_workers, dialog)
                dialog._can_start_data_job = MethodType(ConfigDialog._can_start_data_job, dialog)
                for target, method in methods.items():
                    with self.subTest(active=active, target=target, poison=poison, busy=busy), patch.object(
                            QMessageBox, "warning") as warning, patch(
                            "src.config_dialog.AlllogImportWorker") as alllog, patch(
                            "src.config_dialog.ImageImportWorker") as image, patch(
                            "src.config_dialog._PortalUploadAllWorker") as portal:
                        method(dialog)
                        alllog.assert_not_called()
                        image.assert_not_called()
                        portal.assert_not_called()
                        dialog.portal_manager.update_token.assert_not_called()
                        if target != active:
                            warning.assert_called_once()


if __name__ == "__main__":
    unittest.main()
