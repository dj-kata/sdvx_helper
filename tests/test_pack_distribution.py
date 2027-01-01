"""Synthetic, offline staging only. Frozen entry is exercised separately in Windows CI."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, PngImagePlugin

from tools import demo_select_propose as demo
from tools.build_pack_calibration import load_bundle, stage_profile
from tools import build_pack_release as release
from tools.select_collection_capture import load_calibration


class PackDistribution(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "模擬 梱包"
        self.root.mkdir()
        demo.calibration(self.root)
        self.source = self.root / "calibration.json"
        self.dest = self.root / "calibration"

    def test_only_validated_labels_and_pixels(self):
        reference = self.root / "reference"
        (reference / "unrelated.log").write_bytes(b"private")
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "PERSONAL-SENTINEL")
        path = reference / "digit_3.png"
        with Image.open(path) as image:
            pixels = image.copy()
        pixels.save(path, pnginfo=info)
        before = load_calibration(self.source)["identity"]
        label = stage_profile(self.source, self.dest)
        profile = self.dest / "right.json"
        after = load_bundle(profile)["identity"]
        self.assertEqual(label, after["json_sha256"])
        self.assertNotIn("reference/", profile.read_text(encoding="ascii"))
        self.assertEqual([r["pixels_sha256"] for r in before["templates"]],
                         [r["pixels_sha256"] for r in after["templates"]])
        self.assertEqual(len(list((self.dest / "refs").iterdir())), 14)
        for member in (self.dest / "refs").iterdir():
            self.assertNotIn(b"PERSONAL-SENTINEL", member.read_bytes())
        self.assertIn(b"PERSONAL-SENTINEL", path.read_bytes())

    def test_missing_slot_or_digit(self):
        data = json.loads(self.source.read_bytes())
        for key in ("right", "digits"):
            with self.subTest(key=key):
                self.source.write_text(json.dumps({**data, key: [] if key == "right" else {}}))
                with self.assertRaises(ValueError):
                    stage_profile(self.source, self.root / key)

    def test_tamper_and_foreign_files(self):
        stage_profile(self.source, self.dest)
        profile = self.dest / "right.json"
        foreign = self.dest / "other.txt"
        foreign.touch()
        with self.assertRaises(ValueError):
            load_bundle(profile)
        foreign.unlink()
        template = next((self.dest / "refs").iterdir())
        template.write_bytes(template.read_bytes() + b"trailing bytes")
        with self.assertRaises(ValueError):
            load_bundle(profile)

    def test_base_and_calibrated_zip_separation(self):
        app = self.root / "app"
        for name in ("PackCollector.exe", "pack_guide.txt", "lib/SpoutGL/Spout.dll",
                     "lib/SpoutGL/_spoutgl.pyd", "lib/PySide6/plugins/platforms/qwindows.dll"):
            (app / name).parent.mkdir(parents=True, exist_ok=True)
            (app / name).touch()
        (app / "commit.txt").write_bytes(b"a" * 40 + b"\n")
        (app / release.NAME).write_bytes(release.TEMPLATE)
        base = self.root / "base.zip"
        output = self.root / "owner.zip"
        with patch.object(release, "check_exe") as run:
            release.emit(app, base, calibrated=False)
            with ZipFile(base) as archive:
                self.assertFalse(any("/calibration/" in s for s in archive.namelist()))
            with self.assertRaises(ValueError):
                release.prepare(base, "0" * 64, self.source, output)
            self.assertFalse(output.exists())
            release.prepare(base, release.digest(base), self.source, output)
            self.assertEqual([c.args[1] for c in run.call_args_list],
                             ["--self-test"] + ["--check-calibration"] * 3)
            self.assertTrue(run.call_args_list[1].kwargs["missing"])
            with ZipFile(output) as archive:
                self.assertIn("PackCollector/calibration/right.json", archive.namelist())
                self.assertIsNone(archive.testzip())
            self.assertEqual(output.with_suffix(".zip.sha256").read_text().split()[0],
                             release.digest(output))
            with self.assertRaises(ValueError):
                release.emit(app, output, calibrated=False)
        (app / "portal-client.dat").touch()
        with self.assertRaises(ValueError):
            release.validate_base(app)
