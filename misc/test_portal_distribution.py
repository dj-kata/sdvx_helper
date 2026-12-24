"""Synthetic Portal integration. Neither GitHub nor the Portal receives data."""
from contextlib import chdir
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import src
from src import portal_distribution
from src.portal_distribution import CLIENT_FILE, decode_client, encode_client, read_client
from misc.stage_portal_distribution import stage

ROOT = Path(__file__).resolve().parents[1]
INPUT = "SDVX_PORTAL_DISTRIBUTABLE_VALUE"
DUMMY = "temporary-client-fixture-配布"


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(portal_distribution, "_runtime_required", False))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app = self.root / "regular-package" / "sdvx_helper"
        self.app.mkdir(parents=True)
        (self.app / "sdvx_helper.exe").touch()
        self.resource = self.app / CLIENT_FILE
        self.enterContext(patch.dict(os.environ, {INPUT: DUMMY, "maya2_key": "local-only"}))

    def test_cli_uses_only_release_input(self):
        env = dict(os.environ, RUNNER_TEMP=str(self.root), PYTHONUTF8="1")
        args = [sys.executable, "-B", "-m", "misc.stage_portal_distribution"]
        env.pop(INPUT)
        result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.resource.exists())
        env[INPUT] = DUMMY
        result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout + result.stderr, b"")
        self.assertEqual(read_client(self.app), DUMMY)
        self.assertNotIn(DUMMY.encode(), self.resource.read_bytes())
        self.assertFalse((self.app / "portal_secret.txt").exists())

    def test_rejected_delete_keeps_revision_on_disk(self):
        stage(self.app)
        self.load_portal()
        manager = self.pm.PortalManager("dummy-user-token")
        history = manager._get_mng()
        history.push(self.pm.OneUploadedScore(revision=18, music_id="7", difficulty="EXH"))
        history.push(self.pm.OneUploadedScore(revision=19, music_id="8", difficulty="MXM"))
        history.save()
        stored = self.root / "out" / "uploaded_score.pkl"
        original = stored.read_bytes()
        for status in (204, 302, 307, 401, 403, 404, 500):
            with self.subTest(status=status):
                self.http.post.return_value.status_code = status
                self.assertEqual(manager.delete_score(18, "7", "EXH").status_code, status)
                self.assertEqual(len(self.pm.ManageUploadedScores().get_by_revision(18)), 1)
                self.assertEqual(len(history.get_by_revision(18)), 1)
                self.assertFalse(self.http.post.call_args.kwargs["allow_redirects"])
                self.assertEqual(stored.read_bytes(), original)
        # A transport exception is not confirmation, even if the server may
        # have processed the request before the connection was lost.
        self.http.post.side_effect = OSError("synthetic connection failure")
        self.assertIsNone(manager.delete_score(18, "7", "EXH"))
        self.assertEqual(stored.read_bytes(), original)
        self.assertEqual(len(history.get_by_revision(18)), 1)
        self.http.post.side_effect = None
        self.http.post.return_value.status_code = 200
        self.assertEqual(manager.delete_score(18, "7", "EXH").status_code, 200)
        self.assertEqual(self.pm.ManageUploadedScores().get_by_revision(18), [])
        self.assertEqual(history.get_by_revision(18), [])
        self.assertEqual(len(self.pm.ManageUploadedScores().get_by_revision(19)), 1)

    def test_invalid_input_and_stale_outputs(self):
        for value in ("", " ", " leading", "trailing ", "two\nlines", "x" * 4097):
            with self.subTest(length=len(value)), patch.dict(os.environ, {INPUT: value}):
                with self.assertRaises(ValueError):
                    stage(self.app)
                self.assertFalse(self.resource.exists())
        self.resource.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            stage(self.app)
        self.assertEqual(self.resource.read_bytes(), b"existing")

    def test_invalid_format_or_checksum(self):
        blob = encode_client(DUMMY)
        for bad in (b"", blob[:-1], blob + b"\n", b"z" * 8193,
                    blob[:-4] + b"YWJj", blob[:12] + bytes([blob[12] ^ 1]) + blob[13:]):
            with self.assertRaises(ValueError):
                decode_client(bad)

    def load_portal(self):
        self.enterContext(chdir(self.root))
        self.enterContext(patch.object(sys, "executable", str(self.app / "sdvx_helper.exe")))
        self.enterContext(patch.object(sys, "frozen", True, create=True))
        self.http, self.log = Mock(), Mock()
        response = self.http.post.return_value
        response.status_code, response.text = 200, ""
        response.json.return_value = {"revision": 18}
        self.enterContext(patch.dict(vars(src)))
        self.enterContext(patch.dict(sys.modules, {
            "src.portal_secret": None, "requests": self.http,
            "src.logger": SimpleNamespace(get_logger=lambda name: self.log),
        }))
        spec = spec_from_file_location("_distribution_test", ROOT / "src/portal_manager.py")
        pm = module_from_spec(spec)
        spec.loader.exec_module(pm)
        pm.datetime = Mock()
        pm.datetime.datetime.now.return_value = datetime(2026, 1, 1)
        self.pm = pm

    def writes(self, token="dummy-user-token"):
        pm = self.pm
        manager = pm.PortalManager(token)
        manager.master_db = [{"title": "Song", "music_id": "7", "charts": [{"difficulty": "EXH"}]}]
        result = SimpleNamespace(title="Song", difficulty=pm.difficulty.exhaust,
                                 score=1000, exscore=1, lamp=pm.clear_lamp.clear)
        self.http.reset_mock()
        manager.upload_scores(None, results=[result])
        manager.delete_score(18, "7", "EXH")
        return list(self.http.post.call_args_list)

    def test_release_and_legacy_requests_identical(self):
        stage(self.app)
        legacy = self.app / "portal_secret.txt"
        legacy.write_text("unused-old-data")
        self.load_portal()
        self.assertEqual(self.pm._HMAC_KEY, DUMMY)
        signed = self.writes()
        self.assertEqual(len(signed), 2)
        for call in signed:
            self.assertEqual(call.kwargs["headers"], {"X-Auth-Token": "dummy-user-token"})
            self.assertNotIn(DUMMY.encode(), next(iter(call.kwargs["files"].values()))[1])
        self.assertEqual(self.writes(token=""), [])
        self.assertNotIn(DUMMY, str(self.log.mock_calls))
        self.assertEqual(legacy.read_text(), "unused-old-data")
        with patch.object(sys, "frozen", False), patch.dict(os.environ, {"maya2_key": DUMMY}):
            self.pm._HMAC_KEY = self.pm._resolve_hmac_key()
            self.assertEqual(self.writes(), signed)

    def test_invalid_resource_never_uses_stale_local_input(self):
        self.resource.write_bytes(b"broken")
        (self.app / "portal_secret.txt").write_text("unused-old-data")
        self.load_portal()
        self.assertEqual(self.pm._HMAC_KEY, "")
        self.assertEqual(self.writes(), [])

    def test_no_old_sidecar_after_resource_disappears_during_startup(self):
        os.environ.pop("maya2_key", None)
        (self.app / "portal_secret.txt").write_text("synthetic-legacy")
        stage(self.app)
        original_open = Path.open
        removals = []

        def lose_resource(path, *args, **kwargs):
            # Windows resolves the executable via the long path even when the
            # temporary directory was supplied in short (8.3) form.
            if path.name == CLIENT_FILE and path.samefile(self.resource):
                path.unlink()
                removals.append(path)
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", lose_resource):
            self.load_portal()
        self.assertEqual(len(removals), 1)
        self.assertEqual(self.pm._HMAC_KEY, "")
        self.assertFalse(self.resource.exists())
        self.assertEqual(self.writes(), [])

    def test_invalid_then_removed_cannot_enable_old_environment(self):
        self.resource.write_bytes(b"broken")
        self.load_portal()
        self.assertEqual(self.writes(), [])
        self.resource.unlink()
        self.assertEqual(self.writes(), [])
        stage(self.app)
        self.assertEqual(len(self.writes()), 2)

    def test_client_rechecked_before_writes(self):
        stage(self.app)
        self.load_portal()
        self.assertEqual(len(self.writes()), 2)
        self.resource.write_bytes(b"broken")
        self.assertEqual(self.writes(), [])
        self.resource.unlink()
        self.assertEqual(self.writes(), [])

    def test_late_resource_replaces_cached_legacy_then_disappearance_blocks(self):
        self.load_portal()
        self.assertEqual(self.pm._HMAC_KEY, "local-only")
        legacy = self.writes()
        stage(self.app)
        signed = self.writes()
        self.assertEqual(len(signed), 2)
        self.assertNotEqual(legacy, signed)
        self.resource.unlink()
        self.assertEqual(self.writes(), [])
        stage(self.app)
        self.assertEqual(self.writes(), signed)

    def test_existing_non_regular_resource_does_not_fall_back(self):
        self.resource.mkdir()
        (self.app / "portal_secret.txt").write_text("unused-old-data")
        self.load_portal()
        self.assertEqual(self.pm._HMAC_KEY, "")
        self.assertEqual(self.writes(), [])
        self.assertTrue(self.resource.is_dir())

    def test_disappearing_resource_is_not_treated_as_initially_absent(self):
        stage(self.app)
        with patch.object(Path, "open", side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                read_client(self.app, missing_ok=True)
        self.resource.unlink()
        self.assertIsNone(read_client(self.app, missing_ok=True))

    def test_absent_resource_preserves_legacy_exe_sidecar(self):
        (self.app / "portal_secret.txt").write_text(DUMMY, encoding="utf-8")
        os.environ.pop("maya2_key", None)
        self.load_portal()
        self.assertEqual(self.pm._HMAC_KEY, DUMMY)
        self.assertEqual(len(self.writes()), 2)
        self.assertFalse(self.resource.exists())

    def test_verification_build_ignores_resource_in_cwd(self):
        (self.root / CLIENT_FILE).write_bytes(encode_client(DUMMY))
        self.load_portal()
        self.assertEqual(self.pm._HMAC_KEY, "local-only")


if __name__ == "__main__":
    unittest.main()
