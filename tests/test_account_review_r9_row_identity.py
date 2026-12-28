"""R9: stale row handles must never target a reused SQLite ID."""
from contextlib import closing
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from misc import test_result_capture_identity as capture
from src.accounts import Accounts
from src.result_database import ResultDatabase
from test_multi_account_sqlite_write import result


class RowIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(capture.ResultCaptureIdentityTests, "window"):
            capture.ResultCaptureIdentityTests.setUpClass()

    def start(self):
        h = capture.ResultCaptureIdentityTests()
        self.addCleanup(h.doCleanups)
        h.start(api_on=False)
        self.assertTrue(h.db.add(result("Durable", 1)))
        return h.db

    def stale_handle(self, db, *, identical=False):
        stale = result("Staged", 2)
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with db.result_batch():
                self.assertTrue(db.add(stale, commit=False))
                raise RuntimeError("abort")
        replacement = result("Staged" if identical else "Replacement", 2)
        self.assertTrue(db.add(replacement))
        # SQLite AUTOINCREMENT explicitly permits reuse of rolled-back IDs.
        self.assertEqual(stale.id, replacement.id)
        return stale, replacement

    def assert_rejected(self, db, stale, *, operation):
        rows = [tuple(r) for r in db.db.get_all_personal_results()]
        cache = [(r.id, r.title, r.image_path) for r in db.results]
        method = "delete_personal_result" if operation == "delete" else "update_personal_result_image_path"
        with patch.object(db.db, method, wraps=getattr(db.db, method)) as sql:
            if operation == "delete":
                success = db.delete(stale)
            else:
                success = db.update_result_image_path(stale, "wrong.png")
            self.assertFalse(success)
            sql.assert_not_called()
        self.assertEqual([tuple(r) for r in db.db.get_all_personal_results()], rows)
        self.assertEqual([(r.id, r.title, r.image_path) for r in db.results], cache)
        self.assertFalse(db.db.in_transaction)

    def test_rolled_back_id_reuse_delete(self):
        db = self.start()
        stale, replacement = self.stale_handle(db)
        self.assert_rejected(db, stale, operation="delete")
        self.assertTrue(db.delete(replacement))

    def test_identical_content_reused_id_update(self):
        db = self.start()
        stale, replacement = self.stale_handle(db, identical=True)
        self.assertEqual(stale, replacement)
        self.assert_rejected(db, stale, operation="update")
        self.assertTrue(db.update_result_image_path(replacement, "valid.png"))

    def test_failed_implicit_savepoint_reused_id_does_not_revoke_prior_rows(self):
        db = self.start()
        first = result("Earlier staged", 2)
        self.assertTrue(db.add(first, commit=False))
        stale = result("Failed staged", 3)
        with patch.object(db, "_add_to_result_index", side_effect=RuntimeError("cache fail")):
            with self.assertRaisesRegex(RuntimeError, "cache fail"):
                db.add(stale, commit=False)
        replacement = result("Failed staged", 3)
        self.assertTrue(db.add(replacement, commit=False))
        self.assertEqual(stale.id, replacement.id)
        db.commit()
        self.assert_rejected(db, stale, operation="delete")
        self.assert_rejected(db, stale, operation="update")
        self.assertTrue(db.delete(first))
        self.assertTrue(db.update_result_image_path(replacement, "valid.png"))

    def test_session_image_stale_id_is_not_relinked(self):
        db = self.start()
        stale, replacement = self.stale_handle(db, identical=True)
        db._session_images["stale"] = stale
        db._reload_result_cache()
        self.assertNotIn("stale", db._session_images)
        self.assertIsNone(replacement.session_image_id)

    def check_cross_store(self, *, same_file):
        db = self.start()
        old = db.results[0]
        accounts = Accounts(Path.cwd() / "accounts.json")
        account = accounts.add("Other account", share_with=accounts.active_id if same_file else None)
        accounts.save()
        other = ResultDatabase(account_paths=accounts.paths(account.id), start_services=False)
        if not same_file:
            self.assertTrue(other.add(result("Durable", 1)))
        self.addCleanup(other.shutdown)
        self.assertEqual(old.id, other.results[0].id)
        self.assertEqual(old, other.results[0])
        self.assert_rejected(other, old, operation="delete")
        self.assert_rejected(other, old, operation="update")
        self.assertTrue(other.update_result_image_path(other.results[0], "valid.png"))

    def test_different_account_store_same_id_and_content(self):
        self.check_cross_store(same_file=False)

    def test_different_session_same_store_same_id_and_content(self):
        self.check_cross_store(same_file=True)

    def test_committed_handle_survives_legitimate_cache_reconstruction(self):
        db = self.start()
        old = db.results[0]
        db.db.update_personal_result_image_path(old.id, "new path.png")
        db.db.commit()
        db._reload_result_cache()
        self.assertIsNot(db.results[0], old)
        self.assertTrue(db.update_result_image_path(old, "another.png"))
        self.assertEqual(db.results[0].image_path, "another.png")
        self.assertTrue(db.delete(old))

    def test_external_immutable_row_change_fails_closed(self):
        db = self.start()
        old = db.results[0]
        with closing(sqlite3.connect(db.db.db_path)) as external:
            external.execute("UPDATE personal_results SET score=? WHERE id=?", (9780000, old.id))
            external.commit()
        self.assert_rejected(db, old, operation="delete")
        self.assert_rejected(db, old, operation="update")
        db.load()
        self.assertTrue(db.delete(db.results[0]))

    def check_external_race(self, operation):
        db = self.start()
        old = db.results[0]
        method = "delete_personal_result" if operation == "delete" else "update_personal_result_image_path"
        write = getattr(db.db, method)
        saw_lock = []
        def external_attempt_then_write(row_id, *args):
            with closing(sqlite3.connect(db.db.db_path, timeout=0)) as external:
                try:
                    external.execute("UPDATE personal_results SET score=9980000 WHERE id=?", (row_id,))
                    external.commit()
                except sqlite3.OperationalError as exc:
                    saw_lock.append("locked" in str(exc))
            return write(row_id, *args)
        with patch.object(db.db, method, side_effect=external_attempt_then_write):
            if operation == "delete":
                self.assertTrue(db.delete(old))
            else:
                self.assertTrue(db.update_result_image_path(old, "valid.png"))
        self.assertEqual(saw_lock, [True])
        if operation == "delete":
            self.assertEqual(len(db.results), 0)
        else:
            self.assertEqual(db.db.get_all_personal_results()[0]["score"], old.score)
            self.assertEqual(old.image_path, "valid.png")

    def test_external_writer_cannot_interleave_identity_and_delete(self):
        self.check_external_race("delete")

    def test_external_writer_cannot_interleave_identity_and_update(self):
        self.check_external_race("update")

    def test_real_commit_lock_rolled_back_reference_cannot_edit_replacement(self):
        db = self.start()
        db.db.execute("PRAGMA busy_timeout=0")
        stale = result("Staged", 2)
        with closing(sqlite3.connect(db.db.db_path, timeout=0)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM personal_results").fetchone()[0], 1)
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                with db.result_batch():
                    self.assertTrue(db.add(stale, commit=False))
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM personal_results").fetchone()[0], 1)
            reader.rollback()
        replacement = result("Staged", 2)
        self.assertTrue(db.add(replacement))
        self.assertEqual(stale.id, replacement.id)
        self.assertEqual(stale, replacement)
        self.assert_rejected(db, stale, operation="delete")
        self.assert_rejected(db, stale, operation="update")
        self.assertTrue(db.delete(replacement))

    def test_equal_content_distinct_committed_rows_keep_distinct_identity(self):
        db = self.start()
        data = dict(db.db.get_all_personal_results()[0])
        db.db.insert_personal_result(data)
        db.db.commit()
        db.load()
        first, second = db.results
        self.assertEqual(first, second)
        self.assertNotEqual(first.id, second.id)
        self.assertTrue(db.update_result_image_path(second, "second.png"))
        self.assertIsNone(first.image_path)
        self.assertTrue(db.delete(second))
        self.assertEqual([r.id for r in db.results], [first.id])
