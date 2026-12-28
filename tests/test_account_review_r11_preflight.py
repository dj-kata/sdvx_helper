"""R11: the read-only selected-store check uses the startup row decoder."""
import ast
import contextlib
import logging
import sqlite3
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from src.account_runtime import check_target
from src.accounts import AccountError, Accounts, DEFAULT_ID
from src.classes import clear_lamp, detect_mode, difficulty
from src.config import Config
from src.database_sqlite import SQLiteDatabase
from src.result_database import ResultDatabase

from test_account_shutdown import load_close_method

SOURCE = Path("sdvx_helper.pyw").resolve()
MUSICLIST = Path("resources/musiclistv2.sdvxh").resolve()


def load_accept_method():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
              and n.name == "_accept_account_registry")
    scope = {"logger": logging.getLogger(__name__), "AccountError": AccountError,
             "Config": Config, "check_target": check_target, "QMessageBox": Mock()}
    exec(compile(ast.Module([fn], type_ignores=[]), str(SOURCE), "exec"), scope)
    return scope["_accept_account_registry"], scope


class AccountReviewR11Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.accounts = Accounts(self.root / "accounts.json")
        self.other = self.accounts.add("別スコアストア")
        self.accounts.save()
        self.paths = self.accounts.paths(self.other.id)
        self.paths.score_db.parent.mkdir(parents=True)

    def write_rows(self, paths, *, old_schema=False, **overrides):
        path = paths.score_db
        if path.exists():
            path.unlink()
        if old_schema:
            # Legacy personal_results had all the same fields except image_path.
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute("""CREATE TABLE personal_results(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                    difficulty INTEGER NOT NULL, lamp INTEGER NOT NULL,
                    score INTEGER NOT NULL, exscore INTEGER, level INTEGER,
                    timestamp INTEGER NOT NULL, detect_mode INTEGER,
                    bestscore INTEGER, bestexscore INTEGER)""")
                db.commit()
        else:
            SQLiteDatabase(str(path)).close()
        data = {"title": "R11 fixture", "difficulty": difficulty.exhaust.value,
                "lamp": clear_lamp.clear.value, "score": 9500000, "exscore": 1000,
                "level": 17, "timestamp": 1700000000,
                "detect_mode": detect_mode.result.value, "bestscore": 9300000,
                "bestexscore": 900}
        data.update(overrides)
        with contextlib.closing(sqlite3.connect(path)) as db:
            fields = list(data)
            db.execute(f"INSERT INTO personal_results ({','.join(fields)}) "
                       f"VALUES ({','.join('?' for _ in fields)})",
                       tuple(data.values()))
            db.commit()
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
        return path

    def test_invalid_values_rejected_without_writes(self):
        for field in ("score", "exscore", "level", "timestamp", "bestscore", "bestexscore"):
            for bad in ("not numeric", sqlite3.Binary(b"\x00\xff")):
                with self.subTest(field=field, bad=bad):
                    path = self.write_rows(self.paths, **{field: bad})
                    previous = path.read_bytes()
                    for writable in (False, True):
                        with self.subTest(writable=writable):
                            with self.assertRaises(AccountError):
                                check_target(self.paths, writable=writable)
                            self.assertEqual(path.read_bytes(), previous)

    def test_invalid_switch_uses_readonly_validation_before_write_probe(self):
        path = self.write_rows(self.paths, bestscore="invalid-best")
        before = path.read_bytes()
        original_connect = sqlite3.connect
        with patch("src.account_runtime.sqlite3.connect", wraps=original_connect) as connect:
            with self.assertRaises(AccountError):
                check_target(self.paths, writable=True)
            # Even the writable-switch preflight validates through a
            # read-only URI first. Invalid data must not reach the RW probe.
            connect.assert_called_once_with(path.resolve().as_uri() + "?mode=ro", uri=True)
        self.assertEqual(path.read_bytes(), before)

    def test_fractional_integer_fields_and_invalid_timestamp_rejected(self):
        for field, bad in [(f, 17.25) for f in
                           ("score", "exscore", "level", "bestscore", "bestexscore")] + [
                               ("timestamp", 2**63 - 1), ("timestamp", float("inf")),
                           ]:
            with self.subTest(field=field, bad=bad):
                path = self.write_rows(self.paths, **{field: bad})
                before = path.read_bytes()
                with self.assertRaises(AccountError):
                    check_target(self.paths)
                self.assertEqual(path.read_bytes(), before)

    def test_invalid_text_and_enums_rejected(self):
        for field, value in (("title", sqlite3.Binary(b"\x01")), ("image_path", sqlite3.Binary(b"abc")),
                             ("difficulty", 99), ("lamp", 99), ("detect_mode", 99)):
            with self.subTest(field=field):
                path = self.write_rows(self.paths, **{field: value})
                before = path.read_bytes()
                with self.assertRaises(AccountError):
                    check_target(self.paths)
                self.assertEqual(path.read_bytes(), before)

    def test_startup_decoder_rejects_invalid_optional_values(self):
        # The same decoder must be used even if the preflight is bypassed
        # (direct ResultDatabase startup). Some malformed optional fields
        # did not fail until they were used/displayed later.
        with contextlib.chdir(self.root), patch("src.songinfo._MUSICLIST_V2_PATH", MUSICLIST):
            for field in ("score", "exscore", "level", "timestamp", "bestscore", "bestexscore"):
                with self.subTest(field=field):
                    self.write_rows(self.paths, **{field: "broken"})
                    with contextlib.ExitStack() as cleanup:
                        try:
                            db = ResultDatabase(account_paths=self.paths, start_services=False)
                        except (ValueError, TypeError):
                            continue
                        cleanup.callback(db.shutdown)
                        self.fail(f"Malformed {field} accepted at startup")

    def test_valid_old_layout_and_nulls_remain_compatible(self):
        path = self.write_rows(self.paths, old_schema=True, title="日本語曲",
                               score="0", level=None, exscore=None, detect_mode=None,
                               timestamp=1700000000.25, bestscore=None, bestexscore=None)
        before = path.read_bytes()
        for writable in (False, True):
            check_target(self.paths, writable=writable)
            self.assertEqual(path.read_bytes(), before)
        with contextlib.chdir(self.root), patch("src.songinfo._MUSICLIST_V2_PATH", MUSICLIST):
            db = ResultDatabase(account_paths=self.paths, start_services=False)
            try:
                [row] = db.results
                self.assertEqual(row.title, "日本語曲")
                self.assertEqual(row.score, 0)
                self.assertEqual(row.timestamp, 1700000000.25)
                for attr in ("level", "exscore", "detect_mode", "bestscore", "bestexscore", "image_path"):
                    self.assertIsNone(getattr(row, attr))
            finally:
                db.shutdown()

    def test_invalid_switch_keeps_registry_and_old_db_restartable(self):
        bad = self.write_rows(self.paths, score="invalid-score")
        old_paths = self.accounts.paths(DEFAULT_ID)
        old = self.write_rows(old_paths, score=9800000)
        before = self.accounts.path.read_bytes()
        old_before, bad_before = old.read_bytes(), bad.read_bytes()
        accept, accept_scope = load_accept_method()
        close, close_scope = load_close_method()
        choice = self.accounts.copy()
        choice.select(self.other.id)
        window = NS(
            accounts=self.accounts, _can_change_account=Mock(return_value=True),
            _account_pending_registry=None, _account_closing=False,
            _mobile_url_discovery=None, _developer_play_diagnostics=None,
            _developer_api_server=None, _portal_pending_results=[], score_viewer=None,
            main_timer=Mock(), display_timer=Mock(), remove_global_hotkeys=Mock(),
            _stop_developer_api=Mock(), config=Mock(csv_export_path="", portal_token="", language="en"),
            obs_manager=Mock(), portal_manager=Mock(), _execute_obs_triggers=Mock(),
            game_overlay=Mock(), rival_manager=Mock(), result_database=Mock(),
            save_window_geometry=Mock(return_value=True), _save_summary_image_on_exit=Mock(),
            refresh_account_menu=Mock(),
        )
        event = Mock()
        def close_window():
            close(window, event)
            return event.accept.called
        window.close = Mock(side_effect=close_window)
        with contextlib.chdir(self.root), patch("src.songinfo._MUSICLIST_V2_PATH", MUSICLIST):
            accept(window, choice)
            # Actual account-switch code must fail before old-session close.
            window.close.assert_not_called()
            accept_scope["QMessageBox"].warning.assert_called_once()
            close_scope["QMessageBox"].warning.assert_not_called()
            self.assertIsNone(window._account_pending_registry)
            self.assertEqual(self.accounts.path.read_bytes(), before)
            self.assertEqual(old.read_bytes(), old_before)
            self.assertEqual(bad.read_bytes(), bad_before)
            selected = Accounts(self.accounts.path)
            self.assertEqual(selected.active_id, DEFAULT_ID)
            check_target(selected.paths())
            db = ResultDatabase(account_paths=selected.paths(), start_services=False)
            try:
                self.assertEqual([r.score for r in db.results], [9800000])
            finally:
                db.shutdown()


if __name__ == "__main__":
    unittest.main()
