"""R3とR1の統合テスト。#67 のルートで python -B -m unittest -v review_cleanup_state
外部通信はすべてモック。旧ファイル・同梱データは一時フォルダで作るテスト用の値のみ。
"""
import importlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from misc import test_portal_cleanup as fixture
import src


class CleanupState(unittest.TestCase):
    def setUp(self):
        self.env = fixture.PortalCleanupTests()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()
        self.assertEqual(Path.cwd().resolve(), self.env.app.parent.resolve())
        self.resource = self.env.client.read_bytes()
        self.http = Mock()
        self.http.post.return_value.status_code = 403
        self.http.post.return_value.text = ""
        self.enterContext(patch.dict(os.environ, {"maya2_key": "other-dummy-setting"}))
        self.enterContext(patch.dict(vars(src)))
        self.enterContext(patch.dict(sys.modules, {
            "src.portal_secret": None, "requests": self.http,
            "src.logger": SimpleNamespace(get_logger=lambda name: Mock()),
        }))
        for name in ("src.portal_manager", "src.portal_cleanup", "src.portal_distribution"):
            sys.modules.pop(name, None)
            vars(src).pop(name.split(".")[-1], None)

    def start(self, initially_present=False):
        if not initially_present:
            self.env.client.unlink()
        # sdvx_helper.pyw の import 順序を再現する。
        self.cleanup = importlib.import_module("src.portal_cleanup")
        self.pm = importlib.import_module("src.portal_manager")

    def requests_made(self):
        manager = self.pm.PortalManager("dummy-user-token")
        manager.master_db = [{"title":"Dummy", "music_id":"7", "charts":[{"difficulty":"EXH"}]}]
        item = SimpleNamespace(title="Dummy", difficulty=self.pm.difficulty.exhaust,
                               score=1000, exscore=1, lamp=self.pm.clear_lamp.clear)
        self.http.reset_mock()
        manager.upload_scores(None, results=[item])
        manager.delete_score(18, "7", "EXH")
        return self.http.post.call_count

    def test_initially_absent_and_stays_absent(self):
        self.start()
        self.assertFalse(self.cleanup.cleanup_legacy_portal_file())
        self.assertTrue(self.env.old.is_file())
        self.assertEqual(self.requests_made(), 2)

    def test_detected_at_import(self):
        self.start(initially_present=True)
        self.assertTrue(self.cleanup.cleanup_legacy_portal_file())
        self.env.client.unlink()
        self.assertEqual(self.requests_made(), 0)

    def test_first_seen_by_cleanup_matching(self):
        self.start()
        self.env.client.write_bytes(self.resource)
        self.assertTrue(self.cleanup.cleanup_legacy_portal_file())
        self.assertFalse(self.env.old.exists())
        self.env.client.unlink()
        self.assertEqual(self.requests_made(), 0)
        self.env.client.write_bytes(self.resource)
        self.assertEqual(self.requests_made(), 2)

    def test_first_seen_by_cleanup_different(self):
        self.start()
        self.env.client.write_bytes(self.resource)
        self.env.old.write_bytes(b"other-local-value")
        self.assertFalse(self.cleanup.cleanup_legacy_portal_file())
        self.assertEqual(self.env.old.read_bytes(), b"other-local-value")
        self.env.client.unlink()
        self.assertEqual(self.requests_made(), 0)

    def test_first_seen_by_cleanup_without_legacy_file(self):
        self.start()
        self.env.old.unlink()
        self.env.client.write_bytes(self.resource)
        self.assertFalse(self.cleanup.cleanup_legacy_portal_file())
        self.env.client.unlink()
        self.assertEqual(self.requests_made(), 0)
        self.env.client.write_bytes(self.resource)
        self.assertEqual(self.requests_made(), 2)

    def test_first_seen_by_cleanup_invalid(self):
        self.start()
        self.env.client.write_bytes(b"invalid-fixture")
        self.assertFalse(self.cleanup.cleanup_legacy_portal_file())
        self.assertTrue(self.env.old.is_file())
        self.env.client.unlink()
        self.assertEqual(self.requests_made(), 0)


if __name__ == "__main__":
    unittest.main()
