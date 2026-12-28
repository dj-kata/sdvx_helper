"""Public synthetic integration of direct store IDs, settings and protection."""
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from src.accounts import AccountError, Accounts, DEFAULT_ID
from src.account_runtime import can_change_account, check_target, clear_active_outputs, account_summary_images
from src.classes import clear_lamp, detect_mode, difficulty
from src.config import Config
from src.result import OneResult
from src.result_database import ResultDatabase

MUSICLIST = Path("resources/musiclistv2.sdvxh").resolve()


class MultiAccountTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.accounts = Accounts(self.root / "accounts.json")
        self.a = self.accounts.add("アカウントA", share_with=DEFAULT_ID)
        self.b = self.accounts.add("B")
        self.c = self.accounts.add("C", share_with=self.b.id)
        self.config_path = self.root / "config.json"

    def config(self, account_id):
        return Config(str(self.config_path), account_paths=self.accounts.paths(account_id))

    def session(self, account_id):
        return ResultDatabase(account_paths=self.accounts.paths(account_id), start_services=False)

    @staticmethod
    def result(title, score, timestamp, mode=detect_mode.result):
        return OneResult(title=title, difficulty=difficulty.exhaust, lamp=clear_lamp.clear,
                         score=score, exscore=1000, timestamp=timestamp, level=17, detect_mode=mode)

    def test_obs_settings_follow_account_even_on_shared_store(self):
        ids = list(self.accounts.profiles)
        self.config_path.write_text('{"obs_control_enabled":true,"monitor_source_name":"legacy"}')
        expected = {}
        for i, account_id in enumerate(ids):
            cfg = self.config(account_id)
            self.assertEqual(cfg.obs_control_enabled, i == 0)
            self.assertEqual(cfg.monitor_source_name, "legacy" if not i else "")
            self.assertEqual(cfg.obs_control_settings, [])
            expected[account_id] = dict(
                obs_control_enabled=i % 2 == 0, obs_control_settings=[{"scene": str(i)}],
                obs_scene_collection=f"group{i}", monitor_source_name=f"monitor{i}",
                obs_text_source_name=f"text{i}")
            for key, value in expected[account_id].items():
                setattr(cfg, key, value)
            cfg.websocket_port = 4400 + i
            self.assertTrue(cfg.save_config())
        for account_id in ids:
            cfg = self.config(account_id)
            for key, value in expected[account_id].items():
                self.assertEqual(getattr(cfg, key), value)
            self.assertEqual(cfg.websocket_port, 4403)

    def test_legacy_conflict_retarget_and_credential_rotation(self):
        from src.portal_uploaded_scores import ManageUploadedScores, OneUploadedScore
        private = {"portal_token": "old", "player_name": "A"}
        self.config_path.write_text(json.dumps({
            "portal_token": "original", "_account_settings": {self.a.id: private}
        }))
        local = self.accounts.paths(self.a.id).out_dir / "uploaded_score.pkl"
        for path, rev in ((local, 1), (self.accounts.paths().portal_history, 2)):
            ManageUploadedScores(path).append_and_save([OneUploadedScore(revision=rev)])
        original = local.read_bytes()
        a = self.config(self.a.id)
        legacy = a.portal_history
        self.assertEqual(ManageUploadedScores(legacy).snapshot()[0].revision, 2)
        a.portal_token = "changed"
        with patch("src.accounts.os.replace", side_effect=OSError):
            self.assertFalse(a.save_config())
        self.assertEqual(a.portal_history, legacy)
        a.portal_token = "changed"
        self.assertTrue(a.save_config())
        self.assertEqual(self.config(DEFAULT_ID).portal_history, a.portal_history)
        self.assertEqual(ManageUploadedScores(a.portal_history).snapshot(), [])
        a.portal_token = "original"
        self.assertTrue(a.save_config())
        self.assertEqual(a.portal_history, legacy)
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8"))
                         ["_account_settings"][self.a.id]["portal_token"], "old")
        self.accounts.edit(self.a.id, "A", "#334455", share_with=self.b.id)
        self.assertEqual(self.config(self.a.id).portal_history, self.config(self.b.id).portal_history)
        a.load_config()
        self.assertEqual(a.portal_history, legacy)
        self.accounts.edit(self.a.id, "A", "#334455")
        self.accounts.save()
        self.accounts = Accounts(self.accounts.path)
        self.assertEqual(self.config(self.a.id).portal_history, local)
        self.assertEqual(local.read_bytes(), original)
        self.assertEqual(ManageUploadedScores(legacy).snapshot()[0].revision, 2)

    def test_portal_requests_and_exit_deduplication_by_store(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.portal_manager import PortalManager
        from src.portal_exit import run_exit_portal_upload
        for account_id, name in ((self.a.id, "first"), (self.c.id, "second")):
            cfg = self.config(account_id)
            cfg.player_name = cfg.portal_token = name
            self.assertTrue(cfg.save_config())
        self.assertEqual(self.config(self.b.id).player_name, "second")
        def manager(account_id):
            cfg = self.config(account_id)
            m = PortalManager(cfg.portal_token, history_path=cfg.portal_history)
            m.master_db = [{"title": "Song", "music_id": "7", "charts": [{"difficulty": "EXH"}]}]
            return m
        calls = []
        def server(url, **kw):
            calls.append((url.split("/")[-1], kw["headers"]["X-Auth-Token"] == "second"))
            res = Mock(status_code=200)
            res.json.return_value = {"revision": 3, "datas": {"r": {"scores": []}}}
            return res
        play = self.result("Song", 9000000, 10)
        db = SimpleNamespace(song_database=SimpleNamespace(convert_v1_title=str))
        with patch("src.portal_manager.requests.post", side_effect=server), patch(
                "src.portal_manager._signing_key_for_write", return_value="offline"):
            self.assertIn("r", manager(self.c.id).get_rivals())
            for account_id, expected in ((self.a.id, "accepted"), (DEFAULT_ID, "no_eligible"),
                                         (self.c.id, "accepted"), (self.b.id, "no_eligible")):
                m = manager(account_id)
                outcome = run_exit_portal_upload(m, db, [play], player_name="P", volforce="0")
                self.assertEqual(outcome.kind, expected)
                self.assertEqual(len(m.get_uploaded_scores("Song", difficulty.exhaust)), 1)
            manager(self.b.id).delete_score(3, "7", "EXH")
            self.assertFalse(manager(self.c.id).get_uploaded_scores("Song", difficulty.exhaust))
            self.assertTrue(manager(DEFAULT_ID).get_uploaded_scores("Song", difficulty.exhaust))
        self.assertEqual(calls, [("rival_scores", True), ("scores", False),
                                 ("scores", True), ("modify", True)])

    def test_rival_cache_follows_store(self):
        from src.rival_data import RivalManager
        def cache(i):
            m = RivalManager(db_path=self.accounts.paths(i).rival_db)
            self.addCleanup(m.shutdown)
            return m
        cfg = [{"name": "R", "url": "offline", "enabled": True}]
        for i, score in ((DEFAULT_ID, 101), (self.b.id, 202), (self.c.id, 303)):
            m = cache(i)
            m.db.upsert_rival_score("R", "Song", "EXH", score, clear_lamp.clear.value, None, "csv")
            m.db.commit()
        for i, score in ((self.a.id, 101), (self.b.id, 303)):
            m = cache(i)
            m.load_cache(cfg, include_portal=False)
            self.assertEqual(m.rivals[0].scores[("Song", "EXH")].score, score)
        cache(self.c.id).delete_cached_rival("R")
        for i, count in ((self.b.id, 0), (DEFAULT_ID, 1)):
            m = cache(i)
            m.load_cache(cfg, include_portal=False)
            self.assertEqual(len(m.rivals), count)

    def test_bidirectional_score_groups_csv_vf_and_edits(self):
        # Use real public bundled master and isolated DBs, no external service.
        with contextlib.chdir(self.root), patch("src.songinfo._MUSICLIST_V2_PATH", MUSICLIST):
            db = self.session(DEFAULT_ID)
            title = next(t for t, info in db.song_database._songs.items() if info.get_level(difficulty.exhaust) == 17)
            self.assertTrue(db.add(self.result(title, 9000000, 101)))
            db.shutdown()
            a = self.session(self.a.id)
            self.assertEqual([r.score for r in a.results], [9000000])
            self.assertTrue(a.add(self.result(title, 9500000, 102)))
            self.assertEqual(a.import_score_bests([self.result(title, 9800000, 103, detect_mode.csv_best)]), 1)
            a_best = a.get_all_best_results()
            a_vf = a.get_total_vf()
            a_history = [r.score for r in a.results]
            self.assertTrue(a_best)
            a.shutdown()
            self.assertFalse((self.root / "accounts" / self.a.id / "sdvx_helper.db").exists())
            default = self.session(DEFAULT_ID)
            self.assertEqual(default.get_total_vf(), a_vf)
            self.assertEqual(default.get_all_best_results().keys(), a_best.keys())
            self.assertEqual([r.score for r in default.results], a_history)
            self.assertTrue(default.delete(default.results[0]))
            default.shutdown()
            b = self.session(self.b.id)
            self.assertEqual(b.results, [])
            self.assertTrue(b.add(self.result(title, 8100000, 200)))
            b.shutdown()
            c = self.session(self.c.id)
            self.assertEqual([r.score for r in c.results], [8100000])
            self.assertTrue(c.add(self.result(title, 8500000, 201)))
            c.write_best_csv()
            c.write_daily_play_count_csv()
            c.shutdown()
            self.assertTrue((self.accounts.paths(self.c.id).out_dir / "sdvx_score.csv").exists())
            self.assertFalse((self.root / "out" / "sdvx_score.csv").exists())
            b = self.session(self.b.id)
            self.assertEqual([r.score for r in b.results], [8100000, 8500000])
            b.shutdown()
            a = self.session(self.a.id)
            self.assertEqual([r.score for r in a.results], a_history[1:])
            a.shutdown()
            self.assertFalse(self.accounts.paths(self.c.id).score_db == self.accounts.paths(DEFAULT_ID).score_db)

    def test_store_id_retained_when_owner_switches_and_when_renamed(self):
        original = self.accounts.paths(self.b.id).score_db
        original.parent.mkdir(parents=True)
        original.write_bytes(b"retained")
        self.accounts.edit(self.b.id, "日本語B", "#abc123", share_with=DEFAULT_ID)
        self.assertEqual(self.accounts.paths(self.c.id).score_db, original)
        with self.assertRaises(AccountError):
            self.accounts.delete(self.b.id)
        self.accounts.edit(self.b.id, "B2", "#333333")
        self.assertEqual(self.accounts.paths(self.b.id).score_db, original)
        self.assertEqual(original.read_bytes(), b"retained")
        self.accounts.select(self.c.id)
        self.accounts.save()
        reopened = Accounts(self.accounts.path)
        self.assertEqual(reopened.active_id, self.c.id)
        self.assertEqual(reopened.paths().score_db, original)

    def test_default_only_and_legacy_config_isolation(self):
        self.config_path.write_text(json.dumps({
            "portal_token": "fixture-default", "player_name": "default",
            "rivals": [{"name": "R", "url": "https://invalid.test/default"}],
            "discord_webhook_url": "https://invalid.test/hook",
            "csv_export_path": "old-csv", "image_save_path": "old-images",
            "websocket_port": 4455, "future_unknown_field": 42,
        }), encoding="utf-8")
        a = self.config(self.a.id)
        self.assertEqual(a.portal_token, "fixture-default")
        self.assertEqual(a.player_name, "default")
        self.assertEqual(a.discord_rules, [])
        self.assertEqual(a.rivals[0]["name"], "R")
        self.assertEqual(a.csv_export_path, "")
        self.assertEqual(a.image_save_path, "old-images")
        self.assertEqual(a.websocket_port, 4455)
        a.portal_token = "fixture-A"
        a.player_name = "名前A"
        a.rivals = [{"name": "RA", "url": "https://invalid.test/a"}]
        a.csv_export_path = "a-csv"
        self.assertTrue(a.save_config())
        self.assertEqual(self.config(DEFAULT_ID).portal_token, "fixture-A")
        self.assertEqual(self.config(DEFAULT_ID).rivals[0]["name"], "RA")
        self.assertEqual(self.config(self.b.id).portal_token, "")
        self.assertEqual(self.config(self.a.id).portal_token, "fixture-A")
        self.assertEqual(self.config(self.a.id).player_name, "名前A")
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["future_unknown_field"], 42)
        # Reload on old exit must still be bound to A even if another account selected.
        self.accounts.select(self.b.id)
        a.load_config()
        self.assertEqual(a.portal_token, "fixture-A")

    def test_image_override_does_not_change_common_path(self):
        self.config_path.write_text('{"image_save_path":"common"}', encoding="utf-8")
        self.accounts.edit(self.a.id, "A", "#334455", "日本語フォルダ", share_with=DEFAULT_ID)
        a = self.config(self.a.id)
        self.assertEqual(a.image_save_path, "日本語フォルダ")
        self.assertTrue(a.save_config())
        self.assertEqual(self.config(self.b.id).image_save_path, "common")

    def test_bad_registry_and_invalid_targets(self):
        bad = self.root / "accounts.json"
        bad.write_text('{"version":1,"active_id":"../../escape","profiles":[]}', encoding="utf-8")
        with self.assertRaises(AccountError):
            Accounts(bad)
        with self.assertRaises(AccountError):
            self.accounts.add("bad", share_with="../../escape")
        with self.assertRaises(AccountError):
            self.accounts.edit(DEFAULT_ID, "default", "#334455", share_with=self.b.id)
        with self.assertRaises(AccountError):
            self.accounts.delete(DEFAULT_ID)

    def test_save_failure_and_concurrent_edit_keep_old(self):
        self.accounts.save()
        old = self.accounts.path.read_bytes()
        candidate = self.accounts.copy()
        candidate.select(self.b.id)
        with patch("src.accounts.os.replace", side_effect=OSError("denied")):
            with self.assertRaises(OSError):
                candidate.save()
        self.assertEqual(self.accounts.path.read_bytes(), old)
        other = self.accounts.copy()
        other.select(self.a.id)
        other.save()
        with self.assertRaises(AccountError):
            candidate.save()
        self.assertEqual(Accounts(self.accounts.path).active_id, self.a.id)

    def test_config_corruption_and_save_failure(self):
        self.config_path.write_text('{"portal_token":"legacy"}', encoding="utf-8")
        c = self.config(self.b.id)
        old = self.config_path.read_bytes()
        c.portal_token = "new"
        with patch("src.accounts.os.replace", side_effect=OSError("denied")):
            self.assertFalse(c.save_config())
        self.assertEqual(self.config_path.read_bytes(), old)
        self.assertEqual(c.portal_token, "")
        self.config_path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.config(self.b.id)

    def test_preflight_corrupt_db_without_default_fallback(self):
        path = self.accounts.paths(self.b.id).score_db
        self.assertFalse(path.exists())
        check_target(self.accounts.paths(self.b.id))
        self.assertFalse(path.exists())
        path.parent.mkdir(parents=True)
        path.write_bytes(b"not SQLite")
        with self.assertRaises(AccountError):
            check_target(self.accounts.paths(self.b.id))
        self.assertFalse(self.accounts.paths(DEFAULT_ID).score_db.exists())
        self.assertEqual(path.read_bytes(), b"not SQLite")

    def test_runtime_guard_and_output_scope(self):
        for mode in detect_mode:
            self.assertEqual(can_change_account(mode), mode in (detect_mode.init, detect_mode.select))
            self.assertFalse(can_change_account(mode, unfinished=True))
            self.assertFalse(can_change_account(mode, busy=True))
        out = self.root / "out"
        out.mkdir()
        (out / "summary_full.png").write_bytes(b"old")
        (out / "user-owned.txt").write_text("keep")
        clear_active_outputs(self.root)
        self.assertFalse((out / "summary_full.png").exists())
        self.assertEqual((out / "user-owned.txt").read_text(), "keep")

    def test_partial_schema_and_write_rejection(self):
        path = self.accounts.paths(self.b.id).score_db
        path.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE personal_results(difficulty INTEGER,lamp INTEGER,detect_mode INTEGER)")
            db.commit()
        with self.assertRaises(AccountError):
            check_target(self.accounts.paths(self.b.id))
        self.assertFalse(self.accounts.paths(DEFAULT_ID).score_db.exists())
        with patch("src.account_runtime.tempfile.NamedTemporaryFile", side_effect=OSError("denied")):
            self.accounts.edit(self.b.id, "B", "#334455", share_with=DEFAULT_ID)
            with self.assertRaises(AccountError):
                check_target(self.accounts.paths(self.b.id), writable=True)
        self.assertFalse(self.accounts.paths(DEFAULT_ID).score_db.exists())

    def test_summary_uses_links_across_folders_and_excludes_other_store(self):
        linked = self.root / "default.png"
        other_profile = self.root / "a" / "shared.png"
        unrelated = self.root / "b.png"
        other_profile.parent.mkdir()
        for path in (linked, other_profile, unrelated):
            path.write_bytes(b"synthetic")
        r1 = self.result("title", 9000000, 20)
        r2 = self.result("title", 9000000, 21)
        old = self.result("title", 9000000, 1)
        r1.image_path, r2.image_path, old.image_path = map(str, (linked, other_profile, unrelated))
        self.assertEqual(set(account_summary_images([r1, r2, old], 10)), {linked, other_profile})

    def test_reconnected_overlay_has_empty_account_values(self):
        import asyncio
        from unittest.mock import AsyncMock
        from src.websocket_server import DataWebSocketServer
        server = DataWebSocketServer()
        server.initialize_empty_account()
        client = AsyncMock()
        asyncio.run(server._send_latest(client))
        messages = {json.loads(call.args[0])["type"]: json.loads(call.args[0])["data"]
                    for call in client.send.call_args_list}
        self.assertEqual(messages["cursong"], {})
        self.assertEqual(messages["nowplaying"], {})
        self.assertEqual(messages["today_results"]["items"], [])
        self.assertEqual(messages["vf"]["total_vf"], 0)
        self.assertEqual(messages["stats"]["lvs"], {})

    def test_missing_registry_is_read_only_default_compatibility(self):
        path = self.root / "other" / "accounts.json"
        original = Accounts(path)
        self.assertEqual(original.active_id, DEFAULT_ID)
        self.assertEqual(original.paths().score_db, path.parent / "sdvx_helper.db")
        self.assertFalse(path.exists())

    def test_account_data_is_rejected_in_a_packaged_zip_or_update(self):
        import io
        from zipfile import ZipFile
        from misc.verify_bundled_distribution import inspect_members
        from src.update import GitHubUpdater
        from stream_helper_core.github_update import GitHubUpdateError
        for member in ("sdvx_helper/accounts.json", "sdvx_helper/accounts/id/fixture.txt"):
            with self.subTest(member=member):
                out = io.BytesIO()
                with ZipFile(out, "w") as z:
                    z.writestr(member, b"synthetic")
                with ZipFile(io.BytesIO(out.getvalue())) as z:
                    with self.assertRaises(AssertionError):
                        inspect_members(z)
        updater = GitHubUpdater("dj-kata", "sdvx_helper", "sdvx_helper", "1.0.0")
        updater.temp_dir = self.root / "stage"
        staged = updater.temp_dir / "sdvx_helper"
        staged.mkdir(parents=True)
        (staged / "version.txt").write_text("2.0.0", encoding="utf-8")
        (staged / "accounts").mkdir()
        with self.assertRaises(GitHubUpdateError):
            updater.validate_staged_version("2.0.0")
        self.assertTrue((staged / "version.txt").exists())


if __name__ == "__main__":
    unittest.main()
