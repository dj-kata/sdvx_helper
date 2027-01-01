from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from tools import pack_collector as pack
from tools import demo_select_propose as demo
from tools.select_collection_simulate import frame


class CollectorSafety(unittest.TestCase):
    def test_missing_profile_never_opens_input_or_capture(self):
        with TemporaryDirectory() as tmp, patch.object(pack, "__file__", str(Path(tmp)/"entry.py")), \
                patch.dict(pack.os.environ, {"LOCALAPPDATA": tmp}), patch.object(pack, "live") as live, patch("builtins.input", return_value=""), \
                redirect_stdout(StringIO()):
            self.assertEqual(pack.main([]), 1)
            self.assertEqual(pack.main(["--check-calibration"]), 1)
            live.assert_not_called()
            diag, = Path(tmp).rglob("diagnostics.txt")
            self.assertIn("reason: calibration", diag.read_text(encoding="utf-8-sig"))

    def test_separate_attempts(self):
        with TemporaryDirectory() as tmp:
            a = pack.new_root(Path(tmp))
            (a / "test.zip").touch()
            b = pack.new_root(Path(tmp))
            self.assertNotEqual(a, b)
            self.assertEqual(list(b.iterdir()), [])
            self.assertTrue((a / "test.zip").exists())

    def test_focus_and_f9_remain_latched(self):
        for cause in ("F9 stop", "game lost focus"):
            with self.subTest(cause=cause):
                win = pack.PackWin.__new__(pack.PackWin)
                win.target = (12, 15)
                win.foreground = lambda: win.target if cause == "F9 stop" else None
                win.pressed = lambda key: cause == "F9 stop"
                win.watch_once()
                win.foreground = lambda: win.target
                win.pressed = lambda key: False
                win.watch_once()
                with self.assertRaisesRegex(pack.Halt, cause):
                    win.check()

    def test_rotation_and_black_screen(self):
        with TemporaryDirectory() as tmp:
            demo.calibration(Path(tmp))
            detector = pack.ReadyDetector(pack.cap.load_calibration(Path(tmp)/"calibration.json"),
                                          lambda _: None)
            image = frame().transpose(Image.Transpose.ROTATE_90)
            self.assertIsNotNone(detector.normalize(image)[0])
            sample = SimpleNamespace(generation=1, sequence=1, image=image)
            feed = pack.GuardedFeed(SimpleNamespace(poll=lambda: sample), detector,
                                    SimpleNamespace(target=(1, 2)))
            self.assertIs(feed.poll(), sample)
            sample.sequence += 1
            sample.image = Image.new("RGB", image.size)
            # The acquisition gate must not terminate before All can check
            # freshness, skip_before and its deadline. No black frame is valid.
            self.assertIs(feed.poll(), sample)
            self.assertFalse(pack.cap._ui_gate(pack.cap.normalized_rgb(sample.image, detector.geometry)))
            sample.sequence += 1
            sample.image = Image.new("RGB", (300, 500))
            with self.assertRaisesRegex(pack.Halt, "geometry"):
                feed.poll()
