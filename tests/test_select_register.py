"""Synthetic inputs only. Also usable as a two-collector demonstration."""

import bz2
import pickle
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from src.select_ahash16 import pack, region, registration_hash, select_hash
from tools import select_register as reg


def pattern():
    image = Image.new("RGB", (384, 384))
    image.putdata(
        [
            (
                (3 * x + 5 * y + 17) % 256,
                (11 * x + 7 * y + 31) % 256,
                (13 * x + 19 * y + 47) % 256,
            )
            for y in range(384)
            for x in range(384)
        ]
    )
    return image


def quadrant():
    image = Image.new("RGB", (384, 384))
    image.paste("white", (59, 36, 199, 176))
    return image


class HashTests(unittest.TestCase):
    def test_uniform(self):
        for color in ("black", "red"):
            image = Image.new("RGB", (384, 384), color)
            self.assertEqual(select_hash(image), 0)
            with self.assertRaises(ValueError):
                registration_hash(image)

    def test_bounds(self):
        image = quadrant()
        self.assertEqual(region(image.size), (59, 36, 339, 316))
        expected = "ff00" * 8 + "0000" * 8
        self.assertEqual(registration_hash(image), expected)
        image.paste("white", (339, 0, 384, 384))
        image.paste("white", (0, 0, 59, 384))
        self.assertEqual(registration_hash(image), expected)
        with self.assertRaises(ValueError):
            select_hash(image.crop(region(image.size)))

    def test_screen(self):
        image = pattern()
        screen = Image.new("RGB", (1080, 1920))
        screen.paste(image, (78, 225))
        self.assertEqual(region(screen.size), (137, 261, 417, 541))
        self.assertEqual(
            registration_hash(image),
            "ce7318ce6318ce6319ce6319cc6339ce6339cc6339cc67398c63398ce7398c63",
        )
        self.assertEqual(select_hash(screen), select_hash(image))

    def test_equal_mean(self):
        value = pack([0] + [1] * 254 + [2])
        encoded = value.to_bytes(32, "big").hex()
        self.assertEqual(encoded, "0" * 63 + "1")
        self.assertEqual(int.from_bytes(bytes.fromhex(encoded), "big"), value)


def demo(base):
    for label, image in zip(("a", "b"), (quadrant(), pattern())):
        folder = base / label / "chart_1"
        folder.mkdir(parents=True)
        image.save(folder / "jacket.png")
        work = base / (label + "_work")
        work.mkdir()
        (work / "DEMO").touch()
        reg.run(folder.parent, work)
        row = reg.read(work / "review.json")["captures"][0]
        key = sorted(reg.read(work / "charts.json"))[int(label == "b")]
        reg.write(
            work / "decisions.json",
            {
                "chart_1": {
                    "key": key,
                    "digest": row["digest"],
                    "status": "approved",
                    "stable_normal": True,
                }
            },
        )
        reg.run(folder.parent, work)


class RegisterTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        master = self.base / "master"
        titles = {s: [s, "", "", 1, None, 0, 15] for s in ("A", "B")}
        master.write_bytes(bz2.compress(pickle.dumps({"titles": titles})))
        mock = patch.object(reg, "MASTER", master)
        mock.start()
        self.addCleanup(mock.stop)
        demo(self.base)
        self.work = self.base / "a_work"
        self.output = self.work / "addon.json"
        self.other = self.base / "b_work" / "addon.json"
        self.root = self.base / "a"

    def test_merge(self):
        keys = reg.read(self.work / "missing.json")
        self.assertEqual(len(keys), 3)
        task = self.base / "keys"
        task.write_text(next(iter(keys)))
        reg.run(self.root, self.work, assign=task)
        self.assertEqual(len(reg.read(self.work / "assignment.json")), 1)
        reg.run(self.root, self.work, [self.other])
        before = self.output.read_bytes()
        self.assertEqual(len(reg.read(self.output)["normal"]), 2)
        reg.run(self.root, self.work, [self.other])
        self.assertEqual(before, self.output.read_bytes())

    def test_invalid_preserves_output(self):
        before = self.output.read_bytes()
        data = reg.read(self.output)
        key = next(iter(data["normal"]))
        for change in [
            {"master": "old"},
            {"version": "2"},
            {"algorithm": "bad"},
            {"normal": {"unknown": "f" * 64}},
            {"normal": {key: "a"}},
            {"normal": {key: "f" * 64}},
        ]:
            reg.write(self.other, data | change)
            with self.assertRaises(ValueError):
                reg.run(self.root, self.work, [self.other])
            self.assertEqual(before, self.output.read_bytes())
        self.assertIn(key, reg.read(self.work / "review.json")["conflicts"])

    def test_transition_and_stale(self):
        folder = self.root / "chart_1"
        reg.write(folder / "meta.json", {"transition": True})
        with self.assertRaises(ValueError):
            reg.run(self.root, self.work)
        reg.write(folder / "meta.json", {})
        (folder / "jacket.png").write_bytes(b"broken")
        self.assertIn("error", reg.scan(self.root, self.work)[0])

    def test_exceptions(self):
        row = reg.read(self.base / "b_work" / "review.json")["captures"][0]
        reg.write(
            self.work / "exceptions.json",
            {
                "alt": {
                    "kind": "shared",
                    "condition": "jp",
                    "songs": ["A", "B"],
                    "incomplete": True,
                    "approved_sources": {"chart_1": row["digest"]},
                }
            },
        )
        reg.write(self.work / "decisions.json", {})
        reg.run(self.base / "b", self.work)
        data = reg.read(self.output)
        self.assertEqual(data["exceptions"]["alt"]["samples"], [row["hash"]])
        self.assertNotIn("chart_1", str(data))

    def test_confirmed_exception_key_blocks_other_value_not_other_slot(self):
        work = self.base / "fresh"
        work.mkdir()
        (work / "DEMO").touch()
        data = reg.read(self.output)
        key = next(iter(data["normal"]))
        charts = reg.read(self.work / "charts.json")
        song = charts[key]["song"]
        sibling = next(k for k,c in charts.items() if c["song"] == song and k != key)
        row = reg.read(self.base / "b_work" / "review.json")["captures"][0]
        source = self.base / "b"
        reg.write(work / "exceptions.json", {"fixture": dict(
            kind="no_image", songs=[song], condition="all", incomplete=True,
            approved_sources={"chart_1": row["digest"]})})
        for k in (sibling, key):
            reg.write(work / "decisions.json", {"chart_1": dict(
                key=k, digest=row["digest"], status="example")})
            if k == sibling:
                reg.run(source, work, [self.output])
                before = (work / "addon.json").read_bytes()
            else:
                with self.assertRaisesRegex(ValueError, "same chart"):
                    reg.run(source, work, [self.output])
                self.assertEqual(before, (work / "addon.json").read_bytes())
                self.assertIn(key, reg.read(work / "review.json")["conflicts"])

    def test_no_image_and_variants(self):
        groups = {}
        group = {
            "kind": "no_image",
            "songs": [],
            "condition": "all",
            "incomplete": True,
            "samples": ["1" * 64],
        }
        reg.add_group(groups, "generic", group)
        reg.add_group(groups, "generic", group | {"samples": ["2" * 64]})
        self.assertEqual(len(groups["generic"]["samples"]), 2)
        reg.validate({"normal": {}, "exceptions": groups}, {}, {})
        with self.assertRaises(ValueError):
            reg.add_group(groups, "generic", group | {"condition": "other"})

    def test_reverse(self):
        charts = {k: {"song": k[0]} for k in ("a1", "a2", "b1")}
        values = [("a1", "1"), ("a2", "1")]
        self.assertFalse(reg.merge(values, {}, charts)[1])
        self.assertEqual(reg.merge(values + [("b1", "1")], {}, charts)[1], set(charts))
        self.assertEqual(len(reg.merge(values + [("b1", "3")], {}, charts)[2]), 2)
        self.assertTrue(reg.merge(values, {"x": {"samples": ["1"]}}, charts)[1])


if __name__ == "__main__":
    demo(Path(sys.argv[1]))
