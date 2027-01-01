"""Keep originals but isolate a contradictory song from the hand-off."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo, pack_archive, select_propose
from tools import select_collection_capture as cap
from tools.pack_collector import PackRecorder
from tools.pack_simulation import _Sender
from tools.select_collection import run_auto
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame


class Mismatch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assets = self.root / "mock"
        demo.generate(self.assets)
        self.profile = self.assets / "calibration.json"
        self.cal = cap.load_calibration(self.profile)
        self.catalog = self.enterContext(cap.Catalog(self.root / "originals"))
        self.rec = PackRecorder(self.catalog, log=lambda _: None)

    def record(self, number, slot, levels, key):
        image = frame(1, slot)
        image.paste(demo.levels_image(levels, demo.SLOTS[slot]), (24, 1040))
        ob = cap.classify(image, self.cal, None, automatic=True)
        self.assertEqual(ob.levels, levels)
        self.rec.record(ob, song_number=number, timing={
            "quality_origin": key, "elapsed_ms": 500, "quality_ms": 400})

    def build(self, paths, reason, **kwargs):
        return pack_archive.build(self.root, paths, reason, "f"*40, "c"*64,
                                  simulated=True, **kwargs)

    def test_all_stops_before_next_arrow_and_salvages_first_song(self):
        # Real All route: only the *unselected* EXH value changes, during ADV.
        game = _Sender("normal")
        image = frame(1, 1, pack=True, shaded=True)
        image.paste(demo.levels_image((3, 8, 17, None), "adv"), (24, 1040))
        game.cache[1, 1] = image
        with self.assertRaisesRegex(Halt, "level mismatch"):
            run_auto(game, cap.Detector(self.cal), self.rec, game, mode="all", count=10,
                     clock=lambda: game.now, sleep=game.sleep, log=lambda _: None)
        self.assertFalse(game.armed)
        self.assertEqual(game.keys, ["LEFT", "RIGHT", "RIGHT", "RIGHT", "DOWN", "LEFT"])
        rec = self.rec
        self.assertEqual((rec.excluded_song, rec.excluded_count), (2, 2))
        self.assertEqual(len(rec.paths), 6)
        original = {p: p.read_bytes() for folder in rec.paths for p in folder.iterdir()}
        self.assertEqual(json.loads(original[rec.paths[-1]/"meta.json"])["observed_levels"],
                         [3, 8, 17, None])
        for code in ("boundary", "level_mismatch"):
            with self.assertRaisesRegex(ValueError, "inconsistent song"):
                self.build(rec.paths, code)
        package = self.build(rec.submission_paths, "level_mismatch",
                             songs=rec.submission_songs, suspects=rec.submission_suspects)
        result = pack_archive.verify(package)
        self.assertFalse(result["complete"])
        self.assertEqual((result["songs"], result["charts"]), (1, 4))
        dest = self.root / "received"
        pack_archive.extract(package, dest, simulated=True)
        proposal = select_propose.calculate(dest / "captures", self.profile,
                                            synthetic_master=self.assets / "master.json")
        self.assertEqual(proposal["counts"]["total"], 4)
        self.assertEqual(proposal["counts"]["invalid"], 0)
        self.assertEqual(proposal["approval"], "unapproved")
        self.assertTrue(all(file.read_bytes() == data for file, data in original.items()))

    def test_first_song_loses_fourth_slot_no_submission(self):
        self.record(1, 0, (3, 8, 14, 19), "F8_release")
        with self.assertRaisesRegex(Halt, "level mismatch"):
            self.record(1, 1, (3, 8, 14, None), "RIGHT")
        self.assertEqual((self.rec.excluded_song, self.rec.excluded_count), (1, 2))
        self.assertEqual(self.rec.submission_paths, [])
        self.assertEqual(len(self.rec.paths), 2)
        self.assertFalse(list(self.root.glob("*.zip")))

    def test_last_song_gains_fourth_slot_excludes_its_warnings(self):
        levels = (3, 8, 14, None)
        for number in (1, 2):
            self.record(number, 0, levels, "F8_release" if number == 1 else "DOWN")
            self.record(number, 1, levels, "RIGHT")
            self.record(number, 2, levels, "RIGHT")
        self.rec.suspects.extend([{"song": 2}, {"song": 3}])
        self.record(3, 0, levels, "DOWN")
        self.record(3, 1, levels, "RIGHT")
        with self.assertRaisesRegex(Halt, "level mismatch"):
            self.record(3, 2, (3, 8, 14, 19), "RIGHT")
        self.assertEqual((self.rec.excluded_song, self.rec.excluded_count), (3, 3))
        self.assertEqual(self.rec.submission_songs, [1, 1, 1, 2, 2, 2])
        self.assertEqual([s["song"] for s in self.rec.submission_suspects], [2])
        self.assertEqual(len(self.rec.suspects), 2)

    def test_interrupted_progress_cannot_reintroduce_mismatch(self):
        self.record(1, 0, (3, 8, 14, None), "F8_release")
        with patch.object(self.catalog, "record_progress", side_effect=OSError), \
                self.assertRaises(OSError):
            self.record(1, 1, (3, 8, 17, None), "RIGHT")
        self.assertEqual(len(self.rec.paths), 2)
        self.assertEqual(self.rec.submission_paths, [])
