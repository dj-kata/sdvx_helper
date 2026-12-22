"""Headless review of PR #64. Run from the repository root with project dependencies.

Synthetic frames only. Qt widgets and external writes are replaced at their boundaries.
Use actual select classification, app dispatch and viewer state transitions.
"""

import ast
import logging
import time
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from src.classes import clear_lamp, detect_mode, difficulty
from src.funcs import calc_chart_id
from tests import test_select_hybrid as scenarios

logger = logging.getLogger("pr64.tests")
logger.addHandler(logging.NullHandler())
logger.propagate = False
QMessageBox = MagicMock()
post_hash = Mock()


def methods(file, cls, names):
    tree = ast.parse(Path(file).read_text(encoding="utf-8"))
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    parts = [
        n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name in names
    ]
    assert len(parts) == len(names)
    for node in parts:
        node.decorator_list = []
    node = ast.Module(
        [ast.ImportFrom("__future__", [ast.alias("annotations")], 0), *parts], []
    )
    scope = {
        **globals(),
        "calc_chart_id": calc_chart_id,
        "traceback": traceback,
        "OneResult": dict,
        "post_missing_hash_from_edit": post_hash,
    }
    exec(compile(ast.fix_missing_locations(node), file, "exec"), scope)  # noqa: S102 - local UI methods only
    return type(cls, (), {name: scope[name] for name in names})


Main = methods(
    "sdvx_helper.pyw",
    "MainWindow",
    ["_process_select", "register_select_score_from_hotkey", "_hold_select"],
)
Viewer = methods(
    "src/score_viewer.py",
    "ScoreViewer",
    [
        "update_select_data",
        "_reset_auto_register_guard",
        "_get_effective_title",
        "_try_auto_register",
        "_on_edit_add_clicked",
        "_do_register",
        "register_current_select_score",
    ],
)


class HeldCases(unittest.TestCase):
    def setUp(self):
        QMessageBox.reset_mock(return_value=True, side_effect=True)
        QMessageBox.Yes, QMessageBox.No = 1, 2
        QMessageBox.question.return_value = QMessageBox.No
        dep = scenarios.HybridTests()
        self.addCleanup(dep.doCleanups)
        dep.setUp()
        dep.set_refs({dep.b: 32, dep.other: 82})
        dep.group()
        dep.reload()
        sr = dep.c.reader
        self.sr = sr
        sr._read_lamp_from_select = Mock(return_value=clear_lamp.clear)
        sr._read_digits_as_int = Mock(
            side_effect=lambda *a, **kw: 9000000 if kw.get("threshold") == 12 else 2000
        )
        self.app = app = Main()
        app.current_mode = detect_mode.select
        app.screen_reader = sr
        app.statusBar = MagicMock()
        app.current_title = "C"
        app.current_diff = difficulty.novice
        app._last_select_cursong_key = ("C", difficulty.novice)
        self.view = view = Viewer()
        app.score_viewer = view
        view.isVisible = Mock(return_value=True)
        view._edit_mode_cb = MagicMock()
        view._edit_mode_cb.isChecked.return_value = True
        view._edit_autoregister_cb = MagicMock()
        view._edit_autoregister_cb.isChecked.return_value = True
        view._edit_lamp_combo = MagicMock()
        view._edit_lamp_combo.currentData.return_value = clear_lamp.clear
        view._edit_search_edit = MagicMock()
        view._edit_autofill_title = "C"
        self.sel = []
        view._edit_candidate_list = SimpleNamespace(
            clearSelection=self.sel.clear, selectedItems=lambda: self.sel
        )
        view._render_edit_data = Mock()
        view._edit_data = {
            "title": "C",
            "diff": difficulty.novice,
            "score": 9100000,
            "exscore": 2000,
            "lamp": clear_lamp.clear,
            "held": False,
        }
        view._last_auto_registered = None
        view._last_auto_attempted = None
        view._last_auto_no_update = None
        view._last_auto_attempted_at = 0.0
        view._auto_register_min_interval_sec = 0
        view._auto_register_retry_timer = MagicMock()
        view._is_auto_register_update = Mock(return_value=True)
        view._do_register = Mock(return_value=True)
        view.result_database = SimpleNamespace(song_database=dep.c.songs)

    def manual_a(self):
        self.app._process_select()
        self.assertTrue(self.sr.select_held)
        self.sel.append(SimpleNamespace(text=lambda: "A"))
        self.view._edit_lamp_user_selected = True

    def test_control_hold_suppresses_retry_and_hotkey(self):
        self.manual_a()
        self.app.register_select_score_from_hotkey()
        self.view._try_auto_register()
        self.assertFalse(self.view.register_current_select_score())
        self.view._do_register.assert_not_called()
        self.assertIsNone(self.app.current_title)

    def test_control_manual_correction_is_possible(self):
        self.manual_a()
        self.view._on_edit_add_clicked()
        self.view._do_register.assert_called_once()
        self.assertEqual(self.view._do_register.call_args.args[0], "A")

    def test_r8_manual_selection_survives_jacket_border_noise(self):
        self.manual_a()
        # Inside the cached 352x352 jacket, outside the 16x16 input region.
        self.sr._img.putpixel((95, 243), (1, 1, 1))
        self.app._process_select()
        self.assertTrue(self.sr.select_held)
        self.view._on_edit_add_clicked()
        self.view._do_register.assert_called_once()
        self.assertTrue(self.view._edit_lamp_user_selected)
        QMessageBox.question.assert_not_called()

    def test_r8_different_song_with_same_art_and_scores_needs_reselection(self):
        self.manual_a()
        # Both title areas change for a different song in the same group.
        # The jacket, difficulty, lamp, and two scores are identical.
        self.sr._img.paste("white", (148, 912, 532, 980))
        self.sr._img.paste("white", (648, 1002, 1056, 1044))
        self.app._process_select()
        self.assertTrue(self.sr.select_held)
        self.view._on_edit_add_clicked()
        self.view._do_register.assert_not_called()

        QMessageBox.question.assert_called_once()

    def test_scrolling_preserves_corrections_until_explicit_confirmation(self):
        self.manual_a()
        self.view._edit_lamp_combo.currentData.return_value = clear_lamp.exc
        initial = self.sr._img.copy()
        for x in (320, 300, 280):
            self.sr._img = initial.copy()
            self.sr._img.paste("white", (x, 919, x + 60, 940))
            self.app._process_select()
        # A full scroll cycle must not undo the confirmation requirement.
        self.sr._img = initial
        self.app._process_select()
        self.assertEqual(self.view._get_effective_title(), "A")
        self.assertTrue(self.view._edit_lamp_user_selected)
        self.view._on_edit_add_clicked()
        self.view._do_register.assert_not_called()
        question = QMessageBox.question.call_args.args
        self.assertEqual(question[-1], QMessageBox.No)
        for field in ("A", "NOV", "9000000", "2000", str(clear_lamp.exc)):
            self.assertIn(field, question[2])
        QMessageBox.question.return_value = QMessageBox.Yes
        self.view._on_edit_add_clicked()
        self.view._do_register.assert_called_once_with(
            "A", difficulty.novice, 9000000, 2000, clear_lamp.exc
        )
        self.assertFalse(self.sel)

    def test_confirmed_manual_add_never_posts_held_hash(self):
        self.manual_a()
        post_hash.reset_mock()
        del self.view._do_register
        self.view.result_database.add = Mock(return_value=True)
        self.view._refresh_song_row = Mock()
        self.view.statusBar = MagicMock()
        self.view.app_version = "test"
        self.view._on_edit_add_clicked()
        self.view.result_database.add.assert_called_once()
        post_hash.assert_not_called()

    def test_score_changes_while_confirming(self):
        self.manual_a()
        self.sr._img.paste("white", (648, 1002, 1056, 1044))
        self.app._process_select()

        def change_target(*args):
            self.sr._read_digits_as_int.side_effect = lambda *a, **kw: 1234567
            self.app._process_select()
            return QMessageBox.Yes

        QMessageBox.question.side_effect = change_target
        self.view._on_edit_add_clicked()
        self.view._do_register.assert_not_called()
        self.assertFalse(self.sel)

    def check_late_failure(self, read):
        # Simulate the timer already waiting to register the previous chart C.
        self.view._last_auto_attempted_at = time.monotonic()
        self.view._auto_register_min_interval_sec = 5
        timer = self.view._auto_register_retry_timer
        timer.isActive.return_value = False
        self.view._try_auto_register()
        timer.start.assert_called_once()
        timer.stop.reset_mock()
        with (
            patch.object(
                self.sr, "_read_digits_as_int", side_effect=ValueError("injected")
            ),
            patch("src.screen_reader.logger.error"),
        ):
            read()
        self.assertTrue(self.sr.select_held)
        # A queued timeout can still reach the handler, even after stop().
        self.view._auto_register_min_interval_sec = 0
        self.view._try_auto_register()
        self.view._do_register.assert_not_called()
        self.assertIsNone(self.app.current_title)
        self.assertIsNone(self.app.current_diff)
        self.assertIsNone(self.app._last_select_cursong_key)
        self.assertTrue(timer.stop.called)
        self.assertTrue(self.view._edit_data["held"])
        for key in ("title", "diff", "score", "exscore", "lamp", "jacket_img"):
            self.assertIsNone(self.view._edit_data[key])
        self.app._process_select()
        self.assertEqual(self.view._edit_data["score"], 9000000)
        self.view._do_register.assert_not_called()

    def test_hidden_poll_failure(self):
        self.view.isVisible.return_value = False
        self.check_late_failure(self.app._process_select)

    def test_hidden_hotkey_failure(self):
        self.view.isVisible.return_value = False
        self.check_late_failure(self.app.register_select_score_from_hotkey)

    def test_hold_does_not_leak_into_failed_read_or_release(self):
        self.manual_a()
        with patch.object(self.sr, "_img", None):
            self.assertIsNone(self.sr.read_from_select())
            self.assertFalse(self.sr.select_held)
            self.assertIsNone(self.sr.select_edit_token)
        self.view._edit_autoregister_cb.isChecked.return_value = False
        with patch.dict("os.environ", SDVXH_SELECT_MODE="legacy"):
            self.sr._song_db.load()
            self.app.song_database = self.sr._song_db
            self.app._write_obs_text = Mock()
            self.app.result_database = MagicMock()
            self.app.start_time_with_offset = 0
            self.app._broadcast_nowplaying = Mock()
            self.app._process_select()
        self.assertFalse(self.sr.select_held)
        self.assertFalse(self.view._edit_data["held"])
        self.assertFalse(self.sel)
        self.assertEqual(self.app.current_title, "A")

    def test_r9_held_then_score_failure_in_normal_poll(self):
        self.check_late_failure(self.app._process_select)

    def test_r9_held_then_score_failure_in_hotkey(self):
        self.check_late_failure(self.app.register_select_score_from_hotkey)


if __name__ == "__main__":
    unittest.main(verbosity=2)
