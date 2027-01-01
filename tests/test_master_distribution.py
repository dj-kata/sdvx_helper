"""Versioned distribution paths, checkout bytes and temporary offline startup."""
from contextlib import chdir
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from misc import manage_db, verify_bundled_distribution as bundle
from src import songinfo
from src.konaste import correct_titles
from tools import select_propose, select_register

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / "resources/musiclistv2.sdvxh"
NEW = ROOT / "resources/musiclistv3.sdvxh"


class MasterDistribution(unittest.TestCase):
    def test_split_and_unchanged_non_targets(self):
        from misc import database_editor
        self.assertEqual(sha256(OLD.read_bytes()).hexdigest(),
                         "75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78")
        self.assertEqual(sha256(NEW.read_bytes()).hexdigest(),
                         "fe1dd343892f43cf2c89e998251a88bba96528a0eb7326f0ace63f611a3dc072")
        before = manage_db._load_sdvxh(OLD)
        after = manage_db._load_sdvxh(NEW)
        correct_titles(before["titles"])
        self.assertEqual(before, after)
        for path in (manage_db._MUSICLIST_V3, database_editor.MUSICLIST_V3):
            self.assertEqual(ROOT / path, NEW)
        with TemporaryDirectory() as tmp, chdir(tmp):
            for path in (songinfo._MUSICLIST_V3_PATH, select_propose.MASTER, select_register.MASTER):
                self.assertEqual(path, NEW)
                self.assertEqual(path.read_bytes(), NEW.read_bytes())

    def test_package_excludes_legacy_and_requires_current_bytes(self):
        for new, old, valid in ((NEW, None, True), (None, OLD, False), (OLD, None, False), (NEW, OLD, False)):
            with self.subTest(new=new, old=old), ZipFile(BytesIO(), "w") as z:
                if new:
                    z.writestr(bundle.MASTER_MEMBER, new.read_bytes())
                if old:
                    z.writestr("sdvx_helper/resources/musiclistv2.sdvxh", old.read_bytes())
                if valid:
                    bundle.verify_music_master(z)
                else:
                    with self.assertRaises(ValueError):
                        bundle.verify_music_master(z)

    def test_offline_and_existing_install(self):
        with TemporaryDirectory() as tmp, chdir(tmp), patch.object(songinfo.requests, "get") as get:
            old = Path(tmp) / OLD.name
            old.write_bytes(OLD.read_bytes())
            new = Path(tmp) / NEW.name
            with patch.object(songinfo, "_MUSICLIST_V3_PATH", new):
                self.assertEqual(songinfo.SongDatabase().revision, 0)  # no silent fallback
                new.write_bytes(NEW.read_bytes())
                get.side_effect = OSError("mock offline")
                self.assertFalse(songinfo.update_musiclist_from_remote())
                self.assertEqual(songinfo.SongDatabase().revision, 1)
                self.assertEqual(new.read_bytes(), NEW.read_bytes())
                self.assertTrue(get.call_args.args[0].endswith("/main/resources/musiclistv3.sdvxh"))
                get.side_effect = None
                get.return_value.content = b"bad"
                self.assertFalse(songinfo.update_musiclist_from_remote())
                self.assertEqual(new.read_bytes(), NEW.read_bytes())
                new.unlink()
                get.return_value.content = NEW.read_bytes()
                self.assertTrue(songinfo.update_musiclist_from_remote())
                self.assertFalse(songinfo.update_musiclist_from_remote())
                self.assertEqual(new.read_bytes(), NEW.read_bytes())
                self.assertEqual(old.read_bytes(), OLD.read_bytes())
