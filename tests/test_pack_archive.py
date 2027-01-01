"""Generated RGB fixtures: verify privacy, integrity and non-overwriting recovery."""
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from tools import demo_select_propose as demo
from tools import pack_archive as archive
from tools import select_collection_capture as cap
from tools import select_propose as proposal
from tools.select_collection import Recorder
from tools.select_collection_simulate import frame
from tools.select_collection_transition import COMMON


class Archive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        demo.calibration(self.root)
        self.cal = cap.load_calibration(self.root/"calibration.json")
        with cap.Catalog(self.root/"originals") as c:
            writer = Recorder(c, "all", "spout", force=True, log=lambda _: None)
            # Identical art is not an identity: save all 7 charts independently.
            for song, count in enumerate([4, 3]):
                for slot in range(count):
                    screen = frame(song, slot)
                    screen.paste(demo.jacket(123), (78, 225))
                    ob = cap.classify(screen, self.cal, None, automatic=True)
                    origin = "RIGHT" if slot else ("DOWN" if song else "F8_release")
                    writer.record(ob, song_number=song+1, timing={
                        "quality_origin": origin, "elapsed_ms": 912, "quality_ms": 400})
            self.paths = c.paths

    def build(self, paths=None, reason="boundary", **kwargs):
        return archive.build(self.root, self.paths if paths is None else paths, reason,
                             "f"*40, "c"*64, simulated=True, **kwargs)

    def test_original_digest_and_no_private_metadata(self):
        meta = self.paths[0]/"meta.json"
        before = json.loads(meta.read_bytes())
        before["source"]["private"] = before["user"] = "DO_NOT_COPY"
        meta.write_text(json.dumps(before), encoding="utf-8")
        path = self.build(suspects=[{"song": 2, "previous": "DO_NOT_COPY"}])
        self.assertNotIn(b"DO_NOT_COPY", path.read_bytes())
        self.assertIn(b"DO_NOT_COPY", meta.read_bytes())
        self.assertNotEqual(path, self.build())
        dest = self.root/"received"
        with self.assertRaises(ValueError):
            archive.extract(path, dest)
        self.assertFalse(dest.exists())
        manifest = archive.extract(path, dest, simulated=True)
        self.assertEqual(manifest["possible_double_moves"], [2])
        self.assertEqual(manifest["low_quality"], list(range(1, 8)))
        self.assertEqual(manifest["review_count"], 8)
        charts = proposal.discover(dest/"captures")
        self.assertEqual(len(charts), 7)
        row = proposal.read_capture(charts[0], dest/"captures", self.cal)
        self.assertEqual(row["digest"], before["png_digest"])
        self.assertFalse(row["invalid"])
        with self.assertRaises(FileExistsError):
            archive.extract(path, dest, simulated=True)

    def test_partial_and_boundary(self):
        for n in [0, 1, 3, 5]:
            with self.subTest(n=n):
                selected = self.paths[:n]
                data = archive.verify(self.build(selected, "f9"))
                self.assertFalse(data["complete"])
                self.assertEqual(data["charts"], n)
                with self.assertRaises(ValueError):
                    self.build(selected)
        with self.assertRaises(ValueError):
            self.build(self.paths + self.paths)
        with self.assertRaises(ValueError):
            self.build(reason="C:/user")

    def test_crops_exclude_score_lamp_rate(self):
        for box in cap.BOXES.values():
            for other in COMMON.values():
                self.assertTrue(any(box[i+2] <= other[i] or other[i+2] <= box[i] for i in (0, 1)))

    def test_unknown_input_or_changed_png_rejected(self):
        original = self.paths[0]/"title.png"
        (self.paths[0]/"user.txt").write_text("secret")
        with self.assertRaises(ValueError):
            self.build()
        (self.paths[0]/"user.txt").unlink()
        original.write_bytes((self.paths[-1]/"title.png").read_bytes())
        with self.assertRaises(ValueError):
            self.build()
        self.assertTrue(original.exists())
        self.assertFalse(list(self.root.glob("*.zip")))

    def test_reject_extra_and_corruption_before_publication(self):
        good = self.build()
        for mode in ("traversal", "corrupt"):
            bad = self.root/"bad.zip"
            with ZipFile(good) as src, ZipFile(bad, "w") as dst:
                for name in src.namelist():
                    raw = src.read(name)
                    if mode == "corrupt" and name == "manifest.json":
                        raw = raw.replace(b'"charts":7', b'"charts":6')
                    dst.writestr(name, raw)
                if mode == "traversal":
                    dst.writestr("../escape", b"X")
            with self.assertRaises(ValueError):
                archive.extract(bad, self.root/"out", simulated=True)
            self.assertFalse((self.root/"out").exists())
            self.assertFalse((self.root/"escape").exists())
