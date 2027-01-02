"""Offline v4 contract. No network, profile or real registration writes."""
import bz2
from collections import Counter
from contextlib import chdir
from io import BytesIO
import json
import os
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZipFile, BadZipFile

from src import musiclist_v4 as v, songinfo as app
from src.classes import difficulty
from src.select_addon import catalog, parse
from src.select_ahash16 import ALGORITHM

RAW = app._MUSICLIST_V4_PATH.read_bytes()


def variant(bundle, change_master=False):
    data = parse(bundle.addon)
    data["normal"].pop(next(iter(data["normal"])))
    master = bundle.v3
    if change_master:
        db = v.decode_master(master)
        next(iter(db["titles"].values()))[1] = "changed artist"
        master = bz2.compress(pickle.dumps(db))
        data["master"] = v.digest(master)
    return v.encode(master, json.dumps(data).encode())


class V4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = v.verify(RAW)
        cls.update = variant(cls.bundle)

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.home / "package"
        self.path.write_bytes(RAW)
        self.enterContext(patch.object(app, "_MUSICLIST_V4_PATH", self.path))
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.home)))
        for name in list(os.environ):
            if name.startswith(("SDVXH_SELECT_", "SDVXH_MUSICLIST_")):
                del os.environ[name]

    def test_reproduce(self):
        b = self.bundle
        self.assertEqual(ALGORITHM, v.ALGORITHM)
        self.assertEqual(RAW, v.encode(b.v3, b.addon, b.approval_raw))
        self.assertEqual(b.v3, app._MUSICLIST_V3_PATH.read_bytes())
        self.assertIsNone(v.verify(v.encode(b.v3, b.addon)).approval)
        data = parse(b.addon)
        charts = catalog(b.master["titles"])
        self.assertEqual(b.counts, Counter(charts[k]["slot"] for k in data["normal"]))
        # Historical acceptance numbers, not constraints on future builds.
        if b.sha == "a53c96f0d9a02fafd04e6616bcd7f349944cead013890d9ad1cc7b8e3aa88a5e":
            self.assertEqual(v.digest(b.addon), "04ebfe88f104af4b19b490a86a19e95437d878c9f7d4d6d826bc2f6d713271ff")
            self.assertEqual(b.counts, dict(nov=1886, adv=1886, exh=1886, APPEND=1323))
            self.assertEqual((len(charts), len(set(data["normal"].values()))), (8629, 3686))
            self.assertEqual({k: (len(g["songs"]), len(g["samples"]), g["incomplete"])
                              for k, g in data["exceptions"].items()},
                             dict(shared_a=(3, 1, True), shared_b=(3, 2, True), no_image=(3, 1, True)))

    def test_embedded_priority_and_session(self):
        from src.select_hybrid import validate_approval

        db = app.SongDatabase()
        index = db._snapshot.shadow
        self.assertEqual(index.origin, "embedded")
        self.assertEqual(index.hybrid.status, "validated")
        self.assertEqual(index.hybrid.limits, validate_approval(index, self.bundle.approval))
        self.assertEqual(set(index.hybrid.limits), {d.to_db_key() for d in difficulty})
        self.assertEqual(self.bundle.approval["coverage"]["kind"], "shared_c_not_owned")

        def probe(current, expected):
            with patch.object(current, "_match", return_value=None) as legacy:
                for diff in difficulty:
                    slot = diff.to_db_key()
                    key, value = next(iter(index.slots[slot].items()))
                    with patch("src.select_shadow.select_hash", return_value=value):
                        result = current.identify_select(None, None, diff, 10000)
                    record = current._snapshot.shadow.last
                    self.assertIs(record["switched"], expected)
                    if expected:
                        self.assertEqual(record["legacy_reason"], "not_run")
                        self.assertEqual(result.title, index.charts[key]["song"])
                self.assertEqual(legacy.call_count, 0 if expected else 4)

        probe(db, False)
        db.set_select_source(spout=True, japanese=True)
        probe(db, True)
        probe(app.SongDatabase(), False)
        db.set_select_source(spout=True, japanese=False)
        probe(db, False)
        db.set_select_source(spout=False, japanese=True)
        probe(db, False)

    def test_automatic_never_borrows_approval(self):
        db = app.SongDatabase()
        b = self.bundle
        for bad in (None, dict(b.approval, state="candidate"), dict(b.approval, condition="other"),
                    dict(b.approval, addon_sha256="0"*64), dict(b.approval, logic="future")):
            raw = v.encode(b.v3, b.addon, json.dumps(bad).encode())
            with patch.object(app, "_download", return_value=raw):
                db.publish(app.update_musiclist_from_remote(db), "test")
            self.assertIsNone(db._snapshot.shadow)
        self.assertIsNone(app.SongDatabase()._snapshot.shadow)
        app.cache_path(db.url).write_bytes(b"broken")
        recovered = app.SongDatabase()
        self.assertEqual(recovered._snapshot.shadow.hybrid.status, "validated")
        for failure in (b"broken", TimeoutError()):
            with patch.object(app, "_download", side_effect=[failure]):
                self.assertIsNone(app.update_musiclist_from_remote(recovered))
            self.assertEqual(recovered._snapshot.shadow.hybrid.status, "validated")
        addon = self.home / "external"
        addon.write_bytes(b.addon)
        os.environ["SDVXH_SELECT_ADDON"] = str(addon)
        self.assertIsNone(app.SongDatabase()._snapshot.shadow)

    def test_legacy_and_cwd(self):
        os.environ["SDVXH_SELECT_MODE"] = "legacy"
        with chdir(self.home):
            db = app.SongDatabase()
        self.assertIsNone(db._snapshot.shadow)
        original = pickle.loads(bz2.decompress(app._MUSICLIST_V3_PATH.read_bytes()))
        app.correct_titles(original["titles"])
        self.assertEqual(db._snapshot.master, original)
        self.assertEqual(catalog(db._snapshot.master["titles"]), catalog(original["titles"]))
        for title, row in original["titles"].items():
            info = db.get_song_info(title)
            for d in difficulty:
                self.assertEqual(info.get_level(d), row[3+d.value] or None)
                self.assertEqual(info.get_jacket_hash(d), original["jacket"][d.to_db_key()].get(title))

    def test_shadow_parity_and_unapproved(self):
        os.environ["SDVXH_SELECT_MODE"] = "shadow"
        internal = app.SongDatabase()._snapshot.shadow
        addon = self.home / "addon"
        os.environ["SDVXH_SELECT_ADDON"] = str(addon)
        self.assertIsNone(app.SongDatabase()._snapshot.shadow)
        addon.write_bytes(self.bundle.addon)
        external = app.SongDatabase()._snapshot.shadow
        self.assertEqual(internal.header, external.header)
        self.assertEqual(internal.slots, external.slots)
        for value in (next(iter(internal.slots["nov"].values())), *(g[2][0] for g in internal.groups)):
            with patch("src.select_shadow.select_hash", return_value=value):
                for index in (internal, external):
                    index.compare(None, difficulty.novice, 10, None, [], 0)
                for field in ("shadow", "exceptions", "reasons"):
                    self.assertEqual(internal.last[field], external.last[field])
        del os.environ["SDVXH_SELECT_ADDON"]
        os.environ["SDVXH_SELECT_MODE"] = "hybrid"
        self.assertEqual(app.SongDatabase()._snapshot.shadow.hybrid.status, "validated")
        self.path.write_bytes(v.encode(self.bundle.v3, self.bundle.addon))
        self.assertIsNone(app.SongDatabase()._snapshot.shadow.hybrid)

    def test_changed_addon_restart_and_bundle_refresh(self):
        os.environ["SDVXH_SELECT_MODE"] = "shadow"
        db = app.SongDatabase()
        old = db._snapshot
        with patch.object(app, "_download", return_value=self.update):
            new = app.update_musiclist_from_remote(db)
        self.assertIs(db._snapshot, old)
        self.assertNotEqual(new.shadow.slots, old.shadow.slots)
        self.assertEqual(new.master, old.master)
        db.publish(new, "test")
        self.assertEqual(app.SongDatabase()._snapshot.sha, new.sha)
        with patch.object(app, "_download", return_value=self.update), patch.object(
                db, "_prepare", side_effect=AssertionError), patch.object(v, "atomic_write") as save:
            self.assertIsNone(app.update_musiclist_from_remote(db))
            save.assert_not_called()
        self.assertEqual(self.path.read_bytes(), RAW)
        self.path.write_bytes(variant(self.bundle, True))
        self.assertNotEqual(app.SongDatabase()._snapshot.master, old.master)
        self.path.write_bytes(b"broken")
        self.assertEqual(app.SongDatabase()._snapshot.sha, new.sha)

    def test_joint_update_and_cache_isolation(self):
        os.environ["SDVXH_MUSICLIST_V4_URL"] = "https://example.invalid/test"
        db = app.SongDatabase()
        with patch.object(app, "_download", return_value=variant(self.bundle, True)):
            new = app.update_musiclist_from_remote(db)
        self.assertNotEqual(db._snapshot.master, new.master)
        self.assertEqual(app.SongDatabase()._snapshot.sha, new.sha)
        del os.environ["SDVXH_MUSICLIST_V4_URL"]
        self.assertEqual(app.SongDatabase()._snapshot.sha, self.bundle.sha)
        app.cache_path(db.url).write_bytes(b"broken")
        os.environ["SDVXH_MUSICLIST_V4_URL"] = db.url
        self.assertEqual(app.SongDatabase()._snapshot.sha, self.bundle.sha)

    def test_retains_current(self):
        db = app.SongDatabase()
        cache = app.cache_path(db.url)
        with patch.object(app, "_download", return_value=self.update):
            db.publish(app.update_musiclist_from_remote(db), "test")
        before = cache.read_bytes()
        with patch.object(app, "_download", return_value=RAW), patch.object(Path, "replace", side_effect=OSError):
            self.assertIsNone(app.update_musiclist_from_remote(db))
        with patch.object(app.requests, "get") as get:
            response = get.return_value.__enter__.return_value
            response.headers = {}
            for code, data in ((404, RAW), (200, b"corrupt"), (200, bytes(v.MAX_BYTES+1))):
                response.status_code = code
                response.iter_content.return_value = [data]
                self.assertIsNone(app.update_musiclist_from_remote(db))
            get.side_effect = TimeoutError("not for logging")
            with self.assertLogs(app.logger, level="WARNING") as logs:
                self.assertIsNone(app.update_musiclist_from_remote(db))
            self.assertNotIn("not for logging", str(logs.output))
        self.assertEqual(cache.read_bytes(), before)
        self.assertEqual(db._snapshot.sha, v.digest(self.update))

    def test_invalid_containers(self):
        with ZipFile(BytesIO(RAW)) as archive:
            parts = [(name, archive.read(name)) for name in archive.namelist()]
        for entries in (parts[:-1], parts + parts[:1], parts + [("../path", b"x")],
                        parts[:2] + [(v.APPROVAL, b"true")] + parts[-1:]):
            stream = BytesIO()
            with warnings.catch_warnings(), ZipFile(stream, "w") as archive:
                warnings.simplefilter("ignore", UserWarning)
                for name, data in entries:
                    archive.writestr(name, data)
            with self.assertRaises(ValueError):
                v.verify(stream.getvalue())
        for bad in (RAW[:-5], RAW.replace(b'"version":4', b'"version":5'),
                    RAW.replace(self.bundle.approval_raw, b"!" * len(self.bundle.approval_raw)), bytes(v.MAX_BYTES+1)):
            self.assertNotEqual(bad, RAW)
            with self.assertRaises((ValueError, BadZipFile)):
                v.verify(bad)
        with patch.object(v, "MAX_RAW", 100), self.assertRaises(ValueError):
            v.verify(RAW)

    def test_no_pickle_code(self):
        marker = self.home / "marker"

        class Bad:
            def __reduce__(self):
                return eval, (f"open({str(marker)!r}, 'w').close()",)

        with self.assertRaises(ValueError):
            v.verify(v.encode(bz2.compress(pickle.dumps(Bad())), self.bundle.addon))
        self.assertFalse(marker.exists())

    def test_addon_mismatch(self):
        data = parse(self.bundle.addon)
        key = next(iter(data["normal"]))
        sample = next(iter(data["exceptions"].values()))["samples"][0]
        for change in [dict(master="0"*64), dict(normal={"bad": "1"*64}),
                       dict(normal={key: "0"*64}), dict(normal={key: sample})]:
            with self.assertRaises(ValueError):
                v.verify(v.encode(self.bundle.v3, json.dumps(data | change).encode()))
