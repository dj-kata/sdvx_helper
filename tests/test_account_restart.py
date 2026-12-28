"""One-shot handoff gates, with real registry IO and no external services."""
import contextlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from src import account_restart as ar
from src.accounts import Accounts
from test_account_review_r11_preflight import load_accept_method


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.registry = Accounts(self.root / "accounts.json")
        self.other = self.registry.add("日本語 B")
        self.registry.save()
        self.choice = self.registry.copy()
        self.choice.select(self.other.id)
        self.trace = self.enterContext(patch.object(ar, "trace"))
        self.spawn = self.enterContext(patch.object(ar, "spawn"))
        self.spawn.return_value.poll.return_value = None
        self.h = Mock()
        self.h.event.side_effect = lambda key, name, *args: name
        self.h.process.return_value = ("old", 78)
        self.h.clean_exit.return_value = True
        self.h.wait.return_value = 0
        self.lock = self.enterContext(patch.object(ar, "session_lock")).return_value
        self.lock.tryLock.return_value = True

    def waiter(self, *results):
        self.h.wait.side_effect = results
        with contextlib.chdir(self.root):
            return ar._wait(self.h, "a"*32, ar.fingerprint(self.choice.serialized()), 42, 78,
                            ar.time.monotonic() + 40)

    def test_exit_then_lock_then_exactly_one_launch(self):
        self.choice.save()
        def assert_released(*args):
            self.lock.unlock.assert_called_once()
            self.assertEqual(args[0], ar.RESUME)
            self.assertEqual(self.h.wait.call_count, 2)
            return NS(_handle="child")
        self.spawn.side_effect = assert_released
        self.assertTrue(self.waiter(1, 0, 0, 0))
        self.h.wait.assert_called_with(ar.STARTUP_SECONDS, "shown", "busy", "failed", "child")
        self.h.clean_exit.assert_called_once_with("old")
        self.spawn.assert_called_once()
        self.assertEqual(Accounts(self.registry.path).active_id, self.other.id)

    def test_exit_after_claim_before_window_is_failure(self):
        self.choice.save()
        self.spawn.return_value._handle = "new-process"
        with self.assertRaisesRegex(OSError, "before startup"):
            self.waiter(1, 0, 0, 3)
        self.spawn.assert_called_once()
        self.assertEqual(Accounts(self.registry.path).active_id, self.other.id)

    def test_startup_outcomes_no_kill_retry_or_rollback(self):
        self.choice.save()
        for waits, error in [((1,), OSError), ((0, None), TimeoutError),
                             ((0, 1), ar.ManualRace), ((0, 2), OSError)]:
            with self.subTest(waits=waits), self.assertRaises(error):
                self.waiter(1, 0, *waits)
            self.spawn.assert_called_once()
            self.spawn.return_value.kill.assert_not_called()
            self.spawn.return_value.terminate.assert_not_called()
            self.spawn.reset_mock()
            self.assertEqual(Accounts(self.registry.path).active_id, self.other.id)

    def test_waiter_owns_failure_notification(self):
        args = [ar.WAIT, "a"*32, "b"*64, "1", "2", str(ar.time.monotonic()+40)]
        with patch.object(ar, "Handles"), patch.object(ar.sys, "platform", "win32"), \
                patch.object(ar, "notify_failure") as notify, patch.object(ar, "_wait") as wait:
            for failure in (ar.ManualRace, OSError, TimeoutError):
                wait.side_effect = failure
                with self.assertRaises(SystemExit):
                    ar.dispatch(args)
                self.assertEqual(notify.call_count, int(failure != ar.ManualRace))
                notify.reset_mock()

    def test_pid_reuse_is_rejected_before_ready(self):
        self.h.process.return_value = ("different", 79)
        self.assertFalse(self.waiter())
        self.h.signal.assert_not_called()
        self.spawn.assert_not_called()

    def test_abort_uncommitted_exit_and_expiry(self):
        for result in (0, 2, None):
            self.assertFalse(self.waiter(result))
        self.spawn.assert_not_called()
        self.lock.tryLock.assert_not_called()

    def test_exit_timeout_and_crash_do_not_launch(self):
        self.choice.save()
        with self.assertRaises(TimeoutError):
            self.waiter(1, None)
        self.h.clean_exit.return_value = False
        with self.assertRaises(OSError):
            self.waiter(1, 0)
        self.lock.tryLock.assert_not_called()
        self.spawn.assert_not_called()

    def test_manual_launch_or_changed_registry_wins(self):
        self.lock.tryLock.return_value = False
        with self.assertRaises(OSError):
            self.waiter(1, 0)
        self.lock.unlock.assert_not_called()
        self.lock.tryLock.return_value = True
        with self.assertRaises(OSError):
            self.waiter(1, 0)
        self.assertEqual(Accounts(self.registry.path).active_id, "default")
        self.spawn.assert_not_called()

    def test_spawn_failure_or_missing_child_ack_never_retries(self):
        self.choice.save()
        self.spawn.side_effect = OSError
        with self.assertRaises(OSError):
            self.waiter(1, 0)
        self.spawn.assert_called_once()
        self.spawn.reset_mock(side_effect=True)
        with self.assertRaises(TimeoutError):
            self.waiter(1, 0, None)
        self.spawn.assert_called_once()
        self.assertEqual(Accounts(self.registry.path).active_id, self.other.id)

    def test_expired_invalid_and_consumed_resume(self):
        self.assertIsNone(ar.dispatch([]))
        with patch.object(ar, "Handles") as handles:
            handles.return_value.__enter__.return_value = self.h
            args = [ar.RESUME, "a"*32, "b"*64, str(ar.time.monotonic()+10)]
            for bad in (args[:-1], args[:-1]+["0"], args+["command"], args[:-1]+["nan"]):
                with self.assertRaises(SystemExit):
                    ar.dispatch(bad)
            handles.assert_not_called()
            self.h.wait.side_effect = [0, None]
            self.assertEqual(ar.dispatch(args), args[2])
            with self.assertRaises(SystemExit):
                ar.dispatch(args)
            self.h.signal.assert_called_once_with("claimed")

    def test_entry_points_and_missing_interpreter(self):
        with patch.object(sys, "frozen", False, create=True):
            self.assertEqual(ar.command(), [sys.executable, str(Path.cwd() / "sdvx_helper.pyw")])
        with patch.object(sys, "frozen", True, create=True):
            self.assertEqual(ar.command(), [sys.executable])
        with patch.object(sys, "executable", str(self.root / "missing.exe")):
            with self.assertRaises(OSError):
                ar.command()

    def test_exact_snapshot_and_atomic_save_failure(self):
        before = self.registry.path.read_bytes()
        expected = self.choice.serialized()
        with patch("src.accounts.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.choice.save()
        self.assertEqual(self.registry.path.read_bytes(), before)
        self.choice.save()
        self.assertEqual(self.registry.path.read_bytes(), expected)

    def test_missing_waiter_or_late_preparation_prevents_close(self):
        accept, scope = load_accept_method()
        scope["account_restart"] = ar
        w = NS(_account_closing=False, _account_pending_registry=None, config=NS(language="en"),
               _can_change_account=Mock(return_value=True), accounts=self.registry, close=Mock(),
               refresh_account_menu=Mock())
        with contextlib.chdir(self.root), patch.object(ar, "Handles") as handles:
            handles.return_value.process.return_value = ("old", 78)
            self.spawn.side_effect = OSError
            accept(w, self.choice)
            self.spawn.side_effect = None
            handles.return_value.wait.return_value = None
            accept(w, self.choice)
            self.assertEqual(scope["QMessageBox"].warning.call_count, 2)
            self.assertEqual(self.spawn.call_count, 2)
        w.close.assert_not_called()
        self.assertEqual(Accounts(self.registry.path).active_id, "default")

    def test_no_restart_for_unrelated_edit_or_repeated_request(self):
        accept, scope = load_accept_method()
        launcher = scope["account_restart"] = Mock()
        w = NS(_account_closing=False, _account_pending_registry=None, config=NS(language="en"),
               _can_change_account=Mock(return_value=True), accounts=self.registry, close=Mock(),
               refresh_account_menu=Mock())
        untouched = self.registry.copy()
        untouched.edit(self.other.id, "Renamed", "#123456")
        accept(w, untouched)
        self.assertEqual(Accounts(self.registry.path).profiles[self.other.id].name, "Renamed")
        w._account_pending_registry = self.choice
        accept(w, self.choice)
        launcher.Restart.assert_not_called()
        w.close.assert_not_called()

    def test_three_gate_order_and_failed_shutdown(self):
        from test_account_shutdown import load_close_method
        close, _ = load_close_method()
        accept, scope = load_accept_method()
        factory = scope["account_restart"] = Mock()
        with contextlib.chdir(self.root):
            for fault in ("veto", "config", "db", "api", "portal", "waiter", "registry", None):
                with self.subTest(fault=fault):
                    request = factory.Restart.return_value = Mock(saved=False)
                    original = self.registry.path.read_bytes()
                    choice = self.registry.copy()
                    choice.select(self.other.id)
                    w = NS(_account_closing=False, _account_pending_registry=None,
                           accounts=self.registry, _can_change_account=Mock(return_value=True),
                           refresh_account_menu=Mock(), _mobile_url_discovery=None,
                           _developer_play_diagnostics=None, _developer_api_server=None,
                           _portal_pending_results=[], main_timer=Mock(), display_timer=Mock(),
                           remove_global_hotkeys=Mock(), _stop_developer_api=Mock(),
                           config=Mock(csv_export_path="", portal_token="", language="en"),
                           obs_manager=Mock(), portal_manager=Mock(), _execute_obs_triggers=Mock(),
                           game_overlay=Mock(), rival_manager=Mock(), score_viewer=None,
                           result_database=Mock(), save_window_geometry=Mock(return_value=True),
                           _save_summary_image_on_exit=Mock())
                    if fault == "config":
                        w.save_window_geometry.return_value = False
                    if fault == "db":
                        w.result_database.shutdown.side_effect = OSError
                    if fault == "api":
                        w._developer_api_server = object()
                    if fault == "portal":
                        w._portal_delete_job = NS(busy=True)
                    if fault == "waiter":
                        request.check.side_effect = TimeoutError
                    if fault == "registry":
                        choice.save = Mock(side_effect=OSError)
                    if fault == "veto":
                        w._can_change_account.side_effect = [True, True, False]
                    def before_save(candidate):
                        self.assertEqual(candidate, choice)
                        w.result_database.shutdown.assert_called_once()
                        self.assertEqual(self.registry.path.read_bytes(), original)
                    if fault != "waiter":
                        request.check.side_effect = before_save
                    w.close = Mock(side_effect=lambda: close(w, Mock()))
                    accept(w, choice)
                    if fault:
                        request.finish.assert_called_once_with(False)
                        self.assertFalse(request.saved)
                        self.assertEqual(self.registry.path.read_bytes(), original)
                    else:
                        self.assertTrue(request.saved)
                        request.finish.assert_not_called()  # still inside Qt
                        self.assertEqual(Accounts(self.registry.path).active_id, self.other.id)

    def test_commit_permission_is_one_shot(self):
        from contextlib import ExitStack
        for saved, normal, signal in [(False, True, "cancel"), (True, False, "cancel"), (True, True, "go")]:
            handles = ExitStack()
            handles.process = self.h.process
            handles.event = self.h.event
            handles.wait = self.h.wait
            handles.signal = Mock()
            with patch.object(ar, "Handles", return_value=handles):
                request = ar.Restart(self.choice)
                request.check(self.choice)
                request.saved = saved
                if saved:
                    with self.assertRaises(OSError):
                        request.check(self.choice)
                request.finish(normal)
                request.finish(True)
                handles.signal.assert_called_once_with(signal)

    def test_failed_new_session_cannot_restore_or_replace_selection(self):
        import ast
        import logging
        from src.accounts import AccountError

        source = Path("sdvx_helper.pyw").read_text(encoding="utf-8")
        fn = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "main")
        report = self.enterContext(patch.object(ar, "report_startup"))
        self.enterContext(patch.object(ar, "lock_contended", return_value=True))
        scope = dict(sys=sys, account_restart=ar, _resume_ticket="ticket", Path=Path, Accounts=Accounts, AccountError=AccountError,
                     logger=logging.getLogger(__name__), QApplication=Mock(), QMessageBox=Mock(),
                     MainWindow=Mock(side_effect=OSError), cleanup_legacy_portal_file=Mock(return_value=False),
                     _resume_digest=ar.fingerprint(self.choice.serialized()))
        exec(compile(ast.Module([fn], type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
        with contextlib.chdir(self.root):
            # A manual process changed the selection during the gap before lock acquisition.
            scope["main"]()
            scope["MainWindow"].assert_not_called()
            self.assertEqual(Accounts().active_id, "default")
            self.choice.save()
            self.lock.tryLock.return_value = False
            scope["main"]()
            scope["MainWindow"].assert_not_called()
            report.assert_called_with("ticket", "busy")
            self.lock.tryLock.return_value = True
            scope["main"]()
            scope["MainWindow"].assert_called_once()
            report.assert_called_with("ticket", "failed")
            scope["QMessageBox"].critical.assert_not_called()
            self.assertEqual(Accounts().active_id, self.other.id)
            self.spawn.assert_not_called()

    def test_active_store_change_uses_the_same_handoff(self):
        accept, scope = load_accept_method()
        scope["account_restart"] = Mock()
        self.choice.save()
        candidate = self.choice.copy()
        candidate.edit(self.other.id, self.other.name, self.other.color, share_with="default")
        w = NS(_account_closing=False, _account_pending_registry=None, config=NS(language="ja"),
               _can_change_account=Mock(return_value=True), accounts=self.choice, close=Mock(return_value=False),
               refresh_account_menu=Mock())
        launcher = scope["account_restart"].Restart
        launcher.return_value.saved = False
        with contextlib.chdir(self.root):
            accept(w, candidate)
        launcher.assert_called_once_with(candidate)
        w.close.assert_called_once()
        launcher.return_value.finish.assert_called_once_with(False)
        self.assertEqual(Accounts(self.registry.path).active.store_id, self.other.id)

    def test_obs_stop_rechecks_running_worker(self):
        from src.obs_websocket_manager import OBSWebSocketManager
        worker = Mock()
        worker.is_alive.side_effect = [True, True, False]
        manager = NS(monitor_running=True, monitor_thread=worker, stop_event=Mock())
        for _ in range(2):
            self.assertIs(OBSWebSocketManager.stop_monitor(manager), False)
        OBSWebSocketManager.stop_monitor(manager)
        self.assertIsNone(manager.monitor_thread)


@unittest.skipUnless(sys.platform == "win32", "Windows process handles and Qt lock")
class WindowsHandoffTests(unittest.TestCase):
    def test_real_exit_during_startup(self):
        import subprocess
        root = str(Path.cwd())
        for code in ("import os; os._exit(7)", "import nonexistent_sdvx_module"):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as work, \
                    contextlib.chdir(work), ar.Handles() as h:
                registry = Accounts()
                registry.save()
                key = ar.uuid4().hex
                for name in ("ready", "cancel", "go"):
                    h.event(key, name, True)
                h.signal(h.event(key, "go"))
                with subprocess.Popen([sys.executable, "-c", "pass"]) as old:
                    _, created = h.process(old.pid)
                    old.wait(timeout=10)
                    def launch(*args):
                        script = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                                  "from src import account_restart as ar; ar.dispatch(sys.argv[1:]); " + code)
                        return subprocess.Popen([sys.executable, "-c", script, root, *args],
                                                stderr=subprocess.DEVNULL)
                    with patch.object(ar, "spawn", side_effect=launch), self.assertRaisesRegex(
                            OSError, "before startup"):
                        ar._wait(h, key, ar.fingerprint(registry.serialized()), old.pid, created,
                                 ar.time.monotonic()+30)

    def test_blocked_exit_crash_and_racing_owner(self):
        import subprocess
        for scenario in ("timeout", "crash", "race"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as root, \
                    contextlib.chdir(root), ar.Handles() as h, patch.object(ar, "spawn") as launch:
                key = ar.uuid4().hex
                ready, cancel, go = [h.event(key, name, True) for name in ("ready", "cancel", "go")]
                lock = ar.session_lock()
                self.assertTrue(lock.tryLock(0))
                with subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(int(input()))"],
                                      stdin=subprocess.PIPE, text=True) as old:
                    try:
                        _, created = h.process(old.pid)
                        h.signal(go)
                        if scenario != "timeout":
                            old.stdin.write("1\n" if scenario == "crash" else "0\n")
                            old.stdin.flush()
                        error = {"timeout": "TimeoutError", "crash": "Old process failed",
                                 "race": "Session already owned"}[scenario]
                        with patch.object(ar, "EXIT_SECONDS", .1 if scenario == "timeout" else 10):
                            with self.assertRaises(OSError) as caught:
                                ar._wait(h, key, "a"*64, old.pid, created, ar.time.monotonic()+10)
                        self.assertEqual(str(caught.exception) or type(caught.exception).__name__, error)
                        self.assertEqual(h.wait(0, ready), 0)
                        launch.assert_not_called()
                    finally:
                        lock.unlock()
                        if old.poll() is None:
                            old.kill()
