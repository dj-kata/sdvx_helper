"""Synthetic client frames with real marker templates and a fading footer."""
from pathlib import Path
import unittest
from unittest.mock import Mock

from PIL import Image

from src.classes import detect_mode as Mode, screen_orientation
from src.define import RECT_ONRESULT_VAL0, RECT_ONRESULT_VAL1, RECT_RESULT_MODE
from src.screen_reader import ScreenReader


def client(ex=True):
    game = Image.new("RGB", (1080, 1920), "gray")
    markers = [("onresult", RECT_ONRESULT_VAL0), ("onresult2", RECT_ONRESULT_VAL1)]
    if not ex:
        markers.append(("result_mode_score", RECT_RESULT_MODE))
    for name, box in markers:
        with Image.open(Path(__file__).resolve().parents[1] / "resources" / f"{name}.png") as image:
            game.paste(image, box[:2])
    frame = Image.new("RGB", (1920, 1080))
    frame.paste(game.resize((608, 1080), Image.Resampling.LANCZOS), (656, 0))
    return frame


def fade(frame, rows, value=10):
    image = frame.copy()
    if rows:
        image.paste((value,) * 3, (656, 1080-rows, 1264, 1080))
    return image


class PortraitTests(unittest.TestCase):
    def test_footer(self):
        for ex in (True, False):
            frame = client(ex)
            for orient in (screen_orientation.top_up, screen_orientation.top_right):
                reader = ScreenReader(Mock(), orient)
                for rows, value in ((0, 0), (21, 10), (14, 0), (21, 21)):
                    with self.subTest(ex=ex, orientation=orient, rows=rows, value=value):
                        image = fade(frame, rows, value)
                        reader.update_screen(image.rotate(-orient.rotate_angle(), expand=True), diagnostics=True)
                        self.assertEqual(reader.normalization_evidence["content_box"], (656, 0, 1264, 1080))
                        self.assertEqual(reader.detect_screen(), Mode.result_exscore if ex else Mode.result)

    def test_fresh_bounds_and_private_strip(self):
        reader = ScreenReader(Mock(), screen_orientation.top_up)
        reader.update_screen(fade(client(), 21), diagnostics=True)
        evidence = reader.normalization_evidence
        self.assertEqual(evidence["luma_box"], (656, 0, 1264, 1059))
        self.assertEqual(evidence["reason"], "portrait_fit")
        strip = reader.capture_diagnostic_regions(result=True)[1]["footer"]
        self.assertEqual(strip.size, (96, 48))
        self.assertEqual(strip.getpixel((48, 47)), 10)
        for size, box in [((960, 600), (336, 44, 624, 556)),
                          ((960, 540), (328, 0, 632, 540)),
                          ((360, 800), (0, 80, 360, 720)),
                          ((960, 540), (330, 6, 630, 514)),
                          ((960, 540), (0, 0, 960, 540))]:
            image = Image.new("RGB", size)
            image.paste("gray", box)
            reader.update_screen(image, diagnostics=True)
            self.assertEqual(reader.normalization_evidence["content_box"], box)
        black = Image.new("RGB", (960, 540))
        reader.update_screen(black, diagnostics=True)
        self.assertEqual(reader.normalization_evidence["reason"], "no_signal")
        self.assertNotIn("footer", reader.capture_diagnostic_regions(result=True)[1])
        self.assertFalse(reader.detect_screen().is_result_screen())

    def test_pivot_and_rotated_portrait_keep_all_rows(self):
        for size in ((1080, 1920), (1440, 2560), (2160, 3840)):
            frame = Image.new("RGB", size, "gray")
            frame.paste("black", (0, size[1]-32, *size))
            for orientation in screen_orientation:
                reader = ScreenReader(Mock(), orientation)
                reader.update_screen(frame.rotate(-orientation.rotate_angle(), expand=True), diagnostics=True)
                self.assertEqual(reader.normalization_evidence["content_box"], (0, 0, *size))
                self.assertEqual(reader.corrected_screen.size, (1080, 1920))
                self.assertEqual(reader.corrected_screen.getpixel((540, 1919)), (0, 0, 0))
