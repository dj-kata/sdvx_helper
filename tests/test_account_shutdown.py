"""Test the actual main-window shutdown boundary without GUI/remote services."""
import ast
import logging
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import traceback
import unittest
from unittest.mock import Mock, patch

from src.accounts import AccountError, Accounts
from src.portal_exit import PortalExitOutcome, run_exit_portal_upload, exit_warning


def load_close_method():
    tree = ast.parse(Path("sdvx_helper.pyw").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "closeEvent")
    scope = {
        "logger": logging.getLogger(__name__), "traceback": traceback,
        "AccountError": AccountError, "QApplication": Mock(), "QMessageBox": Mock(),
        "PortalExitOutcome": PortalExitOutcome, "run_exit_portal_upload": run_exit_portal_upload,
        "exit_warning": exit_warning,
    }
    exec(compile(ast.Module([fn], type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
    return scope["closeEvent"], scope


class AccountShutdownTests(unittest.TestCase):
    def run_switch(self, fault=None):
        close, scope = load_close_method()
        with tempfile.TemporaryDirectory() as tmp:
            accounts = Accounts(Path(tmp) / "accounts.json")
            other = accounts.add("other")
            accounts.save()
            choice = accounts.copy()
            choice.select(other.id)
            event = Mock()
            window = NS(
                _account_closing=False, _account_pending_registry=choice,
                _mobile_url_discovery=None, _developer_play_diagnostics=None,
                _developer_api_server=None, _portal_pending_results=[],
                main_timer=Mock(), display_timer=Mock(), remove_global_hotkeys=Mock(),
                _stop_developer_api=Mock(), config=Mock(csv_export_path="", portal_token=""),
                obs_manager=Mock(), portal_manager=Mock(), _execute_obs_triggers=Mock(),
                game_overlay=Mock(), rival_manager=Mock(), score_viewer=None,
                result_database=Mock(), save_window_geometry=Mock(return_value=True),
                _save_summary_image_on_exit=Mock(),
            )
            if fault == "config_read":
                window.config.load_config.side_effect = OSError("bad config")
            elif fault == "config_save":
                window.save_window_geometry.return_value = False
            elif fault == "rival_stop":
                window.rival_manager.shutdown.return_value = False
            elif fault == "db_stop":
                window.result_database.shutdown.side_effect = OSError("DB stop failed")
            elif fault == "api_stop":
                window._developer_api_server = object()
            elif fault == "portal_active":
                window.config.portal_token = "synthetic"
                window._portal_pending_results = [NS(title="synthetic", difficulty="EXH", score=1, exscore=1, lamp="clear")]
                window.config.language = "ja"
                window.result_database.get_total_vf.return_value = 1234
            elif fault == "storage_poison":
                window.result_database.storage_is_unsafe = True
            elif fault == "storage_busy":
                window.result_database.storage_is_busy = True
            elif fault == "csv":
                window.result_database.write_best_csv.side_effect = OSError("CSV failed")
            thread = Mock()
            thread.is_alive.return_value = True
            with patch("threading.Thread", return_value=thread), patch(
                "src.accounts.os.replace",
                side_effect=OSError("denied") if fault == "registry_save" else None,
                wraps=__import__("os").replace,
            ):
                close(window, event)
            self.assertTrue(event.accept.called)
            if fault in ("storage_poison", "storage_busy"):
                window.result_database.write_best_csv.assert_not_called()
                window.result_database.write_daily_play_count_csv.assert_not_called()
                window._save_summary_image_on_exit.assert_not_called()
                window.portal_manager.upload_scores.assert_not_called()
            expected = other.id if fault is None else "default"
            self.assertEqual(Accounts(accounts.path).active_id, expected)
            self.assertEqual(scope["QMessageBox"].warning.called, fault is not None)

    def test_successful_old_session_shutdown(self):
        self.run_switch()

    def test_failures_leave_original_account(self):
        for fault in ("config_read", "config_save", "rival_stop", "db_stop", "api_stop",
                      "portal_active", "csv", "registry_save", "storage_poison", "storage_busy"):
            with self.subTest(fault=fault):
                self.run_switch(fault)


if __name__ == "__main__":
    unittest.main()
