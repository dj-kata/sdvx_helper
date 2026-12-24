"""Portal requests use isolated bytes; GUI allows only one deletion at a time."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from misc import test_portal_distribution as fixture
from src.score_viewer import ScoreViewer


class PortalParallelTests(unittest.TestCase):
    def test_reverse_responses_keep_actual_failed_revision(self):
        env = fixture.DistributionTests()
        self.addCleanup(env.doCleanups)
        env.setUp()
        fixture.stage(env.app)
        env.load_portal()
        pm = env.pm
        manager = pm.PortalManager("synthetic-token")
        h = manager._get_mng()
        for rev in (18, 19):
            h.push(pm.OneUploadedScore(revision=rev, music_id="7", difficulty="EXH"))
        h.save()
        first_entered = threading.Event()
        second_done = threading.Event()
        sent, statuses, errors = [], {}, []

        def server(url, **kw):
            name, data = kw["files"]["modify"]
            rev = int(data.splitlines()[0])
            sent.append((rev, name))
            if rev == 18:
                first_entered.set()
                if not second_done.wait(4):
                    raise RuntimeError("second request did not complete")
            return SimpleNamespace(status_code=200 if rev == 19 else 404)

        def request(rev):
            try:
                statuses[rev] = manager.delete_score(rev, "7", "EXH").status_code
            except Exception as exc:
                errors.append(exc)
            finally:
                if rev == 19:
                    second_done.set()

        env.http.post.side_effect = server
        t1 = threading.Thread(target=request, args=(18,))
        t2 = threading.Thread(target=request, args=(19,))
        t1.start()
        try:
            self.assertTrue(first_entered.wait(3))
            t2.start()
            t2.join(5)
        finally:
            second_done.set()
            t1.join(5)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(sent, [(18, "out/portal_modify.csv"), (19, "out/portal_modify.csv")])
        self.assertEqual(statuses, {18: 404, 19: 200})
        self.assertEqual([s.revision for s in pm.ManageUploadedScores().scores], [18])

    def test_viewer_selection_cannot_restart_busy_delete(self):
        view = Mock()
        view._pending_delete_entry = SimpleNamespace(revision=18)
        view._delete_worker = Mock()
        view._portal_table.selectedItems.return_value = [Mock()]
        ScoreViewer._refresh_portal_delete_button(view)
        view._portal_del_btn.setEnabled.assert_called_once_with(False)
        with patch("src.score_viewer.QMessageBox.question") as ask:
            ScoreViewer._delete_portal_entry(view)
            ask.assert_not_called()
        view._pending_delete_entry = view._delete_worker = None
        ScoreViewer._refresh_portal_delete_button(view)
        view._portal_del_btn.setEnabled.assert_called_with(True)
