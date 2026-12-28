"""A Portal deletion belongs to the running account, not a transient viewer."""
import ast
import os
from pathlib import Path
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem
from shiboken6 import isValid

from src import score_viewer
from src.account_runtime import can_change_account
from src.accounts import AccountError, Accounts
from src.classes import detect_mode
from test_account_shutdown import load_close_method


def main_method(name, scope):
    tree = ast.parse(Path("sdvx_helper.pyw").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([method], type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
    return scope[name]


class Viewer(score_viewer.ScoreViewer):
    """Real Qt viewer lifecycle/selection; no score table or external resources."""
    def __init__(self, config, result_database, *, portal_manager, **kwargs):
        QMainWindow.__init__(self)
        self.config = config
        self.result_database = result_database
        self.portal_manager = portal_manager
        self._delete_worker = None
        self._pending_delete_entry = None
        # New implementation receives a shared account-owned job. Keeping
        # this conditional makes the original regression run unchanged on R8.
        if kwargs.get("portal_delete_job") is not None:
            self._bind_portal_delete_job(kwargs["portal_delete_job"])
        self._selected_title = "Old song"
        self._selected_diff = None
        self._portal_table = QTableWidget(1, 1, self)
        self.setCentralWidget(self._portal_table)
        self._portal_del_btn = QPushButton(self)
        item = QTableWidgetItem("101")
        item.setData(Qt.UserRole + 1,
                     NS(revision=101, music_id="7", difficulty="EXH", score=9500000, lamp="clear"))
        self._portal_table.setItem(0, 0, item)
        self._portal_table.selectRow(0)
        self._show_portal_uploads = Mock()
        self._save_filter_state = Mock()


class PortalDeleteLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.release = threading.Event()
        self.entered = threading.Event()
        self.returned = threading.Event()
        self.history_a = [101]
        self.history_b = [101]
        def delete(revision, music_id, diff):
            self.entered.set()
            try:
                if not self.release.wait(5):
                    raise RuntimeError("test did not release worker")
                self.history_a.remove(revision)
                return NS(status_code=200)
            finally:
                self.returned.set()
        self.manager = Mock(token="synthetic-A")
        self.manager.delete_score.side_effect = delete
        self.manager_b = Mock(token="synthetic-B")
        self.window = NS(
            _account_closing=False, _account_pending_registry=None,
            _mobile_url_discovery=None, _developer_play_diagnostics=None,
            _developer_api_server=None, _portal_pending_results=[],
            _account_config_dialog=None, _account_unfinished=False,
            main_timer=Mock(), display_timer=Mock(), remove_global_hotkeys=Mock(),
            _stop_developer_api=Mock(), config=Mock(csv_export_path="", portal_token="", language="en"),
            obs_manager=Mock(), portal_manager=self.manager, _execute_obs_triggers=Mock(),
            game_overlay=Mock(), rival_manager=NS(_worker=None, shutdown=Mock()), score_viewer=None,
            result_database=Mock(storage_is_unsafe=False, storage_is_busy=False),
            save_window_geometry=Mock(return_value=True), _save_summary_image_on_exit=Mock(),
            current_mode=detect_mode.init,
        )
        self.window.obs_manager.is_capture_ready.return_value = False
        job_type = getattr(score_viewer, "PortalDeleteJob", None)
        if job_type is not None:
            self.window._portal_delete_job = job_type()
        self.viewers = []
        def factory(*args, **kwargs):
            viewer = Viewer(*args, **kwargs)
            self.viewers.append(viewer)
            return viewer
        self.open_viewer = main_method("open_score_viewer", {"ScoreViewer": factory, "SWVER": "test"})
        busy = main_method("_account_busy", {})
        self.window._account_busy = lambda: busy(self.window)
        can_change = main_method("_can_change_account", {"can_change_account": can_change_account, "detect_mode": detect_mode})
        self.window._can_change_account = lambda: can_change(self.window)
        self.close_main, self.close_scope = load_close_method()
        self.enterContext(patch.object(QMessageBox, "warning"))
        self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.Yes))
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.release.set()
        if self.entered.is_set():
            self.returned.wait(2)
        job = getattr(self.window, "_portal_delete_job", None)
        if job is not None and job.worker is not None and isValid(job.worker):
            job.worker.wait(2000)
        QTest.qWait(150)
        for view in self.viewers:
            view.close()
        self.app.processEvents()

    def begin_delete(self):
        self.open_viewer(self.window)
        view = self.window.score_viewer
        view._delete_portal_entry()
        self.assertTrue(self.entered.wait(2))
        self.assertEqual(self.manager.delete_score.call_count, 1)
        return view

    def await_idle(self):
        self.release.set()
        self.assertTrue(self.returned.wait(2))
        for _ in range(100):
            QTest.qWait(10)
            if not self.window._account_busy():
                return
        self.fail("Worker did not release account monitor after actual termination")

    def test_close_reopen_close_keeps_original_job_and_blocks_switch_shutdown(self):
        first = self.begin_delete()
        first.close()
        self.assertFalse(first.isVisible())
        self.open_viewer(self.window)
        second = self.window.score_viewer
        self.assertIs(first, second, "Reopening a hidden busy viewer orphaned the previous worker")
        # The reopened viewer must not issue another request on the same
        # selection, even if invoked programmatically rather than a button.
        second._delete_portal_entry()
        self.manager.delete_score.assert_called_once_with(101, "7", "EXH")
        second.close()
        self.assertFalse(second.isVisible())
        self.assertTrue(self.window._account_busy())
        self.assertFalse(self.window._can_change_account())
        event = Mock()
        self.close_main(self.window, event)
        event.ignore.assert_called_once_with()
        self.window.result_database.shutdown.assert_not_called()
        self.assertFalse(self.window._account_closing)
        self.await_idle()
        self.assertTrue(self.window._can_change_account())
        self.assertEqual(self.history_a, [])
        self.assertEqual(self.history_b, [101])

    def test_result_or_finished_signal_before_actual_thread_exit_does_not_release(self):
        first = self.begin_delete()
        first.close()
        job = getattr(self.window, "_portal_delete_job", None)
        if job is not None:
            # Native finished may be delivered before thread-local cleanup.
            # Inject the signal while run is deliberately still blocked.
            job.worker.finished.emit()
        else:
            # Regression: old worker discarded itself at response delivery
            # with no actual thread-lifetime check.
            first._delete_worker.done.emit(NS(status_code=200))
        QTest.qWait(75)
        self.assertTrue(self.window._account_busy())
        self.assertFalse(self.window._can_change_account())
        first._show_portal_uploads.assert_not_called()
        event = Mock()
        self.close_main(self.window, event)
        event.ignore.assert_called_once_with()
        self.window.result_database.shutdown.assert_not_called()
        self.await_idle()
        first._show_portal_uploads.assert_called_once()

    def test_account_owner_guards_worker_even_if_viewer_reference_is_lost(self):
        first = self.begin_delete()
        first.close()
        self.window.score_viewer = None
        self.assertTrue(self.window._account_busy())
        self.assertFalse(self.window._can_change_account())
        with self.assertRaises(RuntimeError):
            self.window._portal_delete_job.start(
                self.manager_b, 101, "7", "EXH", result_callback=Mock(), idle_callback=Mock())
        self.manager_b.delete_score.assert_not_called()
        self.await_idle()

    def test_result_callback_keeps_shutdown_blocked_until_it_returns(self):
        first = self.begin_delete()
        first.close()
        observed = []
        def callback(*_):
            event = Mock()
            observed.append(self.window._account_busy())
            self.close_main(self.window, event)
            observed.append(event.ignore.called)
            observed.append(self.window.result_database.shutdown.called)
        first._show_portal_uploads.side_effect = callback
        self.await_idle()
        self.assertEqual(observed, [True, True, False])
        self.assertFalse(self.window._account_closing)

    def test_delayed_response_preserves_other_account_history_and_registry(self):
        from misc import test_portal_distribution as fixture
        accept_registry = main_method("_accept_account_registry", {
            "AccountError": AccountError, "logger": Mock(), "QMessageBox": QMessageBox,
            "Config": Mock(), "check_target": Mock(),
        })
        env = fixture.DistributionTests()
        env.setUp()
        try:
            fixture.stage(env.app)
            env.load_portal()
            pm = env.pm
            accounts = Accounts(env.root / "accounts.json")
            other = accounts.add("B")
            accounts.save()
            candidate = accounts.copy()
            candidate.select(other.id)
            original_registry = accounts.path.read_bytes()
            a_path = env.root / "A" / "uploaded_score.pkl"
            b_path = env.root / "B" / "uploaded_score.pkl"
            a_path.parent.mkdir()
            b_path.parent.mkdir()
            manager_a = pm.PortalManager("synthetic-A", history_path=a_path)
            manager_b = pm.PortalManager("synthetic-B", history_path=b_path)
            for manager in (manager_a, manager_b):
                history = manager._get_mng()
                history.push(pm.OneUploadedScore(revision=101, music_id="7", difficulty="EXH"))
                history.save()
            original_a, original_b = a_path.read_bytes(), b_path.read_bytes()

            def server(_url, **kw):
                self.entered.set()
                try:
                    if not self.release.wait(5):
                        raise RuntimeError("test did not release worker")
                    self.assertEqual(kw["headers"], {"X-Auth-Token": "synthetic-A"})
                    return NS(status_code=200)
                finally:
                    self.returned.set()
            env.http.post.side_effect = server
            manager_a.delete_score = Mock(wraps=manager_a.delete_score)
            self.manager = self.window.portal_manager = manager_a
            self.window.config.portal_history = a_path
            self.window.accounts = accounts
            self.window.close = Mock()
            self.window.refresh_account_menu = Mock()
            first = self.begin_delete()
            first.close()
            self.open_viewer(self.window)
            current = self.window.score_viewer
            current.close()
            # Actual registry acceptance entrypoint must refuse before any
            # preflight or save; not merely flag an account as busy.
            accept_registry(self.window, candidate)
            self.window.close.assert_not_called()
            self.assertEqual(accounts.path.read_bytes(), original_registry)
            self.assertEqual(a_path.read_bytes(), original_a)
            self.assertEqual(b_path.read_bytes(), original_b)
            self.assertIs(first, current)

            self.await_idle()
            self.assertEqual(pm.ManageUploadedScores(a_path).get_by_revision(101), [])
            self.assertEqual(len(pm.ManageUploadedScores(b_path).get_by_revision(101)), 1)
            self.assertEqual(b_path.read_bytes(), original_b)
            self.assertEqual(env.http.post.call_count, 1)
            first._show_portal_uploads.assert_called_once()
            # Successful switch shuts down the old session, then its registry
            # changes: the previous result is already handled and cannot
            # repaint a newly opened account's viewer.
            self.window._account_pending_registry = candidate
            event = Mock()
            self.close_main(self.window, event)
            event.accept.assert_called_once_with()
            self.assertEqual(Accounts(accounts.path).active_id, other.id)
            self.assertEqual(b_path.read_bytes(), original_b)
            self.assertEqual(len(pm.ManageUploadedScores(b_path).get_by_revision(101)), 1)
            first._show_portal_uploads.assert_called_once()
        finally:
            self.release.set()
            if self.entered.is_set():
                self.returned.wait(2)
            job = getattr(self.window, "_portal_delete_job", None)
            if job is not None and job.worker is not None and isValid(job.worker):
                job.worker.wait(2000)
            QTest.qWait(100)
            env.doCleanups()

    def test_main_close_during_hidden_portal_worker_is_ignored(self):
        first = self.begin_delete()
        first.close()
        event = Mock()
        self.close_main(self.window, event)
        event.ignore.assert_called_once_with()
        self.window.result_database.shutdown.assert_not_called()
        self.assertFalse(self.window._account_closing)
        self.await_idle()


if __name__ == "__main__":
    unittest.main()
