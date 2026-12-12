from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import imagehash
from PIL import Image

from src.classes import clear_lamp, detect_mode, difficulty, screen_orientation
from src.config import Config
from src.maintenance import backup_database, portable_settings, read_settings
from src.pending_results import PendingResults
from src.result_database import ResultDatabase
from src.screen_reader import ScreenReader
from src.songinfo import SongDatabase


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.enterContext(patch("src.result_database._DB_PATH", str(self.path)))
        self.enterContext(patch("src.result_database._PLAYLOG_PATH", self.path.with_suffix(".sdvxh")))
        self.results = ResultDatabase()
        self.addCleanup(self.results.db.close)
        self.pending = PendingResults(self.results)
        self.songs = self.results.song_database
        self.chart = difficulty.exhaust
        self.title = next(t for t in self.songs.titles() if self.songs.has_chart(t, self.chart))
        self.data = dict(jacket_img=Image.new("RGB", (64, 64)), difficulty=self.chart,
                         lamp=clear_lamp.clear, score=9500000, exscore=1234,
                         detect_mode=detect_mode.result_exscore)

    def test_recovery_after_restart(self):
        self.pending.save(100, self.data, "result.jpg")
        self.pending.save(100, self.data)
        other = ResultDatabase()
        self.addCleanup(other.db.close)
        pending = PendingResults(other)
        self.assertEqual(pending.timestamps(), [100])
        with patch.object(self.songs, 'identify_jacket', return_value=None):
            self.assertFalse(pending.resolve(100, self.songs))
        self.assertFalse(other.results)
        with patch.object(self.songs, 'identify_jacket', return_value=self.title):
            self.assertTrue(pending.resolve(100, self.songs))
        self.assertFalse(pending.resolve(100, self.songs, self.title, self.chart))
        self.assertEqual(pending.timestamps(), [])
        result, = other.db.get_all_personal_results()
        self.assertEqual((result["timestamp"], result["exscore"], result["image_path"]),
                         (100, 1234, "result.jpg"))

    def test_failed_commit_keeps_pending(self):
        self.pending.save(100, self.data)
        with patch.object(self.results.db, "commit", side_effect=sqlite3.OperationalError("test")):
            with self.assertRaises(sqlite3.OperationalError):
                self.pending.resolve(100, self.songs, self.title, self.chart)
        self.assertEqual(self.pending.timestamps(), [100])
        self.assertFalse(self.results.results)
        self.assertFalse(self.results.db.get_all_personal_results())

    def test_manual_and_existing(self):
        self.pending.save(100, self.data)
        self.assertFalse(self.pending.resolve(100, self.songs, "INVALID TITLE", self.chart))
        self.assertTrue(self.pending.resolve(100, self.songs, self.title, self.chart))
        self.pending.save(100, self.data)
        self.assertTrue(self.pending.resolve(100, self.songs, self.title, self.chart))
        self.assertEqual(len(self.results.results), 1)

    def test_backup(self):
        self.pending.save(100, self.data)
        for day in range(1, 10):
            backup_database(self.path, date(2026, 1, day))
        copies = sorted(self.path.parent.glob("backups/*.db"))
        self.assertEqual(len(copies), 7)
        with closing(sqlite3.connect(copies[-1])) as db:
            self.assertEqual(db.execute("SELECT timestamp FROM pending_results").fetchone()[0], 100)

    def test_mobile_count_cache(self):
        with patch.object(self.results, "_mobile_saved_image_results", return_value=[]) as scan:
            for _ in range(2):
                self.results.get_mobile_folders_data()
            self.assertEqual(scan.call_count, 1)
            self.results.clear_session_result_images()
            self.results.get_mobile_folders_data()
            self.assertEqual(scan.call_count, 2)

    def test_settings(self):
        path = self.path.with_suffix(".json")
        cfg = Config(str(path))
        cfg.portal_token = "SECRET"
        cfg.discord_rules = [{"webhook_url": "SECRET"}]
        cfg.best_sound = True
        payload = json.dumps(portable_settings(cfg))
        self.assertNotIn("SECRET", payload)
        path.write_text(payload, encoding="utf-8")
        self.assertTrue(read_settings(path, cfg)["best_sound"])


class CaptureTests(unittest.TestCase):
    def test_retry_only_live(self):
        reader = ScreenReader(None)
        frame = Image.new("RGB", (64, 64))
        with patch.object(reader, "_auto_detect_orientation", return_value=None) as detect:
            for _ in range(100):
                reader.update_screen(frame, live=True)
            self.assertLess(detect.call_count, 16)
            detect.reset_mock()
            for _ in range(3):
                reader.update_screen(frame)
            self.assertEqual(detect.call_count, 3)

    def test_crop_cache(self):
        reader = ScreenReader(None, screen_orientation.top_up)
        with patch.object(reader, "_portrait_content_box", return_value=(0, 0, 100, 100)) as crop, \
                patch.object(reader, "_normalize_portrait"):
            for _ in range(10):
                reader.update_screen(Image.new("RGB", (100, 100)), live=True)
            self.assertEqual(crop.call_count, 2)
            reader.update_screen(Image.new("RGB", (101, 100)), live=True)
            self.assertEqual(crop.call_count, 3)

    def test_index_matches_imagehash(self):
        songs = SongDatabase()
        for diff in difficulty:
            expected = [(int(str(imagehash.hex_to_hash(info.get_jacket_hash(diff))), 16), info.title)
                        for info in songs._songs.values() if info.get_jacket_hash(diff)]
            self.assertEqual(songs._jacket_index[diff], expected)
            value, title = songs._jacket_index[diff][0]
            target = imagehash.hex_to_hash(f"{value:016x}")
            with patch("src.songinfo.imagehash.average_hash", return_value=target):
                self.assertEqual(songs.identify_jacket(None, diff), title)
            self.assertEqual(abs(target - imagehash.hex_to_hash("123456789abcdef0")),
                             (value ^ 0x123456789abcdef0).bit_count())
