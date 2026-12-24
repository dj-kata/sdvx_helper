"""Atomic Portal history persistence, with only synthetic local files."""
from contextlib import chdir
import errno
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src import portal_uploaded_scores as records
from misc import test_portal_distribution as fixture


class AtomicPortalHistoryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(root))
        self.path = root / records.UPLOADED_SCORE_PATH
        self.history = records.ManageUploadedScores()
        self.history.append_and_save([records.OneUploadedScore(revision=i, music_id=str(i),
                                                               difficulty="EXH") for i in (18, 19)])

    def check(self, expected):
        self.assertEqual([s.revision for s in records.ManageUploadedScores().scores], expected)
        with self.path.open("rb") as fp:
            rows = pickle.load(fp)
        self.assertIsInstance(rows, list)
        self.assertEqual([s.revision for s in rows], expected)
        self.assertEqual(list(self.path.parent.glob(self.path.name + ".*.tmp")), [])

    def test_partial_write_and_replace_fail_preserve_previous_commit(self):
        before = self.path.read_bytes()

        def partial(rows, fp):
            fp.write(b"partial")
            raise OSError(errno.ENOSPC, "synthetic disk full")

        for module, name, side in ((records.pickle, "dump", partial),
                                   (records.os, "replace", OSError("synthetic replace failure"))):
            with self.subTest(name=name), patch.object(module, name, side_effect=side) as inject:
                with self.assertRaises(OSError):
                    self.history.delete_and_save(18, "18", "EXH")
                inject.assert_called_once()
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual([s.revision for s in self.history.scores], [18, 19])
            self.check([18, 19])
        self.history.delete_and_save(18, "18", "EXH")
        self.check([19])

    def test_stale_import_and_staged_save_cannot_restore_deleted_revision(self):
        stale = records.ManageUploadedScores()
        self.history.delete_and_save(18, "18", "EXH")
        stale.push(records.OneUploadedScore(revision=20, music_id="20", difficulty="EXH"))
        with self.assertRaises(OSError):
            stale.save()
        self.check([19])
        self.assertEqual([s.revision for s in stale.scores], [19])
        row = records.OneUploadedScore(revision=21, music_id="21", difficulty="EXH")
        self.assertEqual(stale.merge_and_save([row]), 1)
        self.assertEqual(self.history.merge_and_save([row]), 0)
        self.check([19, 21])

    def test_corrupt_existing_history_is_not_overwritten(self):
        self.path.write_bytes(b"corrupt-existing")
        with self.assertRaises(Exception):
            self.history.append_and_save([records.OneUploadedScore(revision=20)])
        self.assertEqual(self.path.read_bytes(), b"corrupt-existing")
        self.assertEqual(list(self.path.parent.glob(self.path.name + ".*.tmp")), [])

    def test_upload_200_with_failed_history_save_is_not_retried(self):
        env = fixture.DistributionTests()
        self.addCleanup(env.doCleanups)
        env.setUp()
        fixture.stage(env.app)
        env.load_portal()
        pm = env.pm
        manager = pm.PortalManager("synthetic-token")
        manager.master_db = [{"title": "Song", "music_id": "7",
                              "charts": [{"difficulty": "EXH"}]}]
        from types import SimpleNamespace
        result = SimpleNamespace(title="Song", difficulty=pm.difficulty.exhaust,
                                 score=1000, exscore=1, lamp=pm.clear_lamp.clear)
        with patch.object(records.os, "replace", side_effect=OSError("synthetic replace failure")) as inject:
            response = manager.upload_scores(None, results=[result])
        inject.assert_called_once()
        self.assertEqual(env.http.post.call_count, 1)
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.portal_history_saved, False)
        self.assertEqual(manager._get_mng().scores, [])
