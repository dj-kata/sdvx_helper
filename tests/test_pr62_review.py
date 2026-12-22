"""Regression coverage for the local review and exception merge workflow."""

import bz2
import pickle
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from tools import select_register as reg
from tools.select_register import read, write


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "captures"
        self.work = self.base / "work"
        self.output = self.work / "addon.json"
        titles = {song: [song, "", "", 1, None, 12, 15] for song in "ABC"}
        master = self.base / "master"
        master.write_bytes(bz2.compress(pickle.dumps({"titles": titles})))
        self.enterContext(patch.object(reg, "MASTER", master))
        self.exh = next(
            key
            for key, chart in reg.catalog(titles).items()
            if chart["song"] == "A" and chart["slot"] == "exh"
        )
        self.append = next(
            k
            for k, c in reg.catalog(titles).items()
            if c["song"] == "A" and c["slot"] == "APPEND"
        )
        folder = self.root / "chart_1"
        folder.mkdir(parents=True)
        image = Image.new("RGB", (384, 384))
        image.paste("white", (59, 36, 199, 176))
        image.save(folder / "jacket.png")
        reg.run(self.root, self.work)

    def approve(self, key):
        row = read(self.work / "review.json")["captures"][0]
        write(
            self.work / "decisions.json",
            {
                row["source"]: {
                    "key": key,
                    "digest": row["digest"],
                    "status": "approved",
                    "stable_normal": True,
                }
            },
        )
        reg.run(self.root, self.work)

    def two_groups(self, condition="jp_v1"):
        inputs = []
        for name, display, songs in [
            ("first", "jp_v1", ["A", "B"]),
            ("second", condition, []),
        ]:
            data = read(self.output)
            data["exceptions"][name] = {
                "kind": "shared" if songs else "no_image",
                "condition": display,
                "songs": songs,
                "samples": ["ab" * 32],
                "incomplete": False,
            }
            path = self.base / (name + ".json")
            write(path, data)
            inputs.append(path)
        return inputs

    def test_correcting_same_capture_stops(self):
        self.approve(self.exh)
        before = self.output.read_bytes()
        with self.assertRaises(ValueError):
            self.approve(self.append)
        self.assertEqual(before, self.output.read_bytes())

        path = self.work / "decisions.json"
        decisions = read(path)
        decisions["chart_1"].update(status="rejected", key=self.exh)
        write(path, decisions)
        with self.assertRaisesRegex(ValueError, "chart_1.*新規作業先"):
            reg.run(self.root, self.work)
        self.assertEqual(before, self.output.read_bytes())
        self.approve(self.exh)
        self.assertEqual(before, self.output.read_bytes())

    def test_independent_captures_same_song(self):
        self.approve(self.exh)
        second = self.root / "chart_2"
        second.mkdir()
        (second / "jacket.png").write_bytes(
            (self.root / "chart_1" / "jacket.png").read_bytes()
        )
        decisions = read(self.work / "decisions.json")
        decisions["chart_2"] = decisions["chart_1"] | {"key": self.append}
        write(self.work / "decisions.json", decisions)
        reg.run(self.root, self.work)
        self.assertEqual(set(read(self.output)["normal"]), {self.exh, self.append})

    def test_duplicate_sample_across_runs(self):
        inputs = self.two_groups()
        empty = self.base / "empty"
        empty.mkdir()
        reg.run(empty, self.work, inputs[:1])
        before = self.output.read_bytes()
        with self.assertRaises(ValueError):
            reg.run(empty, self.work, inputs[1:])
        self.assertEqual(before, self.output.read_bytes())

        initial = read(inputs[0])["exceptions"]["first"]
        data = read(inputs[1])
        for field, changed in [("songs", ["A", "C"]), ("incomplete", True)]:
            data["exceptions"]["second"] = initial | {field: changed}
            write(inputs[1], data)
            with self.assertRaisesRegex(ValueError, f"first / second.*{field}"):
                reg.run(empty, self.work, inputs[1:])
            self.assertEqual(before, self.output.read_bytes())
        data["exceptions"]["second"] = initial | {"songs": ["B", "A"]}
        write(inputs[1], data)
        reg.run(empty, self.work, inputs[1:])
        self.assertEqual(len(read(self.output)["exceptions"]), 2)

    def test_different_display_conditions_remain_independent(self):
        inputs = self.two_groups("other_v1")
        reg.run(self.root, self.work, inputs)
        self.assertEqual(len(read(self.output)["exceptions"]), 2)

        row = read(self.work / "review.json")["captures"][0]
        groups = {
            name: {
                "kind": "no_image",
                "condition": name,
                "songs": [],
                "incomplete": True,
                "approved_sources": {row["source"]: row["digest"]},
            }
            for name in ("local_a", "local_b")
        }
        write(self.work / "exceptions.json", groups)
        reg.run(self.root, self.work)
        capture = self.check_report("exception", 0)
        self.assertEqual(capture["exceptions"], ["local_a", "local_b"])
        page = (self.work / "review.html").read_text(encoding="utf8")
        for name in groups:
            self.assertIn(name, page)

    def check_report(self, status, count):
        report = read(self.work / "review.json")
        capture = report["captures"][0]
        page = (self.work / "review.html").read_text(encoding="utf8")
        self.assertEqual(capture["status"], status)
        self.assertIn("status = " + status, page)
        self.assertEqual(report["counts"]["exh"]["approved"], count)
        return capture

    def test_review_html_shows_current_status(self):
        """画像が1件だけあり、現在の承認状態がHTMLにも掲載される。"""
        self.check_report("pending", 0)
        self.approve(self.exh)
        self.check_report("approved", 1)
        capture = read(self.work / "review.json")["captures"][0]
        self.assertEqual(capture["status"], "approved")
        page = (self.work / "review.html").read_text(encoding="utf-8")
        self.assertTrue(
            "approved" in page or "承認済" in page,
            "approved capture still displayed as pending",
        )

    def test_same_chart_different_value_preserves_previous_output(self):
        self.approve(self.exh)
        before = self.output.read_bytes()
        incoming = read(self.output)
        incoming["normal"][self.exh] = "a5" * 32
        submission = self.base / "incoming.json"
        write(submission, incoming)
        with self.assertRaises(ValueError):
            reg.run(self.root, self.work, [submission])
        self.assertEqual(self.output.read_bytes(), before)
        capture = self.check_report("approved", 0)
        self.assertEqual(capture["merged_status"], "conflict")
        page = (self.work / "review.html").read_text(encoding="utf8")
        for label in (
            "title = A",
            "slot = exh",
            "merged_status = conflict",
            "最終正常版",
            capture["reason"],
        ):
            self.assertIn(label, page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
