"""R7 direct DELETE and image-path UPDATE transactional boundaries."""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import Mock, patch

from misc import test_result_capture_identity as capture
from src.classes import detect_mode as Mode
from src.result_database import BatchRecoveryError
from src.score_viewer import ScoreViewer
from PySide6.QtWidgets import QMessageBox
from test_multi_account_sqlite_write import result


class DirectMutationTests(unittest.TestCase):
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
        h.app._account_busy.return_value = False
        h.tick(Mode.select)
        h.db.db.execute("PRAGMA busy_timeout=0")
        self.assertEqual(h.db.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertTrue(h.db.add(result("Durable", 1)))
        self.assertTrue(h.db.update_result_image_path(h.db.results[0], "old image.png"))
        self.assertTrue(h.window._can_change_account(h.app))
        return h

    @staticmethod
    def snapshot(db):
        return (
            [tuple(row) for row in db.db.get_all_personal_results()],
            [(r.id, r.title, r.score, r.timestamp, r.image_path) for r in db.results],
            [(r.id, r.title, r.score, r.image_path) for r in db.search(title="Durable", diff=db.results[0].difficulty)],
            db.get_best(title="Durable", diff=db.results[0].difficulty),
            db.get_total_vf(),
            len(db.get_today_results(0)),
        )

    @staticmethod
    def run_mutation(db, first, kind):
        if kind == "delete":
            return db.delete(first)
        return db.update_result_image_path(first, "new image.png")

    def check_locked_commit(self, kind):
        h = self.start()
        db = h.db
        first = db.results[0]
        baseline = self.snapshot(db)
        events = []
        method = "delete_personal_result" if kind == "delete" else "update_personal_result_image_path"
        sql = getattr(db.db, method)
        commit = db.db.commit

        def observed_sql(*args):
            response = sql(*args)
            events.append("sql_ok")
            return response

        def observed_commit():
            try:
                commit()
            except sqlite3.OperationalError as error:
                events.append(("commit_failed", str(error)))
                raise
            events.append("commit_ok")

        with closing(sqlite3.connect(db.db.db_path, timeout=0)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT image_path FROM personal_results").fetchone()[0],
                             "old image.png")
            with patch.object(db.db, method, side_effect=observed_sql), patch.object(
                    db.db, "commit", side_effect=observed_commit):
                self.assertFalse(self.run_mutation(db, first, kind))
            self.assertEqual(events, ["sql_ok", ("commit_failed", "database is locked")])
            self.assertFalse(db.db.in_transaction)
            self.assertFalse(db.storage_is_unsafe)
            self.assertEqual(self.snapshot(db), baseline)
            self.assertIs(db.results[0], first)
            self.assertEqual(first.image_path, "old image.png")
            reader.rollback()

        with closing(sqlite3.connect(db.db.db_path, timeout=0)) as external:
            self.assertEqual(external.execute("SELECT image_path FROM personal_results").fetchone()[0],
                             "old image.png")
        self.assertTrue(h.window._can_change_account(h.app))
        self.assertTrue(db.add(result("Normal after rollback", 2)))
        self.assertTrue(self.run_mutation(db, first, kind))
        with closing(sqlite3.connect(db.db.db_path, timeout=0)) as external:
            paths = external.execute("SELECT title,image_path FROM personal_results ORDER BY id").fetchall()
        if kind == "delete":
            self.assertEqual(paths, [("Normal after rollback", None)])
        else:
            self.assertEqual(paths, [("Durable", "new image.png"), ("Normal after rollback", None)])
        self.assertFalse(db.storage_is_busy)
        self.assertTrue(h.window._can_change_account(h.app))

    def test_real_delete_sql_succeeds_then_commit_fails(self):
        self.check_locked_commit("delete")

    def test_real_update_sql_succeeds_then_commit_fails(self):
        self.check_locked_commit("image")

    def test_sql_error_before_open_transaction_does_not_poison(self):
        for kind in ("delete", "image"):
            with self.subTest(kind=kind):
                h = self.start()
                db = h.db
                first = db.results[0]
                original = self.snapshot(db)
                method = "delete_personal_result" if kind == "delete" else "update_personal_result_image_path"
                with patch.object(db.db, method, side_effect=sqlite3.OperationalError("before SQL")), patch.object(
                        db.db, "rollback", wraps=db.db.rollback) as rollback:
                    self.assertFalse(self.run_mutation(db, first, kind))
                    rollback.assert_called_once_with()
                self.assertEqual(self.snapshot(db), original)
                self.assertFalse(db.storage_is_unsafe)
                self.assertFalse(db.db.in_transaction)

    def test_foreign_batch_refusal_never_rolls_back_pending_rows(self):
        h = self.start()
        db = h.db
        first = db.results[0]
        with db.result_batch():
            self.assertTrue(db.add(result("Staged batch row", 2), commit=False))
            with patch.object(db.db, "rollback", wraps=db.db.rollback) as rollback:
                self.assertFalse(db.delete(first))
                self.assertFalse(db.update_result_image_path(first, "foreign.png"))
                rollback.assert_not_called()
            self.assertEqual(len(db.results), 2)
            self.assertTrue(db.db.in_transaction)
            self.assertEqual(first.image_path, "old image.png")
            self.assertFalse(h.window._can_change_account(h.app))
        self.assertEqual(len(db.db.get_all_personal_results()), 2)
        self.assertTrue(h.window._can_change_account(h.app))

    def test_rollback_exception_and_silent_failure_poison_direct_mutations(self):
        for kind in ("delete", "image", "add"):
            for silent in (False, True):
                with self.subTest(kind=kind, silent=silent):
                    h = self.start()
                    db = h.db
                    first = db.results[0]
                    original_rollback = db.db.rollback
                    with patch.object(db.db, "commit", side_effect=sqlite3.OperationalError("locked")), patch.object(
                            db.db, "rollback", side_effect=None if silent else OSError("rollback failed"),
                            return_value=None):
                        if kind == "add":
                            with self.assertRaises(BatchRecoveryError):
                                db.add(result("Failed", 2))
                        else:
                            self.assertFalse(self.run_mutation(db, first, kind))
                    self.assertTrue(db.storage_is_unsafe)
                    self.assertTrue(db.db.in_transaction)
                    self.assertFalse(h.window._can_change_account(h.app))
                    self.assertFalse(db.delete(first))
                    self.assertFalse(db.update_result_image_path(first, "cannot write"))
                    with self.assertRaises(BatchRecoveryError):
                        db.add(result("Blocked", 3))
                    original_rollback()

    def test_base_exception_after_sql_rolls_back_and_propagates(self):
        h = self.start()
        db = h.db
        first = db.results[0]
        sql = db.db.delete_personal_result
        def interrupted(row_id):
            sql(row_id)
            raise KeyboardInterrupt()
        original = self.snapshot(db)
        with patch.object(db.db, "delete_personal_result", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                db.delete(first)
        self.assertFalse(db.db.in_transaction)
        self.assertEqual(self.snapshot(db), original)
        self.assertFalse(db.storage_is_unsafe)

    def check_postcommit_cache(self, kind, repair_succeeds):
        h = self.start()
        db = h.db
        first = db.results[0]
        method = {"delete": "_refresh_best_cache", "image": "_update_result_image_path_cache",
                  "add": "_add_to_result_index"}[kind]
        added = result("Committed add", 2)
        mutation = (lambda: db.add(added)) if kind == "add" else (
            lambda: self.run_mutation(db, first, kind))
        with patch.object(db, method, side_effect=RuntimeError("cache mutation broken")), patch.object(
                db, "_reload_result_cache", wraps=db._reload_result_cache,
                side_effect=None if repair_succeeds else OSError("cache reload broken")) as reload:
            if repair_succeeds:
                self.assertTrue(mutation())
            else:
                with self.assertRaisesRegex(BatchRecoveryError, "write committed"):
                    mutation()
            reload.assert_called_once_with()
        self.assertFalse(db.db.in_transaction)
        with closing(sqlite3.connect(db.db.db_path, timeout=0)) as reader:
            durable = reader.execute("SELECT id,title,image_path FROM personal_results ORDER BY id").fetchall()
        if kind == "delete":
            self.assertEqual(durable, [])
        elif kind == "image":
            self.assertEqual(durable, [(first.id, "Durable", "new image.png")])
        else:
            self.assertEqual(durable, [(first.id, "Durable", "old image.png"),
                                       (added.id, "Committed add", None)])
        if repair_succeeds:
            self.assertFalse(db.storage_is_unsafe)
            self.assertEqual([(r.id,r.title,r.image_path) for r in db.results], durable)
            if kind == "image":
                self.assertEqual(first.image_path, "new image.png")
                self.assertEqual(db.search(title="Durable", diff=first.difficulty)[0].image_path,
                                 "new image.png")
            if kind == "add":
                self.assertFalse(db.add(added))  # no duplicate durable row on normal retry
            self.assertTrue(h.window._can_change_account(h.app))
        else:
            self.assertTrue(db.storage_is_unsafe)
            self.assertFalse(h.window._can_change_account(h.app))
            with self.assertRaises(BatchRecoveryError):
                db.add(result("Blocked", 3))

    def test_postcommit_cache_recovery_reports_success_only_after_rebuild(self):
        for kind in ("delete", "image", "add"):
            with self.subTest(kind=kind):
                self.check_postcommit_cache(kind, True)

    def test_postcommit_rebuild_failure_reports_durable_write_and_poisons(self):
        for kind in ("delete", "image", "add"):
            with self.subTest(kind=kind):
                self.check_postcommit_cache(kind, False)

    def test_duplicate_legacy_row_deletes_exact_id_and_session_mapping(self):
        h = self.start()
        db = h.db
        first = db.results[0]
        data = dict(db.db.get_all_personal_results()[0])
        data["image_path"] = "second image.png"
        db.db.insert_personal_result(data)
        db.db.commit()
        db.load()
        first, second = db.results
        self.assertEqual(first, second)
        self.assertNotEqual(first.id, second.id)
        unlinked = result("Unlinked receipt", 3)
        db._session_images.update(keep=first, remove=second, independent=unlinked)
        self.assertTrue(db.delete(second))
        self.assertEqual([r.id for r in db.results], [first.id])
        self.assertEqual([r.id for r in db.search(title=first.title, diff=first.difficulty)], [first.id])
        self.assertEqual(set(db._session_images), {"keep", "independent"})
        self.assertEqual(db.db.get_all_personal_results()[0]["image_path"], "old image.png")

    def test_viewer_notifies_failure_or_poison_without_stale_refresh(self):
        for poisoned, committed in ((False, False), (True, False), (True, True)):
            viewer = Mock()
            selected = Mock()
            viewer._hist_table.selectedItems.return_value = [selected]
            viewer._hist_table.item.return_value.data.return_value = result("A", 1)
            viewer.result_database.storage_is_unsafe = poisoned
            viewer.result_database.delete.return_value = False
            if committed:
                viewer.result_database.delete.side_effect = BatchRecoveryError("write committed")
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), patch.object(
                    QMessageBox, "warning") as warning, patch.object(QMessageBox, "critical") as critical:
                ScoreViewer._delete_play(viewer)
                if poisoned:
                    critical.assert_called_once()
                    warning.assert_not_called()
                else:
                    warning.assert_called_once()
                    critical.assert_not_called()
            viewer._refresh_song_row.assert_not_called()
