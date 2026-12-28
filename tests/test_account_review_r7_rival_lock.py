"""Rival cache is a separate owner, but legacy default shares the SQLite file."""
import bz2
from contextlib import closing
from pathlib import Path
import pickle
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shiboken6 import delete as delete_qobject

from misc import test_result_capture_identity as capture
from src.classes import clear_lamp, detect_mode as Mode
from src.rival_data import RivalData, RivalManager, RivalScoreEntry
from test_multi_account_sqlite_write import result


class RivalConnectionRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the same dynamically loaded Qt MainWindow class if earlier
        # review fixtures loaded it. Re-executing a Qt subclass module can
        # leave transient metaobjects alive during later QApplication tests.
        if not hasattr(capture.ResultCaptureIdentityTests, "window"):
            capture.ResultCaptureIdentityTests.setUpClass()

    def start(self):
        h = capture.ResultCaptureIdentityTests()
        self.addCleanup(h.doCleanups)
        h.start(api_on=False)
        h.app._account_unfinished = False
        h.app._account_config_dialog = None
        h.app.score_viewer = None
        h.tick(Mode.select)
        self.assertTrue(h.db.add(result("Personal existing", 1)))
        h.db.db.execute("PRAGMA busy_timeout=0")
        rival = RivalManager(db_path=h.db.db.db_path, legacy_cache_path=Path.cwd() / "legacy-rival.sdvxh")
        h.app.rival_manager = rival
        h.app._account_busy.side_effect = lambda: h.window._account_busy(h.app)
        # Explicitly destroy this owner-thread QObject after shutdown,
        # before its fixture and mocked MainWindow can be garbage-collected.
        self.addCleanup(delete_qobject, rival)
        self.addCleanup(rival.shutdown)
        rival.db.execute("PRAGMA busy_timeout=0")
        self.assertEqual(rival.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        rival.db.upsert_rival_score("Old", "Song", "EXH", 9000000, clear_lamp.clear.value, 100)
        rival.db.commit()
        return h, rival

    @staticmethod
    def operation(rival, kind):
        data = RivalData("New")
        entry = RivalScoreEntry()
        entry.lamp = clear_lamp.clear
        entry.score = 9500000
        data.scores[("Song", "EXH")] = entry
        if kind == "prune":
            rival._configured_csv_names = set()
            return rival._delete_stale_cache_rows
        if kind == "delete":
            return lambda: rival.delete_cached_rival("Old")
        if kind == "save":
            rival.rivals = [data]
            return rival._save_cache
        with bz2.BZ2File(rival._legacy_cache_path, "wb") as stream:
            pickle.dump([data], stream)
        return rival._migrate_from_bz2pkl

    def check_real_lock(self, kind):
        h, rival = self.start()
        operation = self.operation(rival, kind)
        events = []
        sql, commit = rival.db.execute, rival.db.commit
        def observe_sql(statement, params=()):
            ret = sql(statement, params)
            if statement.lstrip().startswith(("DELETE", "INSERT", "UPDATE")):
                events.append("sql_ok")
            return ret
        def observe_commit():
            try:
                commit()
            except sqlite3.OperationalError as error:
                events.append(("commit_failed", str(error)))
                raise
            events.append("commit_ok")
        with closing(sqlite3.connect(rival.db.db_path, timeout=0)) as reader:
            reader.execute("BEGIN")
            initial = reader.execute("SELECT rival_name,score FROM rival_scores").fetchall()
            with patch.object(rival.db, "execute", side_effect=observe_sql), patch.object(
                    rival.db, "commit", side_effect=observe_commit):
                operation()
            self.assertIn("sql_ok", events)
            self.assertEqual(events[-1], ("commit_failed", "database is locked"))
            self.assertFalse(rival.db.in_transaction)
            self.assertEqual(reader.execute("SELECT rival_name,score FROM rival_scores").fetchall(), initial)
            reader.rollback()
        with closing(sqlite3.connect(rival.db.db_path, timeout=0)) as external:
            self.assertEqual(external.execute("SELECT rival_name,score FROM rival_scores").fetchall(), initial)
        self.assertTrue(h.db.add(result("Personal after rival rollback", 2)))
        self.assertTrue(h.window._can_change_account(h.app))

    def test_real_commit_lock_prune(self):
        self.check_real_lock("prune")

    def test_real_commit_lock_delete(self):
        self.check_real_lock("delete")

    def test_real_commit_lock_save(self):
        self.check_real_lock("save")

    def test_real_commit_lock_migration(self):
        self.check_real_lock("migration")

    def test_rival_rollback_failure_poison_blocks_cache_and_account_switch(self):
        for silent in (False, True):
            with self.subTest(silent=silent):
                h, rival = self.start()
                with patch.object(rival.db, "commit", side_effect=sqlite3.OperationalError("locked")), patch.object(
                        rival.db, "rollback", side_effect=None if silent else OSError("rollback failed"),
                        return_value=None):
                    rival.delete_cached_rival("Old")
                self.assertTrue(rival.storage_is_unsafe)
                self.assertTrue(rival.db.in_transaction)
                self.assertFalse(h.window._can_change_account(h.app))
                with patch.object(rival.db, "delete_rival") as delete:
                    rival.delete_cached_rival("Old")
                    delete.assert_not_called()
                rival.db.rollback()
                self.assertFalse(h.window._can_change_account(h.app))
                # Closing keeps the account switch veto even after releasing
                # this separate connection's pending transaction.
                self.assertFalse(rival.shutdown())

    def test_unowned_rival_transaction_not_taken_by_cache_write(self):
        h, rival = self.start()
        rival.db.execute("UPDATE rival_scores SET score=111")
        with patch.object(rival.db, "rollback", wraps=rival.db.rollback) as rollback:
            rival.delete_cached_rival("Old")
            rollback.assert_not_called()
        self.assertTrue(rival.db.in_transaction)
        self.assertFalse(h.window._can_change_account(h.app))
        rival.db.rollback()
        self.assertTrue(h.window._can_change_account(h.app))

    def test_recovery_notice_and_shared_store_result_gate(self):
        h, rival = self.start()
        notices = []
        rival.storage_recovery_failed.connect(lambda: notices.append(True))
        with patch.object(rival.db, "commit", side_effect=sqlite3.OperationalError("locked")), patch.object(
                rival.db, "rollback", side_effect=OSError("failed")):
            rival.delete_cached_rival("Old")
        self.assertEqual(notices, [True])
        h.app._account_paths = SimpleNamespace(score_db=Path("same.db"), rival_db=Path("same.db"))
        h.app.config.language = "en"
        h.app._rival_storage_blocks_results.side_effect = lambda: h.window._rival_storage_blocks_results(h.app)
        h.app._rival_recovery_message.side_effect = lambda: h.window._rival_recovery_message(h.app)
        self.assertTrue(h.window._rival_storage_blocks_results(h.app))
        h.window._on_rival_storage_recovery_failed(h.app)
        self.assertIn("Result writes stopped", h.app.statusBar.return_value.showMessage.call_args.args[0])
        with patch.object(h.app, "_sync_result_capture_input") as called:
            h.app.main_loop()
            called.assert_not_called()
        h.app._account_paths.rival_db = Path("distinct.db")
        self.assertFalse(h.window._rival_storage_blocks_results(h.app))
        h.window._on_rival_storage_recovery_failed(h.app)
        self.assertIn("Restart before switching", h.app.statusBar.return_value.showMessage.call_args.args[0])
        # A distinct healthy personal store must not be disabled by the rival cache.
        with patch.object(h.app, "_sync_result_capture_input", side_effect=RuntimeError("stop test")) as called:
            h.app.main_loop()
            called.assert_called_once_with()
        rival.db.rollback()

    def test_other_qt_thread_cannot_start_rival_cache_sql(self):
        h, rival = self.start()
        rival._configured_csv_names = set()
        results = []
        with patch.object(rival.db, "execute", wraps=rival.db.execute) as sql:
            worker = threading.Thread(target=lambda: results.append(rival._delete_stale_cache_rows()))
            worker.start()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results, [False])
            sql.assert_not_called()
        self.assertFalse(rival.db.in_transaction)
