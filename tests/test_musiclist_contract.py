"""Transport checks never confer recognition approval."""
import bz2
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import pickle
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from src import musiclist_v4 as v, songinfo
from src.select_addon import SLOTS, catalog, exception_applies, within_exception
from tools import musiclist_v4 as cli, select_register as reg


class Contract(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = dict(titles={"A": ["A", "", "", 3, 8, 14, 17]},
                       jacket={slot: {"A": "1"*16} for slot in SLOTS})
        self.nov, self.adv, *_ = catalog(self.db["titles"])
        self.data = dict(screen="select", algorithm=v.ALGORITHM, version="1",
                         normal={self.nov: "f"*64}, exceptions={})
        self.package = self.root/"v4"
        self.package.write_bytes(self.make())
        self.enterContext(patch.object(songinfo, "_MUSICLIST_V4_PATH", self.package))
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root), SDVXH_SELECT_MODE="legacy"))
        os.environ.pop("SDVXH_SELECT_ADDON", None)

    def make(self, approval=b"null", db=None, data=None):
        master = bz2.compress(pickle.dumps(self.db if db is None else db))
        addon = (self.data if data is None else data) | dict(master=v.digest(master))
        return v.encode(master, json.dumps(addon).encode(), approval)

    def repack(self, approval, stale=False):
        # Construct even malformed approval fixtures with otherwise valid
        # metadata; do not rely on the production size guard to build them.
        with ZipFile(self.package) as z:
            parts = {k: z.read(k) for k in list(v.LIMITS)[:-1]}
        original = v._manifest(parts)
        if approval is None:
            del parts[v.APPROVAL]
        else:
            parts[v.APPROVAL] = approval
        parts[v.MANIFEST] = original if stale else v._manifest(parts)
        out = BytesIO()
        with ZipFile(out, "w") as z:
            for name, blob in parts.items():
                entry = ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                z.writestr(entry, blob)
        return out.getvalue()

    def test_transport(self):
        for raw in (b" null\n", b'{ "z": 2, "a": "synthetic" }\n', b"{}".ljust(65536)):
            result = v.verify(self.repack(raw))
            self.assertEqual(result.approval_raw, raw)
            self.assertEqual(result.approval, json.loads(raw))
        for bad in (None, b"", b"{}", b"1", b"true", b"[]", b'"x"', b"{", b'{"x":"\xff"}',
                    b'{"x":{"q":0,"q":1}}', b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}',
                    b'{"x":1e999}', b"{}".ljust(65537)):
            with self.subTest(bad=str(bad)[:30]), self.assertRaises(ValueError):
                v.verify(self.repack(bad, stale=bad == b"{}"))

    def test_updates(self):
        for mode in ("legacy", "shadow", "hybrid"):
            os.environ["SDVXH_SELECT_MODE"] = mode
            db = songinfo.SongDatabase()
            for raw in (b'{"state":"approved","test_only":true}'.ljust(4096),
                        b'{"version":"future"}', b'{"state":"candidate"}', b"null"):
                package = self.make(raw)
                with patch.object(songinfo, "_download", return_value=package):
                    db.publish(songinfo.update_musiclist_from_remote(db), "test")
                self.assertEqual(db._snapshot.sha, v.digest(package))
                restarted = songinfo.SongDatabase()
                self.assertEqual(restarted._snapshot.sha, db._snapshot.sha)
                if mode == "legacy":
                    self.assertIsNone(restarted._snapshot.shadow)
                else:
                    self.assertIsNone(restarted._snapshot.shadow.hybrid)

    def test_preserve_reset_and_failed_output(self):
        def run(*args):
            with patch.object(sys, "argv", ["v4", *map(str, args)]):
                cli.main()
        approval = self.root/"synthetic"
        approval.write_bytes(b'{"x":true, "a": 1}\n')
        source, copy = self.root/"first", self.root/"second"
        run("--from-v4", self.package, "--approval", approval, "--out", source)
        run("--from-v4", source, "--out", copy)
        self.assertEqual(source.read_bytes(), copy.read_bytes())
        b = v.verify(copy.read_bytes())
        self.assertEqual(b.approval_raw, approval.read_bytes())
        addon = self.root/"addon"
        addon.write_bytes(b.addon+b" ")
        run("--from-v4", source, "--addon", addon, "--out", copy)
        self.assertIsNone(v.verify(copy.read_bytes()).approval)
        master = self.root/"v3"
        master.write_bytes(b.v3)
        run("--v3", master, "--addon", addon, "--out", copy)
        before = copy.read_bytes()
        addon.write_bytes(json.dumps(v.parse(b.addon) | {"normal": {}}).encode())
        with self.assertRaises(ValueError):
            run("--from-v4", source, "--addon", addon, "--out", copy)
        self.assertEqual(copy.read_bytes(), before)

    def test_reject_keeps_cache_and_live(self):
        db = songinfo.SongDatabase()
        with patch.object(songinfo, "_download", return_value=self.make(b"{}")):
            db.publish(songinfo.update_musiclist_from_remote(db), "test")
        cache = songinfo.cache_path(db.url)
        before, revision, snapshot = cache.read_bytes(), db.revision, db._snapshot
        invalid = [self.make(db=self.db | {"jacket": {}}), self.make(data=self.data | {"normal": {}}),
                   self.repack(b"[]"), self.repack(b"null", stale=False)[:-3]]
        for slot in SLOTS:
            for bad in (None, {}, [], {"absent": "a"*16}, {"A": "x"*16}):
                master = deepcopy(self.db)
                if bad is None:
                    del master["jacket"][slot]
                else:
                    master["jacket"][slot] = bad
                invalid.append(self.make(db=master))
        for raw in invalid:
            with self.assertRaises(ValueError):
                v.verify(raw)
            with patch.object(songinfo, "_download", return_value=raw):
                self.assertIsNone(songinfo.update_musiclist_from_remote(db))
            self.assertIs(db._snapshot, snapshot)
            self.assertEqual(db.revision, revision)
            self.assertEqual(cache.read_bytes(), before)
        self.assertEqual(songinfo.SongDatabase()._snapshot.sha, snapshot.sha)
        cache.unlink()
        self.package.write_bytes(invalid[0])
        with self.assertRaises(songinfo.MasterUnavailable):
            songinfo.SongDatabase()

    def test_exception_radius_and_scope(self):
        group = dict(kind="no_image", songs=["A"], condition="region", incomplete=True)
        self.assertFalse(exception_applies(group, "other"))
        for condition in ("all", "region", "", None):
            self.assertTrue(exception_applies(group, condition))
        self.assertTrue(exception_applies(group | dict(condition="all"), "other"))
        for d in (0, 1, 15, 16, 17):
            sample = f"{int('f'*64,16)^((1<<d)-1):064x}"
            groups = {"test": group | {"samples": [sample]}}
            package = self.make(data=self.data | dict(exceptions=groups))
            self.assertEqual(within_exception(d), d <= 16)
            if d <= 16:
                with self.assertRaisesRegex(ValueError, f"distance={d}"):
                    v.verify(package)
            else:
                v.verify(package)
            for confirmed, expected in (({}, d<=16), ({self.nov:"test"}, True), ({self.adv:"test"}, d<=16)):
                _, conflicts, _ = reg.merge(self.data["normal"].items(), groups,
                                            catalog(self.db["titles"]), confirmed=confirmed)
                self.assertEqual(self.nov in conflicts, expected)
