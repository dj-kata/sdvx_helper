"""R8: a poisoned rival connection to the same file vetoes every personal write."""
from contextlib import closing
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from shiboken6 import delete as delete_qobject
from PySide6.QtWidgets import QMessageBox, QFileDialog

from misc import test_result_capture_identity as capture
from src.classes import clear_lamp, detect_mode as Mode, difficulty
from src.result_database import BatchRecoveryError
from src.rival_data import RivalManager
from src.score_viewer import ScoreViewer
from test_multi_account_sqlite_write import result
import test_account_import_transactions as worker_tests


class SharedRivalPoisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(capture.ResultCaptureIdentityTests, "window"):
            capture.ResultCaptureIdentityTests.setUpClass()

    def start(self, *, distinct=False, poison=True):
        h = capture.ResultCaptureIdentityTests()
        self.addCleanup(h.doCleanups)
        h.start(api_on=False)
        h.app._account_unfinished = False
        h.app._account_config_dialog = None
        h.app.score_viewer = None
        h.tick(Mode.select)
        self.assertTrue(h.db.add(result("Durable", 1)))
        path = Path(h.db.db.db_path).resolve()
        rival = RivalManager(db_path=path.with_name("rival-independent.db") if distinct else path)
        self.addCleanup(delete_qobject, rival)
        self.addCleanup(rival.shutdown)
        h.db.rival_manager = rival
        h.app.rival_manager = rival
        h.app._account_paths = SimpleNamespace(score_db=path, rival_db=Path(rival.db.db_path))
        h.app.config.language = "en"
        h.app._account_busy.side_effect = lambda: h.window._account_busy(h.app)
        h.app._rival_storage_blocks_results.side_effect = lambda: h.window._rival_storage_blocks_results(h.app)
        h.app._rival_recovery_message.side_effect = lambda: h.window._rival_recovery_message(h.app)
        rival._storage_unsafe = poison
        # No OS/SQLite lock: only the deliberately retained poison flag.
        self.assertFalse(rival.db.in_transaction)
        return h, rival

    def assert_unchanged(self, h):
        self.assertEqual([r.title for r in h.db.results], ["Durable"])
        with closing(sqlite3.connect(h.db.db.db_path)) as external:
            self.assertEqual(external.execute("SELECT title,image_path FROM personal_results").fetchall(),
                             [("Durable", None)])
        self.assertFalse(h.db.storage_is_busy)

    def test_shared_direct_add_csv_and_idle_writes_rejected(self):
        h, _ = self.start()
        db = h.db
        with patch.object(db.db, "insert_personal_result", wraps=db.db.insert_personal_result) as insert, \
             patch.object(db.db, "commit", wraps=db.db.commit) as commit:
            for name, action in (
                ("add", lambda: db.add(result("Blocked", 2))),
                ("csv", lambda: db.import_score_bests([result("Blocked", 2)])),
                ("save", db.save),
                ("commit", db.commit),
                ("load", db.load),
            ):
                with self.subTest(name=name), self.assertRaises(BatchRecoveryError):
                    action()
            insert.assert_not_called()
            commit.assert_not_called()
        self.assertTrue(db.storage_is_unsafe)
        self.assert_unchanged(h)

    def test_shared_delete_and_update_rejected_before_sql(self):
        h, _ = self.start()
        db = h.db
        with patch.object(db.db, "delete_personal_result", wraps=db.db.delete_personal_result) as delete, \
             patch.object(db.db, "update_personal_result_image_path", wraps=db.db.update_personal_result_image_path) as update:
            self.assertFalse(db.update_result_image_path(db.results[0], "blocked.png"))
            self.assertFalse(db.delete(db.results[0]))
            delete.assert_not_called()
            update.assert_not_called()
        self.assert_unchanged(h)

    def test_actual_f7_rejected(self):
        h, _ = self.start()
        db = h.db
        h.app.current_mode = Mode.select
        h.reader.select_held = False
        h.reader.read_from_select.return_value = {"title": "New", "difficulty": difficulty.maximum,
                                                "score": 9500000, "exscore": 123, "lamp": clear_lamp.clear}
        h.app._register_select_score.side_effect = lambda *args: h.window._register_select_score(h.app, *args)
        h.window.register_select_score_from_hotkey(h.app)
        h.app._after_select_score_registered.assert_not_called()
        self.assertIn("restart", h.app.statusBar.return_value.showMessage.call_args.args[0].lower())
        self.assert_unchanged(h)

    def test_actual_viewer_add_rejected(self):
        h, _ = self.start()
        db = h.db
        viewer = Mock(result_database=db, _edit_data={}, _selected_title=None)
        viewer._edit_mode_cb.isChecked.return_value = False
        with patch.object(QMessageBox, "critical") as critical:
            self.assertFalse(ScoreViewer._do_register(viewer, "Viewer", difficulty.maximum, 9300000, 100, clear_lamp.clear))
            critical.assert_called_once()
        viewer._refresh_song_row.assert_not_called()
        self.assert_unchanged(h)

    def test_actual_viewer_delete_rejected(self):
        h, _ = self.start()
        viewer = Mock(result_database=h.db, _selected_title=None)
        with patch.object(QMessageBox, "critical") as critical, patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            viewer._hist_table.selectedItems.return_value = [object()]
            viewer._hist_table.item.return_value.data.return_value = h.db.results[0]
            ScoreViewer._delete_play(viewer)
            critical.assert_called_once()
        viewer._refresh_song_row.assert_not_called()
        self.assert_unchanged(h)

    def test_actual_csv_action_rejected(self):
        h, _ = self.start()
        h.app.song_database.convert_v1_title.side_effect = lambda title: title
        with patch.object(QFileDialog, "getOpenFileName", return_value=("synthetic.csv", "")), \
             patch.dict(h.globals, read_score_csv=Mock(return_value=([result("CSV", 2)], 0, False))), \
             patch.object(QMessageBox, "warning") as warning, patch.object(QMessageBox, "information") as info:
            h.window.import_score_csv(h.app)
            warning.assert_called_once()
            info.assert_not_called()
        h.app._on_any_data_imported.assert_not_called()
        self.assert_unchanged(h)

    def test_poison_at_last_row_aborts_explicit_batch(self):
        h, rival = self.start(poison=False)
        with self.assertRaises(BatchRecoveryError), h.db.result_batch():
            self.assertTrue(h.db.add(result("Staged", 2), commit=False))
            rival._storage_unsafe = True
        self.assert_unchanged(h)

    def test_poison_at_implicit_commit_aborts_only_owner(self):
        h, rival = self.start(poison=False)
        db = h.db
        self.assertTrue(db.add(result("Staged", 2), commit=False))
        rival._storage_unsafe = True
        with patch.object(db.db, "rollback", wraps=db.db.rollback) as rollback:
            # Foreign calls must not roll back our batch.
            errors = []
            def foreign():
                try:
                    db.commit()
                except Exception as exc:
                    errors.append(exc)
            thread = threading.Thread(target=foreign)
            thread.start()
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(errors), 1)
            rollback.assert_not_called()
            with self.assertRaises(BatchRecoveryError):
                db.commit()
            rollback.assert_called_once()
        self.assert_unchanged(h)

    def test_distinct_poison_does_not_block_personal_mutations(self):
        h, _ = self.start(distinct=True)
        db = h.db
        self.assertFalse(db.storage_is_unsafe)
        self.assertTrue(db.add(result("New", 2)))
        self.assertTrue(db.update_result_image_path(db.results[0], "valid.png"))
        self.assertTrue(db.delete(db.results[-1]))
        self.assertEqual(db.import_score_bests([result("CSV", 3)]), 1)
        db.save()
        self.assertEqual(len(db.results), 2)
        self.assertFalse(h.window._can_change_account(h.app))

    def worker_case(self):
        case = worker_tests.WorkerBatchTest()
        worker_tests.WorkerBatchTest.setUpClass()
        self.addCleanup(case.doCleanups)
        case.setUp()
        rival = RivalManager(db_path=case.db.db.db_path)
        self.addCleanup(delete_qobject, rival)
        self.addCleanup(rival.shutdown)
        case.db.rival_manager = rival
        self.assertFalse(rival.db.in_transaction)
        return case, rival

    def check_worker(self, kind, *, mid=False):
        case, rival = self.worker_case()
        worker = case.worker(kind)
        finished, errors = case.observe(worker)
        rival._storage_unsafe = not mid
        inserts = []
        insert = case.db.db.insert_personal_result
        def poison_after_first(data):
            insert(data)
            inserts.append(data["score"])
            if mid:
                rival._storage_unsafe = True
                worker.cancel()  # final commit must recheck even on partial cancellation
        with patch.object(case.db.db, "insert_personal_result", side_effect=poison_after_first):
            worker.run()
        self.assertEqual(inserts, [9500000] if mid else [])
        self.assertEqual(finished, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("restart", errors[0].lower())
        self.assertFalse(case.db.storage_is_busy)
        self.assertEqual(case.snapshot(case.db), case.baseline)
        self.assertEqual(case.snapshot(case.other_db), case.other_baseline)

    def test_alllog_worker_preexisting_poison(self):
        self.check_worker("alllog")

    def test_image_worker_preexisting_poison(self):
        self.check_worker("image")

    def test_alllog_worker_mid_batch_poison_cancellation(self):
        self.check_worker("alllog", mid=True)

    def test_image_worker_mid_batch_poison_cancellation(self):
        self.check_worker("image", mid=True)

    def test_healthy_shared_batch_defers_rival_write_without_rollback(self):
        h, rival = self.start(poison=False)
        db = h.db
        db.db.execute("PRAGMA busy_timeout=0")
        rival.db.execute("PRAGMA busy_timeout=0")
        rival.db.upsert_rival_score("Old", "Song", "EXH", 9000000, clear_lamp.clear.value, 100)
        rival.db.commit()
        with db.result_batch():
            self.assertTrue(db.add(result("Staged", 2), commit=False))
            with patch.object(rival.db, "delete_rival", wraps=rival.db.delete_rival) as delete, \
                 patch.object(rival.db, "rollback", wraps=rival.db.rollback) as rollback:
                rival.delete_cached_rival("Old")
                delete.assert_not_called()
                rollback.assert_not_called()
            self.assertTrue(db.db.in_transaction)
            self.assertFalse(rival.storage_is_unsafe)
        self.assertEqual(rival.db.execute("SELECT COUNT(*) FROM rival_scores").fetchone()[0], 1)
        rival.delete_cached_rival("Old")
        self.assertEqual(rival.db.execute("SELECT COUNT(*) FROM rival_scores").fetchone()[0], 0)
        self.assertEqual(len(db.db.get_all_personal_results()), 2)

    def test_mid_implicit_add_and_foreign_rejection_do_not_strand_batch(self):
        h, rival = self.start(poison=False)
        db = h.db
        self.assertTrue(db.add(result("Staged", 2), commit=False))
        rival._storage_unsafe = True
        with patch.object(db.db, "rollback", wraps=db.db.rollback) as rollback:
            self.assertFalse(db.delete(db.results[0]))
            self.assertFalse(db.update_result_image_path(db.results[0], "blocked.png"))
            rollback.assert_not_called()
            with self.assertRaises(BatchRecoveryError):
                db.add(result("Blocked", 3), commit=False)
            rollback.assert_called_once()
        self.assert_unchanged(h)

    def test_poison_after_direct_sql_rolls_back_before_commit(self):
        h, rival = self.start(poison=False)
        db = h.db
        insert = db.db.insert_personal_result
        def write_then_poison(data):
            insert(data)
            rival._storage_unsafe = True
        with patch.object(db.db, "commit", wraps=db.db.commit) as commit, \
             patch.object(db.db, "insert_personal_result", side_effect=write_then_poison):
            with self.assertRaises(BatchRecoveryError):
                db.add(result("Uncommitted", 2))
            commit.assert_not_called()
        self.assert_unchanged(h)

    def test_distinct_poison_does_not_block_worker_imports(self):
        case, rival = self.worker_case()
        other = RivalManager(db_path=case.root / "separate-rivals.db")
        self.addCleanup(delete_qobject, other)
        self.addCleanup(other.shutdown)
        other._storage_unsafe = True
        case.other_db.rival_manager = other
        self.assertFalse(case.other_db.storage_is_unsafe)
        for kind in ("alllog", "image"):
            worker = case.worker(kind)
            # Worker path eligibility follows the independent active store.
            if kind == "image":
                # This worker uses a distinct explicit DB and external files.
                case.accounts.select(case.other.id)
                case.accounts.save()
            worker.result_database = case.other_db
            finished, errors = case.observe(worker)
            worker.run()
            self.assertEqual(errors, [])
            self.assertEqual(len(finished), 1)
            self.assertEqual(finished[0][0], 2)
        self.assertEqual(case.snapshot(case.db), case.baseline)

    def test_viewer_auto_rejected_without_repeated_modal_dialog(self):
        h, _ = self.start()
        viewer = Mock(result_database=h.db, _edit_data={})
        with patch.object(QMessageBox, "critical") as critical:
            for _ in range(3):
                ScoreViewer._try_auto_register(viewer)
            critical.assert_not_called()
        viewer._get_effective_title.assert_not_called()
        viewer._do_register.assert_not_called()
        self.assertIn("restart", viewer.statusBar.return_value.showMessage.call_args.args[0].lower())
        self.assert_unchanged(h)
