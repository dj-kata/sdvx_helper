"""Real SQLite failed-COMMIT recovery and batch transaction separation."""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from misc import test_result_capture_identity as capture
from src.classes import clear_lamp, detect_mode as Mode, difficulty
from src.result import OneResult


def result(title, timestamp):
    return OneResult(title, difficulty.maximum, clear_lamp.clear, score=9000000,
                     exscore=123, level=18, timestamp=timestamp, detect_mode=Mode.result)


class AccountSQLiteWriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture.ResultCaptureIdentityTests.setUpClass()

    def start(self):
        h = capture.ResultCaptureIdentityTests()
        self.addCleanup(h.doCleanups)
        h.start(api_on=False)
        h.app._account_unfinished = False
        h.app._account_busy.return_value = False
        h.db.db.execute("PRAGMA busy_timeout = 0")
        self.assertEqual(h.db.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        return h

    def test_real_commit_lock_cannot_duplicate_on_same_result_retry(self):
        h = self.start()
        self.assertTrue(h.db.add(result("Previously saved", 1)))
        h.tick(Mode.play)
        h.result("Chart A")
        # In rollback-journal mode an open reader permits INSERT (RESERVED)
        # but prevents COMMIT from promoting the writer lock to EXCLUSIVE.
        with closing(sqlite3.connect(h.db.db.db_path, timeout=0)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            h.app.main_loop()
            self.assertTrue(h.logger.error.called)
            self.assertIn("database is locked", str(h.logger.error.call_args))
            h.logger.error.reset_mock()
            self.assertFalse(h.app._result_registered)
            self.assertEqual(len(h.db.results), 1)
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            visible_to_writer_after_failure = len(h.rows())
            reader.rollback()
        h.result("Chart A")
        # The retry should register precisely one new row, not commit the
        # first failed attempt and the retry together.
        self.assertEqual(len(h.rows()), 2)
        self.assertEqual(visible_to_writer_after_failure, 1)
        self.assertEqual(len(h.db.results), 2)
        h.tick(Mode.select)
        self.assertFalse(h.app._account_unfinished)
        self.assertTrue(h.window._can_change_account(h.app))

    def test_row_id_lookup_failure_rolls_back_before_commit(self):
        h = self.start()
        self.assertTrue(h.db.add(result("Previously saved", 1)))
        original_execute = h.db.db.execute
        def broken_lookup(sql, params=()):
            if sql == "SELECT last_insert_rowid()":
                raise sqlite3.OperationalError("synthetic row id lookup failure")
            return original_execute(sql, params)
        with patch.object(h.db.db, "execute", side_effect=broken_lookup):
            with self.assertRaises(sqlite3.OperationalError):
                h.db.add(result("Failed row", 2))
        with closing(sqlite3.connect(h.db.db.db_path)) as reader:
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
        self.assertEqual(len(h.rows()), 1)
        self.assertEqual(len(h.db.results), 1)
        self.assertTrue(h.db.add(result("Failed row", 2)))
        self.assertEqual(len(h.rows()), 2)

    def test_batch_failure_keeps_previous_uncommitted_rows_for_caller(self):
        h = self.start()
        self.assertTrue(h.db.add(result("Batch row", 1), commit=False))
        with patch.object(h.db.db, "insert_personal_result",
                          side_effect=sqlite3.OperationalError("synthetic insert failure")):
            with self.assertRaises(sqlite3.OperationalError):
                h.db.add(result("Failed batch row", 2), commit=False)
        # Batch commit=False ownership stays with the caller.
        self.assertEqual(len(h.rows()), 1)
        with closing(sqlite3.connect(h.db.db.db_path)) as reader:
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 0)
            h.db.commit()
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)

    def test_immediate_add_must_not_take_ownership_of_existing_batch(self):
        h = self.start()
        self.assertTrue(h.db.add(result("Previously saved", 1)))
        staged = result("Batch row", 2)
        self.assertTrue(h.db.add(staged, commit=False))
        with closing(sqlite3.connect(h.db.db.db_path, timeout=0)) as reader:
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                h.db.add(result("Immediate row", 3))
            self.assertEqual(len(h.rows()), 2)
            self.assertEqual(len(h.db.results), 2)
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 1)
            h.db.commit()
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 2)
            self.assertTrue(h.db.add(result("Immediate row", 3)))
            self.assertEqual(reader.execute("SELECT count(*) FROM personal_results").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
