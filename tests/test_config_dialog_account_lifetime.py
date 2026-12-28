"""Account-switch safety while the settings dialog owns background jobs."""
import ast
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox

from shiboken6 import isValid

from src.config import Config
from src.config_dialog import ConfigDialog


class DelayedJob(QThread):
    finished = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.started_run = threading.Event()
        self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def run(self):
        self.started_run.set()
        self.release.wait(5)


class AccountWorkerLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(str(Path(self.tmp.name) / "config.json"))

    def _dialog_with_job(self, attr):
        with patch("src.config_dialog.get_local_ipv4_interfaces", return_value=[]):
            dialog = ConfigDialog(self.config)
        job = DelayedJob()
        setattr(dialog, attr, job)
        job.start()
        self.assertTrue(job.started_run.wait(1))
        dialog.show()
        self.app.processEvents()

        def cleanup():
            job.release.set()
            if isValid(job):
                job.wait(1000)
            setattr(dialog, attr, None)
            dialog.close()
        self.addCleanup(cleanup)
        return dialog, job

    def test_all_workers_prevent_all_dismissal_paths(self):
        """Closing and reopening once cannot orphan a still-running import."""
        for attr in ("_alllog_worker", "_img_worker", "_portal_upload_worker"):
            for name in ("Cancel", "OK", "X", "Esc", "done"):
                with self.subTest(worker=attr, path=name):
                    dialog, job = self._dialog_with_job(attr)
                    box = dialog.findChild(QDialogButtonBox)
                    actions = {
                        "Cancel": lambda: QTest.mouseClick(
                            box.button(QDialogButtonBox.StandardButton.Cancel), Qt.MouseButton.LeftButton),
                        "OK": lambda: QTest.mouseClick(
                            box.button(QDialogButtonBox.StandardButton.Ok), Qt.MouseButton.LeftButton),
                        "X": dialog.close,
                        "Esc": lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape),
                        "done": lambda: dialog.done(QDialog.DialogCode.Rejected),
                    }
                    with patch.object(QMessageBox, "warning"), patch.object(
                            self.config, "save_config", wraps=self.config.save_config) as save:
                        actions[name]()
                        self.app.processEvents()
                        self.assertTrue(dialog.isVisible(), f"{name}: running worker was orphaned")
                        self.assertTrue(job.isRunning())
                        self.assertIs(getattr(dialog, attr), job)
                        save.assert_not_called()
                    job.release.set()
                    self.assertTrue(job.wait(1000))
                    dialog._release_worker(attr)
                    self.app.processEvents()
                    dialog.reject()
                    self.assertFalse(dialog.isVisible())

    def test_result_signal_does_not_drop_still_running_thread(self):
        """A custom result signal is not QThread's actual termination."""
        dialog, job = self._dialog_with_job("_img_worker")
        dialog._on_img_import_finished(1, 1)
        self.assertIs(dialog._img_worker, job)
        with patch.object(QMessageBox, "warning"):
            dialog.reject()
        self.assertTrue(dialog.isVisible())
        job.release.set()
        self.assertTrue(job.wait(1000))
        QTest.qWait(100)
        self.assertIsNone(dialog._img_worker)
        dialog.reject()
        self.assertFalse(dialog.isVisible())

    def test_cancel_preserves_old_job_and_prevents_duplicate_start(self):
        dialog, job = self._dialog_with_job("_alllog_worker")
        dialog._on_alllog_import_cancel()
        self.assertTrue(job.cancelled)
        self.assertIs(dialog._alllog_worker, job)
        source = Path(self.tmp.name) / "alllog.pkl"
        source.write_bytes(b"not read in this test")
        dialog.alllog_path_edit.setText(str(source))
        with patch("src.config_dialog.AlllogImportWorker") as create, patch.object(
                dialog, "_confirm_and_import_uploaded_scores"), patch.object(QMessageBox, "warning"):
            dialog._on_alllog_import()
        create.assert_not_called()
        job.release.set()
        self.assertTrue(job.wait(1000))
        dialog._on_alllog_finished(0, 0)
        self.assertIsNone(dialog._alllog_worker)

    @staticmethod
    def _main_method(name, scope):
        tree = ast.parse(Path("sdvx_helper.pyw").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
        exec(compile(ast.Module([method], type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
        return scope[name]

    def test_main_close_and_reopen_with_live_worker_are_blocked(self):
        dialog, job = self._dialog_with_job("_img_worker")
        window = SimpleNamespace(_account_closing=False, _account_config_dialog=dialog,
                                 result_database=Mock())
        event = Mock()
        close = self._main_method("closeEvent", {})
        reopen = self._main_method("open_config_dialog", {"ConfigDialog": Mock()})
        with patch.object(dialog, "_wait_for_workers", return_value=True) as warning:
            close(window, event)
        warning.assert_called_once()
        event.ignore.assert_called_once()
        event.accept.assert_not_called()
        window.result_database.shutdown.assert_not_called()
        self.assertFalse(window._account_closing)
        with patch.object(dialog, "raise_") as focus:
            reopen(window)
        focus.assert_called_once()
        self.assertIs(window._account_config_dialog, dialog)
        self.assertTrue(job.isRunning())

    def test_reopen_cannot_replace_busy_monitor_reference(self):
        dialog, job = self._dialog_with_job("_img_worker")
        fresh = Mock(_alllog_worker=None, _img_worker=None, _portal_upload_worker=None)
        fresh.exec.return_value = QDialog.DialogCode.Rejected
        window = SimpleNamespace(_account_config_dialog=dialog, config=self.config,
                                 result_database=Mock(), portal_manager=Mock(),
                                 screen_reader=Mock(), rival_manager=SimpleNamespace(_worker=None),
                                 score_viewer=None, _on_result_images_imported=Mock(),
                                 _on_any_data_imported=Mock())
        reopen = self._main_method("open_config_dialog", {
            "ConfigDialog": Mock(return_value=fresh),
            "deepcopy": lambda v: v,
        })
        busy = self._main_method("_account_busy", {})
        with patch.object(QMessageBox, "warning"):
            dialog.reject()
        reopen(window)
        self.assertTrue(job.isRunning())
        self.assertIs(window._account_config_dialog, dialog)
        self.assertTrue(busy(window))
