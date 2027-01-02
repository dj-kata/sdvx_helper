"""Synthetic screen, master and addon. No GUI or external services."""

import bz2
import json
import os
import pickle
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import imagehash
from PIL import Image

from src import songinfo
from src.classes import difficulty
from src.define import RECT_SELECT_JACKET, RECT_SELECT_NOV
from src.funcs import calc_chart_id
from src.screen_reader import ScreenReader
from src.select_ahash16 import ALGORITHM, select_hash


class SelectComparison(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.master = base / "master"
        self.addon = base / "addon.json"
        self.log = base / "log"
        self.package = base / "v4"
        self.enterContext(patch.object(songinfo, "_MUSICLIST_V4_PATH", self.package))
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(base)))
        self.enterContext(
            patch.dict(
                os.environ,
                SDVXH_SELECT_MODE="legacy",
                SDVXH_SELECT_ADDON=str(self.addon),
                SDVXH_SELECT_LOG="0",
                SDVXH_SELECT_CONDITION="jp",
            )
        )
        self.frame = Image.new("RGB", (1080, 1920))
        self.frame.paste("white", (137, 261, 277, 401))
        self.frame.paste("white", RECT_SELECT_NOV)
        self.jacket = self.frame.crop(RECT_SELECT_JACKET)
        self.value = select_hash(self.frame)
        self.keys = [calc_chart_id(t, difficulty.novice) for t in "ABC"]
        self.db = {
            "titles": {t: [t, "", "", 2, 6, 11, 0] for t in "ABC"},
            "jacket": {"nov": {"A": str(imagehash.average_hash(self.jacket))}},
        }
        self.write_master()
        self.data = {
            "master": sha256(self.master.read_bytes()).hexdigest(),
            "version": "1",
            "algorithm": ALGORITHM,
            "screen": "select",
            "exceptions": {},
            "normal": {
                self.keys[0]: f"{self.value ^ 3:064x}",
                self.keys[1]: f"{self.value:064x}",
            },
        }
        self.addon.write_text(json.dumps(self.data))
        self.songs = songinfo.SongDatabase()
        self.reader = ScreenReader(self.songs)
        self.reader._img = self.frame

    def write_master(self):
        # An intentionally distant entry simulates a legacy miss without
        # distributing an unusable empty slot. Keep the unit inputs intact.
        far = f"{int(str(imagehash.average_hash(self.jacket)), 16) ^ (2**64 - 1):016x}"
        jackets = {slot: self.db["jacket"].get(slot) or {"A": far}
                   for slot in ("nov", "adv", "exh", "APPEND")}
        self.master.write_bytes(bz2.compress(pickle.dumps(self.db | {"jacket": jackets})))
        v3 = self.master.read_bytes()
        embedded = dict(master=sha256(v3).hexdigest(), algorithm=ALGORITHM, version="1",
                     screen="select", exceptions={}, normal={self.keys[0]: "f"*64})
        self.package.write_bytes(songinfo.v4.encode(v3, json.dumps(embedded).encode()))

    def enable(self):
        self.addon.write_text(json.dumps(self.data))
        os.environ["SDVXH_SELECT_MODE"] = "shadow"
        self.songs.load()
        shadow = self.songs._snapshot.shadow
        self.assertIsNotNone(shadow)
        return shadow

    def test_disagreement(self):
        self.assertIsNone(self.songs._snapshot.shadow)
        baseline = self.reader.read_from_select()
        self.assertEqual(baseline["title"], "A")
        shadow = self.enable()
        self.assertIsNone(shadow.log)
        with (
            patch.object(Path, "read_bytes", side_effect=AssertionError),
            patch(
                "src.songinfo.imagehash.average_hash", wraps=imagehash.average_hash
            ) as fn,
        ):
            current = self.reader.read_from_select()
            self.assertEqual(
                sum(c.args[0].size == self.jacket.size for c in fn.call_args_list), 1
            )
        self.assertEqual(current, baseline)
        self.assertEqual(current["jacket_img"].tobytes(), self.jacket.tobytes())
        row = shadow.last
        self.assertEqual(row["legacy"]["accepted_key"], self.keys[0])
        self.assertTrue(row["legacy"]["registered"])
        self.assertEqual(row["shadow"]["key"], self.keys[1])
        self.assertEqual(row["shadow"]["gap"], 2)
        self.assertEqual((row["total"], row["registered"]), (3, 2))
        self.assertIn("close", row["reasons"])
        self.assertIsNone(row["level"])

    def test_legacy_miss_still_compares(self):
        self.db["jacket"]["nov"] = {}
        self.write_master()
        self.data["master"] = sha256(self.master.read_bytes()).hexdigest()
        self.data["normal"].pop(self.keys[0])
        shadow = self.enable()
        self.assertIsNone(self.reader.read_from_select()["title"])
        self.assertEqual(shadow.last["shadow"]["distance"], 0)
        self.assertIn("single", shadow.last["reasons"])
        self.assertIsNone(shadow.last["shadow"]["gap"])

    def test_threshold_and_legacy_tie(self):
        # Exactly ten differing bits must remain outside the legacy threshold.
        value = int(str(imagehash.average_hash(self.jacket)), 16)
        ref = f"{value ^ 1023:016x}"
        self.db["jacket"]["nov"] = {"A": ref, "B": ref}
        self.write_master()
        self.data["master"] = sha256(self.master.read_bytes()).hexdigest()
        shadow = self.enable()
        self.assertIsNone(self.reader.read_from_select()["title"])
        self.assertEqual(shadow.last["legacy"]["distance"], 10)
        self.assertEqual(shadow.last["legacy"]["gap"], 0)
        self.assertEqual(shadow.last["legacy_reason"], "threshold")
        self.assertIsNone(shadow.last["legacy"]["registered"])
        self.assertTrue(shadow.last["legacy"]["candidate_registered"])
        self.data["normal"].pop(self.keys[0])
        shadow = self.enable()
        self.assertIsNone(self.reader.read_from_select()["title"])
        self.assertFalse(shadow.last["legacy"]["candidate_registered"])
        self.assertEqual(shadow.last["shadow"]["distance"], 0)

    def test_tie_and_exceptions(self):
        self.data["normal"] = {
            k: f"{self.value ^ mask:064x}"
            for k, mask in zip(self.keys, [1, 2, 4], strict=True)
        }
        shared = {
            "condition": "jp",
            "songs": ["A", "B"],
            "incomplete": True,
            "kind": "shared",
            "samples": [f"{self.value:064x}"],
        }
        self.data["exceptions"] = {
            "shared": shared,
            "other": shared | {"condition": "us", "kind": "no_image", "songs": []},
        }
        shadow = self.enable()
        self.assertEqual(self.reader.read_from_select()["title"], "A")
        self.assertTrue(shadow.last["shadow"]["tie"])
        self.assertCountEqual(shadow.last["shadow"]["leaders"], self.keys)
        self.assertEqual(shadow.last["exceptions"][0]["songs"], ["A", "B"])
        self.assertIn("incomplete_group", shadow.last["reasons"])
        self.assertNotIn("no_image", shadow.last["reasons"])
        os.environ["SDVXH_SELECT_CONDITION"] = "us"
        shadow = self.enable()
        self.reader.read_from_select()
        self.assertIn("no_image", shadow.last["reasons"])

    def test_fallback_and_reload(self):
        os.environ["SDVXH_SELECT_MODE"] = "shadow"
        for bad in (
            None,
            "{",
            json.dumps(self.data | {"version": "demo"}),
            json.dumps(self.data | {"master": "stale"}),
        ):
            if bad is None:
                self.addon.unlink()
            else:
                self.addon.write_text(bad)
            self.songs.load()
            self.assertIsNone(self.songs._snapshot.shadow)
            self.assertEqual(self.reader.read_from_select()["title"], "A")
        good = self.enable()
        self.addon.write_text("{}")
        self.songs.load()
        self.assertIs(self.songs._snapshot.shadow, good)
        self.db["titles"]["A"][3] = 3
        self.write_master()
        self.songs.load()
        self.assertIsNone(self.songs._snapshot.shadow)
        self.assertEqual(self.songs.get_song_info("A").get_level(difficulty.novice), 3)
        self.assertEqual(self.reader.read_from_select()["title"], "A")

    def test_diagnostics(self):
        os.environ["SDVXH_SELECT_LOG"] = "1"
        shadow = self.enable()
        self.assertIsNotNone(shadow.log)
        shadow.log = self.log
        for _ in range(3):
            self.reader.read_from_select()
        lines = self.log.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        for k in ("legacy_ns", "shadow_ns"):
            self.assertGreater(record[k], 0)
        self.reader._img = Image.new("RGB", self.frame.size)
        self.reader.read_from_select()
        self.assertIn("flat", shadow.last["reasons"])
        self.assertIn("uncertain_slot", shadow.last["reasons"])
        self.assertEqual(len(self.log.read_text().splitlines()), 2)

    def test_comparison_and_io_errors(self):
        expected = self.reader.read_from_select()
        shadow = self.enable()
        with patch("src.select_shadow.select_hash", side_effect=RuntimeError):
            self.assertEqual(self.reader.read_from_select(), expected)
            self.assertEqual(shadow.last_error, "RuntimeError")
        shadow.log = self.log.parent
        self.assertEqual(self.reader.read_from_select(), expected)
        self.assertIsNotNone(shadow.last_error)
