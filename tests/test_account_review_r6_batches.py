"""R6 explicit and legacy batch ownership, rollback and fail-closed tests."""
from contextlib import closing
import sqlite3
import threading
import unittest
from unittest.mock import patch

from misc import test_result_capture_identity as capture
from src.classes import detect_mode as Mode
from src.result_database import BatchRecoveryError
from test_multi_account_sqlite_write import result


class BatchRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture.ResultCaptureIdentityTests.setUpClass()

    def start(self):
        h = capture.ResultCaptureIdentityTests()
        self.addCleanup(h.doCleanups)
        h.start(api_on=False)
        h.app._account_unfinished = False
        h.app._account_busy.return_value = False
        h.tick(Mode.select)
        self.assertTrue(h.window._can_change_account(h.app))
        h.db.db.execute("PRAGMA busy_timeout = 0")
        self.assertTrue(h.db.add(result("Durable", 1)))
        return h

    def count(self, db):
        with closing(sqlite3.connect(db.db.db_path)) as reader:
            return reader.execute("SELECT count(*) FROM personal_results").fetchone()[0]

    def test_foreign_thread_cannot_finish_or_modify_owned_transaction(self):
        h = self.start()
        db = h.db
        first = db.results[0]
        self.assertTrue(db.add(result("Staged", 2), commit=False))
        calls = []
        actions = [db.save, db.commit,
                   lambda: db.add(result("Foreign", 3)),
                   lambda: db.add(result("Foreign batch", 4), commit=False),
                   lambda: db.import_score_bests([result("Foreign CSV", 5)]),
                   db.load,
                   lambda: db.delete(first),
                   lambda: db.update_result_image_path(first, "foreign.png")]
        def worker():
            for action in actions:
                try:
                    calls.append(action())
                except sqlite3.OperationalError:
                    calls.append("rejected")
            with self.assertRaises(sqlite3.OperationalError):
                with db.result_batch():
                    self.fail("Foreign transaction acquired")
        t = threading.Thread(target=worker)
        t.start()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(calls, ["rejected"] * 6 + [False, False])
        self.assertIsNone(first.image_path)
        self.assertTrue(db.db.in_transaction)
        self.assertEqual(self.count(db), 1)
        self.assertEqual(len(db.results), 2)
        self.assertFalse(h.window._can_change_account(h.app))
        db.commit()
        self.assertEqual(self.count(db), 2)
        self.assertFalse(db.storage_is_busy)
        self.assertTrue(h.window._can_change_account(h.app))

    def test_explicit_commit_failure_restores_durable_indexes_bests_vf(self):
        h = self.start()
        db = h.db
        vf = db.get_total_vf()
        bests = db.get_all_best_results(include_unlisted=True)
        with closing(sqlite3.connect(db.db.db_path, timeout=0)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                with db.result_batch():
                    self.assertTrue(db.add(result("Staged A", 2), commit=False))
                    self.assertTrue(db.add(result("Staged B", 3), commit=False))
                    self.assertEqual(len(db.results), 3)
                    self.assertEqual(len(h.rows()), 3)
                    self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            reader.rollback()
        self.assertFalse(db.db.in_transaction)
        self.assertFalse(db.storage_is_busy)
        self.assertFalse(db.storage_is_unsafe)
        self.assertEqual(self.count(db), 1)
        self.assertEqual(len(db.results), 1)
        self.assertEqual(len(db._results_by_chart), 1)
        self.assertEqual(db.get_total_vf(), vf)
        self.assertEqual(set(db.get_all_best_results(include_unlisted=True)), set(bests))
        self.assertTrue(db.add(result("After error", 4)))
        self.assertEqual(self.count(db), 2)
        self.assertTrue(h.window._can_change_account(h.app))

    def test_partial_insert_error_cannot_be_swallowed_and_committed(self):
        h = self.start()
        db = h.db
        execute = db.db.execute
        def failed_lookup(sql, params=()):
            if sql == "SELECT last_insert_rowid()":
                raise sqlite3.OperationalError("row ID unavailable")
            return execute(sql, params)
        with self.assertRaises(sqlite3.OperationalError):
            with db.result_batch():
                self.assertTrue(db.add(result("First", 2), commit=False))
                with patch.object(db.db, "execute", side_effect=failed_lookup):
                    try:
                        db.add(result("Second", 3), commit=False)
                    except sqlite3.OperationalError:
                        pass
                    self.assertTrue(db.db.in_transaction)
        self.assertEqual(self.count(db), 1)
        self.assertEqual(len(db.results), 1)
        self.assertFalse(db.storage_is_busy)
        self.assertTrue(db.add(result("After error", 4)))

    def assert_recovery_failure(self, method):
        h = self.start()
        db = h.db
        with patch.object(db.db, method, side_effect=OSError("injected recovery failure")):
            with self.assertRaises(BatchRecoveryError):
                with db.result_batch():
                    self.assertTrue(db.add(result("Uncommitted", 2), commit=False))
                    raise sqlite3.OperationalError("body failure")
        self.assertTrue(db.storage_is_unsafe)
        self.assertFalse(h.window._can_change_account(h.app))
        self.assertFalse(db.delete(db.results[0]))
        self.assertFalse(db.update_result_image_path(db.results[0], "ignored"))
        for action in (db.save, db.commit, db.load,
                       lambda: db.add(result("blocked", 3)),
                       lambda: db.import_score_bests([result("blocked", 4)])):
            with self.assertRaises(BatchRecoveryError):
                action()

    def test_rollback_failure_vetoes_all_writes_and_switch(self):
        self.assert_recovery_failure("rollback")

    def test_reconstruction_failure_vetoes_all_writes_and_switch(self):
        self.assert_recovery_failure("get_all_personal_results")

    def test_explicit_batch_does_not_take_over_unowned_sqlite_work(self):
        h = self.start()
        db = h.db
        db.db.execute("UPDATE personal_results SET score=1")
        self.assertTrue(db.db.in_transaction)
        for fn in (db.save, db.commit, db.load, lambda: db.import_score_bests([])):
            with self.assertRaises(sqlite3.OperationalError):
                fn()
        with self.assertRaises(sqlite3.OperationalError):
            with db.result_batch():
                self.fail("Unowned transaction was taken")
        self.assertTrue(db.db.in_transaction)
        db.db.rollback()
        self.assertEqual(db.db.get_all_personal_results()[0]["score"], 9000000)

    def test_cancelled_batch_commits_only_processed_rows(self):
        h = self.start()
        db = h.db
        with db.result_batch():
            for i, name in enumerate(("Completed", "Cancelled", "Not processed"), 2):
                if name == "Cancelled":
                    break
                db.add(result(name, i), commit=False)
        self.assertEqual(self.count(db), 2)
        self.assertFalse(db.storage_is_busy)
        self.assertTrue(db.add(result("Normal play", 5)))


if __name__ == "__main__":
    unittest.main()
