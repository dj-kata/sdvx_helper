"""Resolved and uncertain old-account Portal exit outcomes."""
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.accounts import Accounts
from test_account_shutdown import load_close_method


class ImmediateThread:
    """Run or defer target deterministically, no network or real worker."""
    def __init__(self, target, *, daemon=False, **_):
        self.target = target
        self.daemon = daemon

    def start(self):
        self.target()

    def join(self, timeout=None):
        pass

    def is_alive(self):
        return False


class DelayedThread(ImmediateThread):
    def start(self):
        pass

    def is_alive(self):
        return True


class JoinFailureThread(DelayedThread):
    def join(self, timeout=None):
        raise RuntimeError("join failed after start")


class AccountR5Tests(unittest.TestCase):
    def run_portal(self, *, response=None, error="", exc=None, timeout=False,
                   expected_warning=None, switch=True, thread_type=None):
        close, scope = load_close_method()
        with tempfile.TemporaryDirectory() as tmp:
            accounts = Accounts(Path(tmp) / "accounts.json")
            b = accounts.add("B")
            accounts.save()
            choice = accounts.copy()
            choice.select(b.id)
            event = Mock()
            manager = Mock(last_upload_error=error)
            manager.upload_scores.return_value = response
            manager.upload_scores.side_effect = exc
            pending = NS(title="synthetic chart", difficulty="EXH", score=100, exscore=2, lamp="clear")
            songdb = Mock()
            songdb.convert_v1_title.side_effect = lambda title: title
            window = NS(
                _account_closing=False, _account_pending_registry=choice,
                _mobile_url_discovery=None, _developer_play_diagnostics=None,
                _developer_api_server=None, _portal_pending_results=[pending],
                _account_config_dialog=None,
                main_timer=Mock(), display_timer=Mock(), remove_global_hotkeys=Mock(),
                _stop_developer_api=Mock(), config=Mock(csv_export_path="", portal_token="synthetic", language="ja"),
                obs_manager=Mock(), portal_manager=manager, _execute_obs_triggers=Mock(),
                game_overlay=Mock(), rival_manager=Mock(), score_viewer=None,
                result_database=Mock(song_database=songdb), save_window_geometry=Mock(return_value=True),
                _save_summary_image_on_exit=Mock(),
            )
            window.result_database.get_total_vf.return_value=123
            with patch("threading.Thread", thread_type or (DelayedThread if timeout else ImmediateThread)):
                close(window, event)
            self.assertTrue(event.accept.called)
            self.assertEqual(Accounts(accounts.path).active_id, b.id if switch else "default")
            # Locally saved data remains in the original DB; never auto-resend.
            self.assertEqual(manager.upload_scores.call_count, 0 if timeout else 1)
            if not timeout:
                call = manager.upload_scores.call_args
                self.assertIsNot(call.args[0], window.result_database)
                self.assertEqual(call.kwargs["results"][0].score, pending.score)
                self.assertIsNot(call.kwargs["results"][0], pending)
                self.assertEqual(call.args[0].song_database.convert_v1_title(pending.title), pending.title)
            warnings = [str(call.args[-1]) for call in scope["QMessageBox"].warning.call_args_list]
            if expected_warning is None:
                self.assertFalse(warnings)
            else:
                self.assertTrue(any(expected_warning in msg for msg in warnings), warnings)
                self.assertEqual(len(warnings), 1)

    def test_success_and_no_eligible_target(self):
        self.run_portal(response=NS(status_code=200, portal_history_saved=True))
        self.run_portal(response=None, error="no score data", expected_warning="送信対象")

    def test_not_submitted_master_or_key_failure_allows_switch(self):
        for reason in ("musiclist fetch failed", "HMAC key not set", "all songs failed to match portal DB"):
            with self.subTest(reason=reason):
                self.run_portal(response=None, error=reason, expected_warning="送信できません")

    def test_http_failure_allows_switch(self):
        self.run_portal(response=NS(status_code=503), expected_warning="HTTP 503")

    def test_unknown_response_allows_switch_without_retry(self):
        self.run_portal(response=None, error="portal upload request failed", expected_warning="再送")

    def test_accepted_without_saved_history_allows_switch(self):
        self.run_portal(response=NS(status_code=200, portal_history_saved=False), expected_warning="送信履歴")

    def test_exception_not_a_permanent_switch_block(self):
        self.run_portal(exc=OSError("synthetic failure"), expected_warning="再送")

    def test_timeout_keeps_original_selection_during_inflight_upload(self):
        self.run_portal(timeout=True, expected_warning="タイムアウト", switch=False)

    def test_join_failure_keeps_original_selection_when_worker_may_be_alive(self):
        self.run_portal(timeout=True, thread_type=JoinFailureThread,
                        expected_warning="タイムアウト", switch=False)


if __name__ == "__main__":
    unittest.main()
