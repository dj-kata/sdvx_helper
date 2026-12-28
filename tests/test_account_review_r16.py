"""Portal rival ownership with real SQLite and simulated fetches."""
import threading
from unittest.mock import patch

from src.accounts import DEFAULT_ID
from src.config_dialog import ConfigDialog
from src.websocket_server import DataWebSocketServer
from src.rival_data import RivalData, RivalScoreEntry
from test_account_review_r15 import PortalSession


def rival(name, source):
    row = RivalData(name, source)
    row.scores[("Song", "EXH")] = RivalScoreEntry()
    return row


class RivalTests(PortalSession):
    def seed(self, w):
        w.rival_manager._on_fetch_finished([rival("Drive", "csv"), rival("Old", "portal")])
        self.assertEqual(set(w.rival_manager.rival_names), {"Old", "Drive"})

    def test_changed_destination_clears_memory(self):
        w = self.session(self.c, "first")
        self.seed(w)
        self.change(w, "second")
        self.assertEqual(w.rival_manager.rival_names, ["Drive"])

    def test_offline_restart_after_change(self):
        w = self.session(self.c, "first")
        self.seed(w)
        self.change(w, "second")
        self.close(w)
        self.assertEqual(self.session(self.b).rival_manager.rival_names, ["Drive"])

    def test_unchanged_and_failed_save_preserve_cache_then_revoke(self):
        w = self.session(self.a, "first")
        self.seed(w)
        epoch = w.config.portal_rival_epoch
        self.change(w, "first")
        with patch("src.accounts.os.replace", side_effect=OSError):
            self.change(w, "second")
        self.assertEqual(epoch, w.config.portal_rival_epoch)
        self.assertEqual(set(w.rival_manager.rival_names), {"Old", "Drive"})
        self.close(w)
        w = self.session(DEFAULT_ID)
        self.assertEqual(set(w.rival_manager.rival_names), {"Old", "Drive"})
        self.change(w, "")
        self.assertEqual(w.rival_manager.rival_names, ["Drive"])
        self.close(w)
        w = self.session(self.a)
        self.assertEqual(w.rival_manager.rival_names, ["Drive"])
        self.change(w, "second")
        self.assertEqual(w.rival_manager.rival_names, ["Drive"])

    def test_failed_cleanup_and_restart_do_not_relabel_old_cache(self):
        other = self.session(self.c, "second")
        self.seed(other)
        self.close(other)
        w = self.session(DEFAULT_ID, "first")
        self.seed(w)
        old = w.config.portal_rival_epoch
        with patch.object(w.rival_manager.db, "commit", side_effect=OSError):
            self.change(w, "second")
            self.change(w, "first")
        self.assertNotEqual(old, w.config.portal_rival_epoch)
        self.assertTrue(w.rival_manager.db.get_rival_scores("Old"))
        self.close(w)
        with patch("src.rival_data.RivalManager._delete_stale_cache_rows", return_value=False):
            restarted = self.session(self.a)
            self.assertEqual(restarted.rival_manager.rival_names, ["Drive"])
        self.assertEqual(set(self.session(self.b).rival_manager.rival_names), {"Old", "Drive"})

    def test_pre_upgrade_untagged_portal_rows_are_not_trusted(self):
        w = self.session(self.b, "first")
        self.seed(w)
        w.rival_manager.db.execute("UPDATE rival_scores SET portal_epoch=NULL")
        w.rival_manager.db.commit()
        self.close(w)
        self.assertEqual(self.session(self.c).rival_manager.rival_names, ["Drive"])

    def test_delayed_worker_and_offline_refresh(self):
        w = self.session(self.c, "first")
        self.seed(w)
        manager = w.rival_manager
        started, release = threading.Event(), threading.Event()

        def delayed():
            started.set()
            release.wait(5)
            return {"Late": [dict(title="Song", difficulty="EXH", score=123)]}

        with patch("src.rival_data.RivalFetchWorker._fetch_one_csv",
                   return_value=rival("Drive", "csv")):
            manager.start_fetch(w.config.rivals, delayed)
            worker = manager._worker
            try:
                self.assertTrue(started.wait(3))
                # Force a response even when cancellation cannot stop the request.
                with patch.object(worker, "cancel"):
                    self.change(w, "second")
            finally:
                release.set()
                self.assertTrue(worker.wait(5000))
            self.app.processEvents()
            self.assertEqual(manager.rival_names, ["Drive"])
            self.assertFalse(manager.db.get_rival_scores("Late"))

        self.post.side_effect = OSError("offline")
        with patch("src.rival_data.RivalFetchWorker._fetch_one_csv", side_effect=OSError):
            manager.start_fetch(w.config.rivals, w.portal_manager.get_rivals)
            self.assertTrue(manager._worker.wait(5000))
            self.app.processEvents()
        self.assertEqual(manager.rival_names, ["Drive"])
        self.assertTrue(manager.get_all_scores("Song", "EXH"))
        self.close(w)
        self.assertEqual(self.session(self.b).rival_manager.rival_names, ["Drive"])

    def test_queued_completion_after_clear_and_new_fetch(self):
        w = self.session(self.a, "first")
        self.seed(w)
        manager = w.rival_manager
        with patch("src.rival_data.RivalFetchWorker._fetch_one_csv",
                   return_value=rival("Drive", "csv")):
            manager.start_fetch(w.config.rivals, lambda: {"Late": []})
            self.assertTrue(manager._worker.wait(5000))
            self.change(w, "")
            self.assertEqual(manager.rival_names, ["Drive"])
            self.change(w, "second")
            manager.start_fetch(w.config.rivals, lambda: {
                "New": [dict(title="Song", difficulty="EXH", score=222)]})
            self.assertTrue(manager._worker.wait(5000))
            self.app.processEvents()
        self.assertEqual(set(manager.rival_names), {"Drive", "New"})
        self.close(w)
        self.assertEqual(set(self.session(DEFAULT_ID).rival_manager.rival_names), {"Drive", "New"})

    def test_retained_overlay_drops_only_portal_rows(self):
        w = self.session(self.a, "first")
        server = w.result_database.ws_server = DataWebSocketServer()
        server.cursong_data = dict(title="Song", rival_items=[
            {"is_me": True}, {"source": "portal"}, {"source": "csv"}])
        dialog = ConfigDialog(w.config, w.result_database, w.rival_manager, w.portal_manager)
        dialog._portal_token_edit.setText("second")
        dialog.accept()
        dialog.deleteLater()
        self.assertEqual(server.cursong_data, dict(title="Song", rival_items=[
            {"is_me": True}, {"source": "csv"}]))
