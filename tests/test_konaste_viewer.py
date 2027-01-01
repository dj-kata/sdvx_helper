"""Exercise the real score rows and refresh path without launching a GUI."""
from contextlib import chdir
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.classes import clear_lamp, detect_mode, difficulty
from src.konaste import EVERLASTING
from src.result_database import ResultDatabase
from src.score_viewer import ScoreViewer, Qt


class TableHarness:
    refresh_data = ScoreViewer.refresh_data
    _make_refresh_signature = ScoreViewer._make_refresh_signature
    _populate_score_table = ScoreViewer._populate_score_table
    _set_score_row = ScoreViewer._set_score_row

    def __init__(self, database):
        self.result_database = database
        self.portal_manager = None
        self._refreshing = False
        self._refresh_signature = None
        self._refresh_btn = Mock()
        self.statusBar = Mock()
        self.setUpdatesEnabled = Mock()
        self._refresh_rival_combo = Mock()
        self._apply_filter = Mock()
        self._sort_col = self._COL_VF
        self._sort_order = Qt.DescendingOrder
        self.cells = {}
        self._score_table = Mock()
        self._score_table.clearContents.side_effect = self.cells.clear
        self._score_table.setItem.side_effect = lambda r, c, item: self.cells.update({(r, c): item})

    def __getattr__(self, name):
        if name.startswith("_COL_"):
            return getattr(ScoreViewer, name)
        raise AttributeError(name)

    def rows(self):
        return [
            (cell.text(), self.cells[r, self._COL_LV].text(), bool(cell.data(Qt.UserRole + 1)))
            for (r, c), cell in self.cells.items() if c == self._COL_TITLE
        ]


class ViewerTest(unittest.TestCase):
    def test_refresh_mixed_pending(self):
        master = Path(__file__).resolve().parents[1] / "resources/musiclistv3.sdvxh"
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path("log").mkdir()
        self.enterContext(patch("src.songinfo._MUSICLIST_V3_PATH", master))
        self.enterContext(patch("src.score_viewer.QApplication"))
        error = self.enterContext(patch("src.score_viewer.logger.error"))
        db = ResultDatabase(start_services=False)
        self.addCleanup(db.shutdown)
        db.rival_results = {}  # background rival service disabled
        viewer = TableHarness(db)
        for size in range(1, 4):
            for levels in combinations((19, 20, None), size):
                with self.subTest(levels=levels):
                    db.db.execute("DELETE FROM personal_results")
                    for title, diff, level in [
                        ("Verse IV", difficulty.exhaust, 17),
                        *((EVERLASTING, difficulty.maximum, lv) for lv in levels),
                    ]:
                        db.db.execute(
                            "INSERT INTO personal_results(title,difficulty,level,score,exscore,lamp,timestamp,detect_mode) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (title, diff.value, level, 9900000, 123, clear_lamp.clear.value,
                             1700000000, detect_mode.result.value),
                        )
                    db.db.commit()
                    db.load()
                    original = [tuple(r) for r in db.db.get_all_personal_results()]
                    before = viewer._refresh_signature
                    error.reset_mock()
                    viewer.refresh_data()
                    error.assert_not_called()
                    self.assertNotEqual(before, viewer._refresh_signature)
                    expected = [("Verse IV", "17", False)] + [
                        (EVERLASTING, str(lv or ""), lv != 19) for lv in levels
                    ]
                    self.assertCountEqual(viewer.rows(), expected)
                    viewer.refresh_data()
                    error.assert_not_called()
                    self.assertIn("データ変更なし", viewer.statusBar().showMessage.call_args.args[0])
                    self.assertCountEqual(viewer.rows(), expected)
                    self.assertEqual(original, [tuple(r) for r in db.db.get_all_personal_results()])

    def test_signature_distinguishes_keys_even_with_identical_stats(self):
        from src.result import OneBestData

        viewer = TableHarness(None)
        best = OneBestData()
        chart = (EVERLASTING, difficulty.maximum)
        keys = (chart, chart + (None,), chart + (0,), chart + (-1,), chart + (20,))
        signatures = {
            viewer._make_refresh_signature({key: best}, {}, {}, [], [], 0)
            for key in keys
        }
        self.assertEqual(len(signatures), len(keys))
