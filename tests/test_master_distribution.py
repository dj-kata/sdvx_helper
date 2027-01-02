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


V4 = ROOT / "resources/musiclistv4.sdvxh"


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
        for new, old, valid in ((V4, None, True), (None, OLD, False), (OLD, None, False), (V4, OLD, False),
                                (NEW, None, False), (V4, NEW, False)):
            with self.subTest(new=new, old=old), ZipFile(BytesIO(), "w") as z:
                if new:
                    z.writestr(bundle.MASTER_MEMBER, new.read_bytes())
                if old:
                    z.writestr("sdvx_helper/resources/" + old.name, old.read_bytes())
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
            new.write_bytes(NEW.read_bytes())
            current = Path(tmp) / V4.name
            with patch.object(songinfo, "_MUSICLIST_V4_PATH", current), patch.dict(
                    "os.environ", LOCALAPPDATA=tmp):
                with self.assertRaises(RuntimeError):
                    songinfo.SongDatabase()  # no silent v2/v3 fallback
                current.write_bytes(V4.read_bytes())
                db = songinfo.SongDatabase()
                get.side_effect = OSError("mock offline")
                self.assertFalse(songinfo.update_musiclist_from_remote(db))
                self.assertEqual(db.revision, 1)
                self.assertTrue(get.call_args.args[0].endswith("/main/resources/musiclistv4.sdvxh"))
                get.side_effect = None
                response = get.return_value.__enter__.return_value
                response.status_code = 200
                response.headers = {}
                for value in (b"bad", NEW.read_bytes(), V4.read_bytes()):
                    response.iter_content.return_value = [value]
                    self.assertFalse(songinfo.update_musiclist_from_remote(db))
                self.assertEqual(current.read_bytes(), V4.read_bytes())
                self.assertEqual(new.read_bytes(), NEW.read_bytes())
                self.assertEqual(old.read_bytes(), OLD.read_bytes())
