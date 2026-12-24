"""Synthetic coordinate and confidence tests; no real captures or GUI imports."""
import json
from pathlib import Path
import tempfile
import unittest
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from tools import select_propose_image as image


# Independent, deliberately simple 5x7 glyphs. Each has an unambiguous large
# shape and occupies the intended digit cell without relying on the classifier.
GLYPHS = (
    ("01110", "11011", "11011", "11011", "11011", "11011", "01110"),
    ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    ("10010", "10010", "10010", "11111", "00010", "00010", "00010"),
    ("11111", "10000", "10000", "11110", "00001", "00001", "11110"),
    ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    ("11111", "00001", "00010", "00100", "00100", "00100", "00100"),
    ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
)


def draw_digit(draw, digit, x, y, shift=0):
    for j, row in enumerate(GLYPHS[digit]):
        for i, bit in enumerate(row):
            if bit == "1":
                left = x + 3 + i*4 + shift
                top = y + j*5
                draw.rectangle((left, top, left+3, top+4), fill="white")


def draw_levels(levels=(3, 8, 16, None), selected=2, shift=0):
    im = Image.new("RGB", (488, 112))
    d = ImageDraw.Draw(im)
    tabs = (44, 158, 273, 387)
    if selected is not None:
        t = tabs[selected]
        d.rectangle((t, 4, t+61, 15), fill="white")
    for x, level in zip((47, 162, 276, 391), levels):
        if level is not None:
            draw_digit(d, level//10, x, 27, shift)
            draw_digit(d, level%10, x+27, 27, shift)
    return im


def synthetic_jacket():
    x, y = np.meshgrid(np.arange(384), np.arange(384))
    return Image.fromarray(np.stack(((3*x+5*y+17)%256, (11*x+7*y+31)%256,
                                    (13*x+19*y+47)%256), axis=2).astype(np.uint8))


def right_image(label):
    im = Image.new("RGB", (84, 72))
    d = ImageDraw.Draw(im)
    level = (3, 8, 16)[label]
    draw_digit(d, level // 10, 17, 9)
    draw_digit(d, level % 10, 42, 9)
    d.rectangle((8 + label*16, 52, 20 + label*16, 61), fill="white")
    return im


def capture(levels=(3, 8, 16, None), selected=2, shift=0, right=2):
    title = Image.new("RGB", (384, 68))
    d = ImageDraw.Draw(title)
    d.rectangle((4, 4, 17, 15), fill="white")
    d.rectangle((31, 37, 44, 50), fill="white")
    title_right = Image.new("RGB", (408, 42))
    ImageDraw.Draw(title_right).rectangle((4, 6, 17, 18), fill="white")
    return {"jacket.png": synthetic_jacket(), "levels.png": draw_levels(levels, selected, shift),
            "difficulty.png": right_image(right), "title.png": title, "title_right.png": title_right}


def read_png(path, size):
    with Image.open(path) as source:
        if source.format != "PNG" or source.size != size:
            raise ValueError("invalid image")
        return source.convert("RGB")


class SelectProposeImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "calibration.json"
        self.spec = {"digits": {}}
        for digit in range(10):
            name = f"d{digit}.png"
            im = Image.new("RGB", (488, 112))
            draw_digit(ImageDraw.Draw(im), digit, 74, 27)
            im.save(self.root / name)
            self.spec["digits"][str(digit)] = [{"image": name, "slot": "nov", "position": "ones"}]
        self.spec["right"] = []
        for idx, (slot, level) in enumerate((("nov", 3), ("adv", 8), ("exh", 16))):
            name = f"right{idx}.png"
            right_image(idx).save(self.root / name)
            self.spec["right"].append({"image": name, "slot": slot, "level": level})

    def calibration(self):
        self.path.write_text(json.dumps(self.spec), encoding="utf8")
        return image.load_calibration(self.path, read_png)

    def test_legacy_roi_independent_expected_and_imagehash(self):
        from imagehash import average_hash
        im = synthetic_jacket()
        expected = "55aa55145677aa55"
        self.assertEqual(str(average_hash(im.crop((16, 17, 368, 369)))), expected)
        self.assertEqual(image.legacy_hash(im), expected)
        # This fixture actually detects a one-pixel coordinate error.
        self.assertNotEqual(str(average_hash(im.crop((17, 17, 369, 369)))), expected)
        self.assertEqual(image.legacy_hash(Image.new("RGB", (384, 384), "white")), "0"*16)

    def test_selection_levels_leading_zero_right_and_features(self):
        calibration = self.calibration()
        result = image.analyze_images(capture(), calibration)
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["slot"], "exh")
        self.assertEqual(result["levels"], [3, 8, 16, None])
        self.assertTrue(result["level_details"][0]["leading_zero"])
        self.assertEqual(result["level_details"][3]["status"], "blank")
        self.assertEqual(result["right_check"]["status"], "match")
        self.assertEqual(result["hash8"], "55aa55145677aa55")
        self.assertEqual(result["hash16"], "ce7318ce6318ce6319ce6319cc6339ce6339cc6339cc67398c63398ce7398c63")
        features = result.pop("features")
        self.assertEqual([len(x) for x in features], [380*28, 380*29, 404*30])
        self.assertTrue(all(x.dtype == np.uint8 for x in features))
        self.assertEqual(tuple(int(x[0]) for x in features), (0, 0, 0))
        json.dumps(result, allow_nan=False)
        self.assertEqual(image.analyze_images(capture(shift=1), calibration)["levels"], [3, 8, 16, None])
        self.assertEqual(image.analyze_images(capture(shift=-1), calibration)["levels"], [3, 8, 16, None])

    def test_dark_tie_and_ambiguous_selection(self):
        calibration = self.calibration()
        dark = capture(selected=None)
        self.assertIn("slot_tie", image.analyze_images(dark, calibration)["reasons"])
        tie = capture(selected=0)
        ImageDraw.Draw(tie["levels.png"]).rectangle((158, 4, 219, 15), fill="white")
        self.assertIn("slot_tie", image.analyze_images(tie, calibration)["reasons"])
        ambiguous = capture(selected=0)
        ImageDraw.Draw(ambiguous["levels.png"]).rectangle((158, 4, 219, 15), fill=(250, 250, 250))
        self.assertIn("slot_ambiguous", image.analyze_images(ambiguous, calibration)["reasons"])

    def test_partial_zero_unknown_and_missing_template(self):
        calibration = self.calibration()
        partial = capture()
        ImageDraw.Draw(partial["levels.png"]).rectangle((47, 20, 73, 69), fill="black")
        result = image.analyze_images(partial, calibration)
        self.assertIsNone(result["levels"][0])
        self.assertEqual(result["level_details"][0]["status"], "partial")
        self.assertIn("level_partial", result["reasons"])
        zero = image.analyze_images(capture(levels=(0, 8, 16, None)), calibration)
        self.assertIn("level_zero", zero["reasons"])
        self.assertIsNone(zero["levels"][0])
        # A flat white digit region is not a plausible digit or blank cell.
        unknown = capture()
        ImageDraw.Draw(unknown["levels.png"]).rectangle((47, 20, 73, 69), fill="white")
        result = image.analyze_images(unknown, calibration)
        self.assertIn("level_uncertain", result["reasons"])
        self.assertIsNone(result["levels"][0])
        del self.spec["digits"]["3"]
        result = image.analyze_images(capture(), self.calibration())
        self.assertIn("digit_calibration_incomplete", result["reasons"])
        self.assertEqual(result["levels"], [None]*4)
        self.assertEqual(result["level_details"][3]["status"], "blank")

    def test_flat_saturated_right_badge_cannot_supply_evidence(self):
        feature = image._right_feature(Image.new("RGB", (84, 72), "red"))
        self.assertFalse(image._right_valid(feature))
        refs = {("nov", 3): [feature], ("adv", 8): [image._right_feature(right_image(1))]}
        self.assertEqual(image.right_measure(Image.new("RGB", (84, 72), "red"),
                                             refs, "nov", 3)["status"], "unverified")

    def test_right_legacy_json_with_low_signal_reference(self):
        # A structurally valid reference with a colored background or a
        # missing region cannot be a label for that region. Left calibration
        # stays usable, including when all optional right references fail.
        for idx in range(3):
            Image.new("RGB", (84, 72), (86, 40, 48)).save(self.root / f"right{idx}.png")
        calibration = self.calibration()
        templates = [r for r in calibration["identity"]["templates"] if r.get("right")]
        self.assertEqual(len(templates), 3)
        self.assertTrue(all(not r["valid_slot"] and not r["valid_level"] for r in templates))
        result = image.analyze_images(capture(), calibration)
        self.assertEqual(result["levels"], [3, 8, 16, None])
        self.assertEqual(result["right_check"]["status"], "unverified")
        self.assertEqual(result["right_check"]["slot_details"]["label_count"], 0)
        self.assertEqual(result["right_check"]["level_details"]["label_count"], 0)
        self.assertEqual(result["reasons"], [])

    def test_right_conflict_unverified_and_empty_title(self):
        calibration = self.calibration()
        conflict = image.analyze_images(capture(right=1), calibration)
        self.assertEqual(conflict["right_check"]["status"], "conflict")
        self.assertIn("right_conflict", conflict["reasons"])
        self.spec["right"] = []
        empty = image.analyze_images(capture(), self.calibration())
        self.assertEqual(empty["right_check"]["status"], "unverified")
        self.assertNotIn("right_conflict", empty["reasons"])
        invalid = capture()
        invalid["title_right.png"] = Image.new("RGB", (408, 42))
        result = image.analyze_images(invalid, calibration)
        self.assertIsNone(result["features"])
        self.assertIn("title_unverified", result["reasons"])
        invalid["title_right.png"] = Image.new("RGB", (408, 42), "gray")
        self.assertIsNone(image.analyze_images(invalid, calibration)["features"])

    def test_calibration_identity_changes_with_bytes(self):
        first = self.calibration()["identity"]
        self.assertEqual(first["json_sha256"], sha256(self.path.read_bytes()).hexdigest())
        self.assertTrue(first["complete_digits"])
        # Alter a non-glyph pixel: same digit crop, but identity should change.
        path = self.root / "d0.png"
        with Image.open(path) as im:
            modified = im.convert("RGB")
        modified.putpixel((0, 0), (5, 6, 7))
        modified.save(path)
        next_identity = self.calibration()["identity"]
        self.assertNotEqual(first, next_identity)
        self.assertEqual(first["json_sha256"], next_identity["json_sha256"])

    def test_calibration_rejects_path_escape_and_duplicate_keys(self):
        self.spec["digits"]["0"][0]["image"] = "../outside.png"
        with self.assertRaisesRegex(ValueError, "calibration directory"):
            self.calibration()
        self.path.write_text('{"digits":{},"digits":{}}', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            image.load_calibration(self.path, read_png)

    def test_calibration_bounds_and_exact_snapshot_decoder(self):
        self.path.write_text(json.dumps(self.spec), encoding="utf8")
        with patch.object(image, "MAX_CALIBRATION_BYTES", 5):
            with self.assertRaisesRegex(ValueError, "too large"):
                image.load_calibration(self.path, read_png)
        with patch.object(image, "MAX_TEMPLATE_BYTES", 5):
            with self.assertRaisesRegex(ValueError, "too large"):
                image.load_calibration(self.path, read_png)
        with patch.object(image, "MAX_REFERENCES", 2):
            with self.assertRaisesRegex(ValueError, "too many"):
                image.load_calibration(self.path, read_png)
        reads = []
        def read_bytes(path, limit):
            reads.append(path)
            return image._bounded_bytes(path, limit)
        def decode(payload, size):
            with Image.open(BytesIO(payload)) as im:
                self.assertEqual(im.size, size)
                self.assertEqual(im.format, "PNG")
                return im.convert("RGB")
        def no_path_reader(*_):
            self.fail("exact snapshot decoder should bypass path reader")
        cal = image.load_calibration(self.path, no_path_reader, read_bytes=read_bytes, decode_png=decode)
        self.assertTrue(cal["identity"]["complete_digits"])
        self.assertEqual(len(reads), len(set(reads)))  # each payload read once
        self.assertEqual(len(reads), 14)

    def test_wrong_dimensions_and_flat_jacket_do_not_propose(self):
        calibration = self.calibration()
        raw = capture()
        raw["difficulty.png"] = Image.new("RGB", (83, 72))
        result = image.analyze_images(raw, calibration)
        self.assertIn("invalid_image:difficulty.png", result["reasons"])
        self.assertIsNone(result["hash16"])
        raw = capture()
        raw["jacket.png"] = Image.new("RGB", (384, 384), "white")
        result = image.analyze_images(raw, calibration)
        self.assertIn("flat_jacket", result["reasons"])
        self.assertIsNone(result["hash16"])


if __name__ == "__main__":
    unittest.main()
