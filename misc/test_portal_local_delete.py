"""ローカルのみの送信履歴削除。HTTPと画面操作を模擬し、保存結果を再読込する。"""
from datetime import timedelta
from pathlib import Path
import pickle
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from misc import test_portal_distribution as fixture
from src import score_viewer


class LocalOnlyDelete(unittest.TestCase):
    def setUp(self):
        self.env = fixture.DistributionTests()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()
        fixture.stage(self.env.app)
        self.env.load_portal()
        pm = self.env.pm
        self.manager = pm.PortalManager("dummy-user-token")
        self.manager.master_db = [{"title": "Song", "music_id": "7",
                                   "charts": [{"difficulty": "EXH"}]}]
        self.env.http.post.return_value.json.return_value = {}
        for score in (9_100_000, 9_800_000):
            item = SimpleNamespace(title="Song", difficulty=pm.difficulty.exhaust,
                                   score=score, exscore=100, lamp=pm.clear_lamp.clear)
            res = self.manager.upload_scores(None, results=[item])
            self.assertEqual(res.status_code, 200)
        self.rows = self.manager.get_uploaded_scores("Song", pm.difficulty.exhaust)
        self.assertEqual([(s.revision, s.score) for s in self.rows],
                         [(-1, 9_100_000), (-1, 9_800_000)])
        self.env.http.reset_mock()

    def remove_selected(self, index, *, answer=1, on_confirm=None):
        view = Mock()
        view._pending_delete_entry = view._delete_worker = None
        view.portal_manager = self.manager
        view._portal_table.selectedItems.return_value = [Mock()]
        view._portal_table.row.return_value = index
        view._portal_table.item.return_value.data.return_value = self.rows[index]
        def confirm(*args):
            if on_confirm is not None:
                on_confirm(view)
            return answer

        dialog = SimpleNamespace(Yes=1, No=2, question=Mock(side_effect=confirm), warning=Mock())
        self.view = view
        self.dialog = dialog
        with patch.object(score_viewer, "QMessageBox", dialog):
            score_viewer.ScoreViewer._delete_portal_entry(view)
        self.assertEqual(self.env.http.mock_calls, [])
        self.assertIsNone(view._pending_delete_entry)
        self.assertIsNone(view._delete_worker)
        return [s.score for s in self.env.pm.ManageUploadedScores().scores]

    def test_delete_first(self):
        self.assertEqual(self.remove_selected(0), [9_800_000])

    def test_delete_second(self):
        self.assertEqual(self.remove_selected(1), [9_100_000])

    def test_local_confirmation(self):
        self.remove_selected(1)
        self.assertIn("ローカルの送信履歴", self.dialog.question.call_args.args[2])

    def test_stale_selection_cannot_delete_another_row(self):
        other = self.env.pm.ManageUploadedScores()
        other.delete_and_save(-1, "7", "EXH")
        self.assertEqual(self.remove_selected(0), [9_800_000])
        self.dialog.warning.assert_called_once()

    def test_same_score_different_time(self):
        copy = self.env.pm.ManageUploadedScores()
        copy.scores[1].score = copy.scores[0].score
        copy.scores[1].uploaded_at += timedelta(seconds=5)
        copy.save()
        self.rows = self.manager.get_uploaded_scores("Song", self.env.pm.difficulty.exhaust)
        self.assertEqual(self.remove_selected(1), [9_100_000])
        kept = self.env.pm.ManageUploadedScores().scores
        self.assertEqual(kept[0].uploaded_at, self.rows[0].uploaded_at)

    def test_ambiguous_rows_left_intact(self):
        self.manager._get_mng().append_and_save([self.rows[1]])
        self.assertEqual(self.remove_selected(1), [9_100_000, 9_800_000, 9_800_000])
        self.dialog.warning.assert_called_once()

    def test_cancel_preserves_disk_and_releases_guard(self):
        from src.portal_uploaded_scores import UPLOADED_SCORE_PATH
        path = Path(UPLOADED_SCORE_PATH)
        before = path.read_bytes()
        self.assertEqual(self.remove_selected(1, answer=2), [9_100_000, 9_800_000])
        self.assertEqual(path.read_bytes(), before)
        self.dialog.warning.assert_not_called()
        self.view._show_portal_uploads.assert_not_called()

    def test_failed_local_save_preserves_bytes_and_allows_retry(self):
        from src import portal_uploaded_scores as records
        path = Path(records.UPLOADED_SCORE_PATH)
        before = path.read_bytes()
        with patch.object(records.os, "replace", side_effect=OSError("synthetic replace failure")) as inject:
            self.assertEqual(self.remove_selected(1), [9_100_000, 9_800_000])
        inject.assert_called_once()
        self.dialog.warning.assert_called_once()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob(path.name + ".*.tmp")), [])
        self.assertEqual(self.remove_selected(1), [9_100_000])

    def test_unrelated_append_during_confirmation_is_retained(self):
        pm = self.env.pm
        def append_and_try_again(view):
            # Nested GUI calls during the modal dialog must not trigger deletion.
            score_viewer.ScoreViewer._delete_portal_entry(view)
            pm.ManageUploadedScores().append_and_save([
                pm.OneUploadedScore(revision=20, music_id="7", difficulty="EXH", score=9_900_000)
            ])
        self.assertEqual(self.remove_selected(1, on_confirm=append_and_try_again),
                         [9_100_000, 9_900_000])
        self.dialog.question.assert_called_once()
        self.dialog.warning.assert_not_called()

    def test_v1_pickle_without_uploaded_at_is_compatible(self):
        from src.portal_uploaded_scores import UPLOADED_SCORE_PATH
        legacy_module = ModuleType("sdvxh_classes")
        legacy = type("OneUploadedScore", (), {"__module__": legacy_module.__name__})
        legacy_module.OneUploadedScore = legacy
        entries = []
        for score in (9_100_000, 9_800_000):
            entry = legacy()
            entry.__dict__.update(revision=-1, music_id="7", difficulty="EXH",
                                  score=score, exscore=100, lamp="COMP")
            entries.append(entry)
        with patch.dict(sys.modules, {legacy_module.__name__: legacy_module}):
            Path(UPLOADED_SCORE_PATH).write_bytes(pickle.dumps(entries))
        self.rows = self.manager.get_uploaded_scores("Song", self.env.pm.difficulty.exhaust)
        self.assertEqual(len(self.rows), 2)
        self.assertFalse(hasattr(self.rows[1], "uploaded_at"))
        self.assertEqual(self.remove_selected(1), [9_100_000])
        self.dialog.warning.assert_not_called()

    def test_missing_revision_cannot_reach_direct_remote_delete(self):
        self.assertIsNone(self.manager.delete_score(-1, "7", "EXH"))
        self.assertEqual(self.env.http.mock_calls, [])
        self.assertEqual([s.score for s in self.env.pm.ManageUploadedScores().scores],
                         [9_100_000, 9_800_000])
