"""Pure UI models and path boundary tests; no Qt application is started."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from hashlib import sha256
from PIL import Image
from tools.select_capture import capture_digest
from tools.select_propose import SIZES
from tools.select_review_ui import (
    approval_images, capture_order, chart_label, chart_search, group_label, image_bytes,
    slot_label, visible_checked,
)


class ReviewUIModelTest(unittest.TestCase):
    def setUp(self):
        self.charts = {
            "key_a": {"song": "song1", "title": "<同名>", "slot": "nov", "level": 3},
            "key_b": {"song": "song1", "title": "<同名>", "slot": "APPEND", "level": 17},
            "key_c": {"song": "song2", "title": "<同名>", "slot": "adv", "level": 8},
        }

    def test_visible_selection_no_hidden_rows_or_repeat(self):
        rows = [{"source": "a", "slot": "adv"}, {"source": "b", "slot": "nov"}]
        self.assertEqual(visible_checked(capture_order(rows), {"a", "b", "hidden"}), ["b", "a"])
        self.assertEqual(visible_checked(rows[1:], {"a", "b", "hidden"}), ["b"])

    def test_chart_search_distinguishes_same_titles(self):
        self.assertEqual(set(chart_search(self.charts, "<同名>")), set(self.charts))
        self.assertEqual(chart_search(self.charts, "<同名> SONG2"), ["key_c"])
        self.assertEqual(chart_search(self.charts, "key_b", "APPEND"), ["key_b"])
        self.assertEqual(chart_search(self.charts, "song2", "APPEND"), [])
        master = {"titles": {"song1": ["<同名>", "Artist1"], "song2": ["<同名>", "Artist2"]}}
        self.assertEqual(chart_search(self.charts, "artist2", master=master), ["key_c"])
        self.assertIn("第4枠", chart_label(self.charts, "key_b"))
        self.assertNotIn("MXM", chart_label(self.charts, "key_b"))
        self.assertEqual(slot_label(None), "枠未確定")

    def test_group_warning_counts_are_capture_counts(self):
        session = SimpleNamespace(inputs=SimpleNamespace(charts=self.charts),
                                  effective_key=lambda source: "key_a",
                                  warnings=lambda source: ["right"] if source == "a" else [])
        rows = [
            {"source": "a", "right_check": {"visual_review_required": True}},
            {"source": "b", "right_check": {"visual_review_required": False}},
        ]
        label = group_label(rows, session)
        self.assertIn("撮影2件、警告1件", label)
        self.assertIn("右欄要目視1件", label)
        self.assertIn("song1", label)

    def test_image_path_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / "chart_a"
            folder.mkdir()
            path = folder / "jacket.png"
            Image.new("RGB", (384, 384)).save(path)
            inputs = SimpleNamespace(root=root)
            row = {"source": "chart_a", "available_images": ["jacket.png"]}
            self.assertEqual(image_bytes(inputs, row, "jacket.png"), path.read_bytes())
            with self.assertRaises(ValueError):
                image_bytes(inputs, row, "../secret.png")
            with self.assertRaises(ValueError):
                image_bytes(inputs, dict(row, source="../chart_a"), "jacket.png")
            with self.assertRaises(ValueError):
                image_bytes(inputs, dict(row, source=str(folder)), "jacket.png")
            Image.new("RGB", (1, 1)).save(path)
            with self.assertRaises(ValueError):
                image_bytes(inputs, row, "jacket.png")

    def test_confirmation_snapshot_detects_image_and_meta_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / "chart_a"
            folder.mkdir()
            for name, size in SIZES.items():
                Image.new("RGB", size).save(folder / name)
            meta = folder / "meta.json"
            meta.write_bytes(b'{"stable":true}')
            row = {"source": folder.name,
                   "digest": capture_digest((p.name, p.read_bytes())
                                            for p in sorted(folder.glob("*.png"))),
                   "meta_sha256": sha256(meta.read_bytes()).hexdigest()}
            inputs = SimpleNamespace(root=root)
            self.assertEqual(set(approval_images(inputs, row)), set(SIZES))
            meta.write_bytes(b'{"stable":false}')
            with self.assertRaises(ValueError):
                approval_images(inputs, row)
            meta.write_bytes(b'{"stable":true}')
            Image.new("RGB", SIZES["jacket.png"], "white").save(folder / "jacket.png")
            with self.assertRaises(ValueError):
                approval_images(inputs, row)

    def test_symlink_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / "chart_a"
            folder.mkdir()
            target = root / "other.png"
            Image.new("RGB", (384, 384)).save(target)
            try:
                (folder / "jacket.png").symlink_to(target)
            except (OSError, NotImplementedError):
                # Some Windows systems have no symlink privilege. In that
                # configuration this particular path cannot be reproduced.
                return
            with self.assertRaises(ValueError):
                image_bytes(SimpleNamespace(root=root),
                            {"source": "chart_a", "available_images": ["jacket.png"]}, "jacket.png")


if __name__ == "__main__":
    unittest.main()
