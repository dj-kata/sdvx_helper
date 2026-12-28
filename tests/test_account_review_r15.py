"""Offline Portal settings and real exit path on temporary shared stores."""
import ast
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox
from src.accounts import Accounts, DEFAULT_ID
from src.classes import clear_lamp, difficulty
from src.config import Config
from src.config_dialog import ConfigDialog
from src.portal_manager import PortalManager
from src.rival_data import RivalManager
from test_account_shutdown import load_close_method


class PortalSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        tree = ast.parse(Path("sdvx_helper.pyw").read_text(encoding="utf-8"))
        main = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
        cls.init = next(n for n in main.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.accounts = Accounts(self.root / "accounts.json")
        self.a = self.accounts.add("A", share_with=DEFAULT_ID).id
        self.b = self.accounts.add("B").id
        self.c = self.accounts.add("C", share_with=self.b).id
        self.enterContext(patch("src.config_dialog.get_local_ipv4_interfaces", return_value=[]))
        self.notice = self.enterContext(patch.object(QMessageBox, "information"))
        self.warning = self.enterContext(patch.object(QMessageBox, "warning"))
        self.enterContext(patch("src.portal_manager._signing_key_for_write", return_value="offline"))
        self.sent = []

        def server(url, **kwargs):
            self.sent.append((kwargs["headers"]["X-Auth-Token"] == "second",
                              kwargs["files"]["regist_score"][1].splitlines()[1:-1]))
            response = Mock(status_code=200)
            response.json.return_value = {"revision": 1}
            return response
        self.post = self.enterContext(patch("src.portal_manager.requests.post", side_effect=server))

    def session(self, account, token=None):
        paths = self.accounts.paths(account)
        cfg = Config(str(self.root / "config.json"), account_paths=paths)
        if token is not None:
            cfg.portal_token = token
            cfg.rivals = [dict(name="Drive", url="offline", enabled=True)]
            self.assertTrue(cfg.save_config())
        manager = PortalManager(cfg.portal_token, history_path=cfg.portal_history)
        manager.master_db = [dict(title="Song", music_id="7", charts=[dict(difficulty="EXH")])]
        rival = RivalManager(db_path=paths.rival_db)
        self.addCleanup(rival.shutdown)
        window = NS(config=cfg, portal_manager=manager, rival_manager=rival,
                    _account_closing=False, _account_pending_registry=None,
                    _mobile_url_discovery=None, _developer_play_diagnostics=None,
                    _developer_api_server=None, main_timer=Mock(), display_timer=Mock(),
                    remove_global_hotkeys=Mock(), _stop_developer_api=Mock(), obs_manager=Mock(),
                    _execute_obs_triggers=Mock(), game_overlay=Mock(), score_viewer=None,
                    result_database=Mock(), save_window_geometry=Mock(return_value=True),
                    _save_summary_image_on_exit=Mock())
        window.result_database.song_database.convert_v1_title.side_effect = str
        window.result_database.get_total_vf.return_value = 1234
        # Use the actual startup bindings without opening OBS, sockets or listeners.
        for prefix in ("self._portal_pending_results =", "self.rival_manager.load_cache("):
            stmt = next(n for n in self.init.body if ast.unparse(n).startswith(prefix))
            exec(compile(ast.Module([stmt], type_ignores=[]), "sdvx_helper.pyw", "exec"), {"self": window})
        return window

    def change(self, w, token):
        dialog = ConfigDialog(w.config, rival_manager=w.rival_manager, portal_manager=w.portal_manager)
        dialog._portal_token_edit.setText(token)
        dialog.accept()
        dialog.deleteLater()
        self.app.processEvents()

    def play(self, w, score):
        w._portal_pending_results.append(NS(title="Song", difficulty=difficulty.exhaust,
                                           score=score, exscore=1, lamp=clear_lamp.clear))

    def close(self, w):
        close, _ = load_close_method()
        close(w, Mock())
        self.assertTrue(w._account_shutdown_ok)


class PendingTests(PortalSession):
    def test_changed_destination_never_receives_previous_best(self):
        w = self.session(self.a, "first")
        self.play(w, 100)
        self.change(w, "second")
        self.close(w)
        self.assertEqual(self.sent, [])
        self.notice.assert_called_once()

    def test_change_clear_restore_only_new_bests(self):
        for i, (initial, changes) in enumerate((
                ("first", ["second"]), ("first", [""]), ("", ["second"]),
                ("first", ["second", "first"]))):
            with self.subTest(case=i):
                self.sent.clear()
                w = self.session(self.a if i % 2 else self.c, initial)
                self.play(w, 100)
                for j, token in enumerate(changes):
                    self.notice.reset_mock()
                    self.change(w, token)
                    self.notice.assert_called_once()
                    self.play(w, 200 + i * 10 + j)
                self.close(w)
                if not changes[-1]:
                    self.assertFalse(self.sent)
                else:
                    self.assertEqual(self.sent, [(changes[-1] == "second",
                                                  [f"7,EXH,{200 + i * 10 + j},1,COMP".encode()])])

    def test_failed_and_unchanged_save_keep_pending_and_history(self):
        w = self.session(self.a, "first")
        self.play(w, 100)
        self.change(w, "first")
        with patch("src.accounts.os.replace", side_effect=OSError):
            self.change(w, "second")
        self.warning.assert_called_once()
        self.notice.assert_not_called()
        self.close(w)
        self.assertEqual(self.sent, [(False, [b"7,EXH,100,1,COMP"])])
        self.assertEqual(len(self.session(DEFAULT_ID).portal_manager._get_mng().snapshot()), 1)

    def test_exit_reload_retires_pending_even_without_dialog(self):
        w = self.session(self.c, "first")
        self.play(w, 100)
        self.session(self.b, "second")
        self.close(w)
        self.assertFalse(self.sent)

    def test_explicit_full_upload_still_includes_previous_best(self):
        w = self.session(self.a, "first")
        self.play(w, 100)
        self.change(w, "second")
        w.result_database.get_all_best_results.return_value = {
            "Song": NS(title="Song", difficulty=difficulty.exhaust, best_score=100,
                       best_exscore=1, best_lamp=clear_lamp.clear)}
        w.portal_manager.upload_scores(w.result_database, upload_all=True)
        self.close(w)
        self.assertEqual(self.sent, [(True, [b"7,EXH,100,1,COMP"])])
