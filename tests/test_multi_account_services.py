"""Account-local service persistence, no real Portal/rival requests."""
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import bz2
import pickle
import unittest

from src.classes import clear_lamp
from src.portal_manager import PortalManager
from src.portal_uploaded_scores import ManageUploadedScores, OneUploadedScore
from src.rival_data import RivalData, RivalManager, RivalScoreEntry


class AccountServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))

    def test_portal_histories_do_not_follow_shared_score_store(self):
        # The profiles A and default may use the same score store but their
        # Portal history/revisions identify different service accounts.
        default = PortalManager("synthetic-default")
        other_path = self.root / "accounts" / "a" / "uploaded_score.pkl"
        a = PortalManager("synthetic-a", history_path=other_path)
        default_entry = OneUploadedScore(revision=3, music_id="7",
                                         difficulty="EXH", score=101)
        a_entry = OneUploadedScore(revision=3, music_id="7",
                                   difficulty="EXH", score=202)
        default._get_mng().append_and_save([default_entry])
        a._get_mng().append_and_save([a_entry])
        self.assertEqual([r.score for r in ManageUploadedScores().snapshot()], [101])
        self.assertEqual([r.score for r in ManageUploadedScores(other_path).snapshot()], [202])
        a._get_mng().delete_and_save(3, "7", "EXH")
        self.assertEqual(a._get_mng().snapshot(), [])
        self.assertEqual([r.score for r in default._get_mng().snapshot()], [101])
        self.assertEqual([r.score for r in ManageUploadedScores().snapshot()], [101])
        self.assertTrue(other_path.is_file())

    def test_portal_history_failure_cannot_redirect_to_default(self):
        old = ManageUploadedScores()
        old.append_and_save([OneUploadedScore(revision=1)])
        target = self.root / "accounts" / "a" / "uploaded_score.pkl"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"corrupt existing history")
        other = ManageUploadedScores(target)
        with self.assertRaises(Exception):
            other.append_and_save([OneUploadedScore(revision=2)])
        self.assertEqual(target.read_bytes(), b"corrupt existing history")
        self.assertEqual([r.revision for r in old.snapshot()], [1])

    def test_portal_unconfigured_account_cannot_send(self):
        manager = PortalManager(history_path=self.root / "accounts" / "a" / "uploaded_score.pkl")
        with patch("src.portal_manager.requests.post") as send:
            self.assertIsNone(manager.upload_scores(None, results=[]))
            self.assertIsNone(manager.delete_score(3, "7", "EXH"))
        send.assert_not_called()

    def test_rival_same_name_cache_isolated_and_default_unchanged(self):
        default = RivalManager()
        self.addCleanup(default.shutdown)
        other_path = self.root / "accounts" / "a" / "rivals.db"
        a = RivalManager(db_path=other_path)
        self.addCleanup(a.shutdown)
        def seed(manager, score):
            manager.db.upsert_rival_score("same-name", "song", "EXH",
                                          score, clear_lamp.clear.value, None, "csv")
            manager.db.commit()
        seed(default, 101)
        seed(a, 202)
        cfg = [{"name": "same-name", "url": "offline-fixture"}]
        for manager, score in ((default, 101), (a, 202)):
            manager.load_cache(cfg, include_portal=False)
            self.assertEqual(manager.rivals[0].scores[("song", "EXH")].score, score)
        a.delete_cached_rival("same-name")
        default.load_cache(cfg, include_portal=False)
        self.assertEqual(default.rivals[0].scores[("song", "EXH")].score, 101)
        self.assertEqual(a.rivals, [])
        self.assertTrue(other_path.is_file())

    def test_legacy_rival_migration_only_default(self):
        old = Path(RivalManager.CACHE_PATH)
        old.parent.mkdir()
        data = RivalData("legacy")
        item = RivalScoreEntry()
        item.score = 303
        item.exscore = None
        item.lamp = clear_lamp.clear
        data.scores[("song", "EXH")] = item
        with bz2.BZ2File(old, "wb") as stream:
            pickle.dump([data], stream)
        a = RivalManager(db_path=self.root / "accounts" / "a" / "rivals.db")
        self.addCleanup(a.shutdown)
        a.load_cache()
        self.assertEqual(a.rivals, [])
        self.assertTrue(old.is_file())
        default = RivalManager()
        self.addCleanup(default.shutdown)
        default.load_cache()
        self.assertEqual(default.rivals[0].scores[("song", "EXH")].score, 303)
        self.assertFalse(old.exists())
        self.assertTrue(Path(str(old) + ".bak").is_file())

    def test_late_rival_result_cannot_write_after_stop(self):
        a = RivalManager(db_path=self.root / "accounts" / "a" / "rivals.db")
        self.addCleanup(a.shutdown)
        worker = Mock()
        worker.isRunning.return_value = True
        worker.wait.side_effect = [False, True]
        a._worker = worker
        self.assertFalse(a.shutdown())
        worker.cancel.assert_called_once()
        with patch.object(a, "_save_cache") as save:
            a._on_fetch_finished([RivalData("late")])
            a.start_fetch([])
        save.assert_not_called()
        self.assertEqual(a.rivals, [])
        self.assertTrue(a.shutdown())
        self.assertTrue(a.shutdown())


if __name__ == "__main__":
    unittest.main()
