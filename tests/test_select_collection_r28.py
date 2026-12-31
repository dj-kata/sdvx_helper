"""Independent synthetic storage comparisons; no gameplay data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from tools.select_collection_capture import BOXES, SIZE, SLOTS, Catalog, Signature, _timed_capture
from tools.demo_select_propose import levels_image


def scene():
    parts = {name: Image.new("RGB", (r-x, b-y), (28, 28, 28))
             for name, (x, y, r, b) in BOXES.items()}
    parts["levels"] = levels_image((4, 10, 15, 19), SLOTS[0])
    jacket = ImageDraw.Draw(parts["jacket"])
    jacket.polygon(((120, 25), (325, 130), (260, 295)), fill=(170, 210, 210))
    jacket.ellipse((55, 150, 236, 345), fill=(220, 100, 40))
    for key, y in (("title", 9), ("title", 41), ("title_right", 11)):
        draw = ImageDraw.Draw(parts[key])
        for x in (21, 38, 49, 65):
            draw.line((x, y, x, y+15, x+8, y+15, x+8, y+7), fill="white", width=3)
    return parts


class Recapture(unittest.TestCase):
    levels = (4, 10, 15, 19)
    info = {"method": "screen", "geometry": (SIZE, (0, 0, *SIZE), False, 0),
            "stable_frames": 5, "stable_ms": 680, "still_input": False,
            "collection_slot": SLOTS[0], "capture_region": None}

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parts = scene()
        self.logs = []
        self.second = {key: image.copy() for key, image in self.parts.items()}
        self.second["jacket"].putpixel((3, 4), (230, 33, 19))
        with Catalog(self.root, status=self.logs.append) as cat:
            self.original = cat.save(self.parts, Signature.make(self.parts), self.info,
                                     slot=SLOTS[0], levels=self.levels)

    def check_duplicate(self, cat, parts=None, *, info=None, slot=SLOTS[0], levels=None):
        parts = self.second if parts is None else parts
        return cat.duplicate(Signature.make(parts), parts=parts,
                             info=self.info if info is None else info,
                             slot=slot, levels=self.levels if levels is None else levels)

    def test_legacy_and_input_wait_recapture_both_directions(self):
        legacy = dict(self.info, method="spout")
        timed = dict(legacy, collection_mode="down", quality_origin="DOWN", quality_ms=250, elapsed_ms=260)
        del timed["stable_frames"], timed["stable_ms"]
        for number, (saved, current) in enumerate(((legacy, timed), (timed, legacy), (timed, timed))):
            root = self.root / str(number)
            with Catalog(root) as cat:
                original = cat.save(self.parts, Signature.make(self.parts), saved,
                                    slot=SLOTS[0], levels=self.levels)
            with Catalog(root) as cat:
                self.assertEqual(self.check_duplicate(cat, info=current), original)
                self.assertIsNone(self.check_duplicate(cat, info=dict(timed, elapsed_ms=249)))
                self.assertIsNone(self.check_duplicate(cat, info=timed, slot=SLOTS[1]))

    def timed(self, quality, elapsed):
        return dict(method="spout", collection_mode="down", quality_origin="DOWN",
                    quality_ms=quality, elapsed_ms=elapsed, geometry=self.info["geometry"],
                    still_input=False, collection_slot=SLOTS[0], capture_region=None)

    def test_invalid_input_wait(self):
        for quality, elapsed in [(250, 249), (300, 250), (0, 250), (-1, 250), (200, -1),
                                 (250, 1001), (True, 250), ("250", 250), (250.0, 250),
                                 (250, True), (250, "250"), (250, None), (None, 250),
                                 (250, float("inf")), (float("inf"), 300), (250, float("nan"))]:
            with self.subTest(quality=quality, elapsed=elapsed):
                self.assertFalse(_timed_capture(self.timed(quality, elapsed)))

    def test_wait_changes_preserve_exact_and_recapture(self):
        for saved in (250, 200, 300):
            root = self.root / str(saved)
            with Catalog(root) as cat:
                original = cat.save(self.parts, Signature.make(self.parts), self.timed(saved, saved),
                                    slot=SLOTS[0], levels=self.levels)
            for current in (200, 250, 300):
                with self.subTest(saved=saved, current=current), patch("tools.select_collection.QUALITY_MS", current):
                    with Catalog(root) as cat:
                        self.assertEqual(cat.duplicate(Signature.make(self.parts)), original)
                        info = self.timed(current, current + .5)
                        self.assertEqual(self.check_duplicate(cat, info=info), original)

    def test_corrupt_input_wait_cannot_suppress_save(self):
        root = self.root / "timed"
        info = self.timed(250, 250)
        with Catalog(root) as cat:
            original = cat.save(self.parts, Signature.make(self.parts), info,
                                slot=SLOTS[0], levels=self.levels)
            path = original / "meta.json"
            meta = json.loads(path.read_text())
            meta["source"]["elapsed_ms"] = 249
            path.write_text(json.dumps(meta))
            self.assertIsNone(cat.duplicate(Signature.make(self.parts)))
            self.assertIsNone(self.check_duplicate(cat, info=info))
        with Catalog(root) as cat:
            self.assertTrue(cat.issues)
            self.assertEqual(cat.paths, [])

    def test_rebuild_and_distinct_logs(self):
        with Catalog(self.root, status=self.logs.append) as cat:
            self.assertEqual(self.check_duplicate(cat), self.original)
            self.assertEqual(cat.duplicate(Signature.make(self.parts)), self.original)
        self.assertTrue(any(line.startswith("[DUPLICATE RECAPTURE]") for line in self.logs))
        self.assertTrue(any(line.startswith("[DUPLICATE EXACT]") for line in self.logs))

    def test_no_match_without_complete_independent_evidence(self):
        with Catalog(self.root) as cat:
            for key, position in (("jacket", (193, 344)), ("difficulty", (10, 10)),
                                  ("title", (29, 52)), ("levels", (45, 30)),
                                  ("title_right", (29, 23)),
                                  ("title_right", (403, 23))):
                with self.subTest(key=key, position=position):
                    changed = {**self.second, key: self.second[key].copy()}
                    ImageDraw.Draw(changed[key]).rectangle(
                        (*position, position[0]+3, position[1]+8), fill="white")
                    self.assertIsNone(self.check_duplicate(cat, changed))
            self.assertIsNone(self.check_duplicate(cat, levels=(4, 10, 16, 19)))
            self.assertIsNone(self.check_duplicate(cat, info={**self.info, "method": "spout"}))
            self.assertIsNone(self.check_duplicate(cat, info={**self.info, "stable_frames": 2}))
            self.assertIsNone(self.check_duplicate(cat, info={**self.info,
                                                              "capture_region": (1, 0, *SIZE)}))

    def test_even_matching_partial_or_blank_text_does_not_count(self):
        for case in ("blank", "clipped"):
            with self.subTest(case=case), Catalog(self.root/case) as cat:
                first = scene()
                if case == "blank":
                    first["title_right"].paste((28, 28, 28), (0, 0, *first["title_right"].size))
                else:
                    ImageDraw.Draw(first["title_right"]).rectangle((397, 10, 407, 30), fill="white")
                cat.save(first, Signature.make(first), self.info, slot=SLOTS[0], levels=self.levels)
                second = {**first, "jacket": self.second["jacket"]}
                self.assertIsNone(self.check_duplicate(cat, second))

    def test_unverified_still_is_only_eligible_for_exact_match(self):
        with Catalog(self.root/"still") as cat:
            path = cat.save(self.parts, Signature.make(self.parts),
                            {"method": "image", "stable_frames": 1},
                            slot=SLOTS[0], levels=self.levels)
            self.assertIsNone(self.check_duplicate(cat))
            self.assertEqual(cat.duplicate(Signature.make(self.parts)), path)

    def test_legacy_unknown_region_is_exact_only(self):
        with Catalog(self.root/"legacy") as cat:
            legacy = {k: v for k, v in self.info.items() if k != "capture_region"}
            path = cat.save(self.parts, Signature.make(self.parts), legacy,
                            slot=SLOTS[0], levels=self.levels)
            self.assertIsNone(self.check_duplicate(cat))
            self.assertEqual(cat.duplicate(Signature.make(self.parts)), path)

    def test_selected_tab_must_independently_agree_with_metadata(self):
        # Same artwork/badge/text/level digits, but selected tab belongs to
        # another difficulty; even corroborated-looking metadata must not
        # index/certify a recapture from a different selected slot.
        other = {**self.second, "levels": levels_image(self.levels, SLOTS[1])}
        with Catalog(self.root) as cat:
            self.assertIsNone(self.check_duplicate(cat, other))
        other = {**self.parts, "levels": levels_image(self.levels, SLOTS[1])}
        with Catalog(self.root / "mismatched") as cat:
            cat.save(other, Signature.make(other), self.info,
                     slot=SLOTS[0], levels=self.levels)
            self.assertIsNone(self.check_duplicate(cat))

    def test_tampering_after_index_does_not_skip(self):
        with Catalog(self.root) as cat:
            path = self.original/"meta.json"
            meta = json.loads(path.read_text())
            meta["source"]["collection_slot"] = SLOTS[1]
            path.write_text(json.dumps(meta))
            self.assertIsNone(self.check_duplicate(cat))
            (self.original/"title.png").write_bytes(b"corrupt")
            self.assertIsNone(self.check_duplicate(cat))


if __name__ == "__main__":
    unittest.main()
