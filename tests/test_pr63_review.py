"""Review tests for PR #63, 1d475a6. Run from repository root.

The six cases use temporary synthetic data, no captures and no real song master.
R6 uses the proposed policy of rejecting overlapping incompatible definitions.
R7 checks whether a change in the actual addon can be observed in diagnostics.
"""

import bz2
import contextlib
import io
import json
import os
import pickle
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from src.classes import difficulty
from src.funcs import calc_chart_id
from src.select_ahash16 import ALGORITHM, select_hash
from src.select_shadow import Shadow, load_shadow
from tools import select_register as reg


class ShadowReview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inputs = self.root / "captures"
        self.inputs.mkdir()
        self.work = self.root / "work"
        self.file = self.root / "input.json"
        self.titles = {n: [n, "", "", 2, 8, 14, 17] for n in "ABCD"}
        self.payload = bz2.compress(pickle.dumps({"titles": self.titles, "jacket": {}}))
        self.master = self.root / "master"
        self.master.write_bytes(self.payload)
        self.master_id = sha256(self.payload).hexdigest()
        self.enterContext(patch.object(reg, "MASTER", self.master))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(
            patch.dict(
                os.environ,
                SDVXH_SELECT_MODE="shadow",
                SDVXH_SELECT_CONDITION="jp_v1",
                SDVXH_SELECT_LOG="0",
                SDVXH_SELECT_ADDON=str(self.file),
            )
        )
        self.frame = Image.new("RGB", (1080, 1920))
        self.frame.paste("white", (137, 261, 277, 401))
        self.query = select_hash(self.frame)
        self.keys = [calc_chart_id(n, difficulty.exhaust) for n in "ABCD"]
        self.header = {
            "algorithm": ALGORITHM,
            "screen": "select",
            "version": "1",
            "master": self.master_id,
        }
        self.common = {
            "samples": [f"{self.query:064x}"],
            "condition": "all",
            "kind": "no_image",
            "songs": [],
            "incomplete": False,
        }
        self.local = dict(
            self.common, condition="jp_v1", kind="shared", songs=["A", "B"]
        )

    def put(self, groups, normal=None):
        data = dict(self.header, exceptions=groups, normal=normal or {})
        self.file.write_text(json.dumps(data), encoding="utf-8")

    def compare(self, index):
        index.compare(self.frame, difficulty.exhaust, 100, "A", [(0, "A")], 100)
        return {k: v for k, v in index.last.items() if not k.endswith("_ns")}

    def test_r6_register_rejects_overlap_and_keeps_prior_output(self):
        self.put({"global_rule": self.common})
        reg.run(self.inputs, self.work, [self.file])
        before = (self.work / "addon.json").read_bytes()
        self.put({"regional_rule": self.local})
        with self.assertRaisesRegex(ValueError, "global_rule / regional_rule.*kind"):
            reg.run(self.inputs, self.work, [self.file])
        self.assertEqual(before, (self.work / "addon.json").read_bytes())

    def test_r6_reader_rejects_conflicting_addon_on_reload(self):
        self.put({"global_rule": self.common})
        good = load_shadow(self.payload, self.titles, None)
        self.assertIsNotNone(good)
        original_id = sha256(self.file.read_bytes()).hexdigest()
        self.put({"global_rule": self.common, "regional_rule": self.local})
        self.assertIs(load_shadow(self.payload, self.titles, good), good)
        self.assertEqual(self.compare(good)["addon_sha256"], original_id)
        self.assertIsNone(load_shadow(self.payload, self.titles, None))

    def test_different_regions_can_be_independent(self):
        self.put(
            {"us_rule": dict(self.common, condition="us_v1"), "jp_rule": self.local}
        )
        index = Shadow(self.master_id, self.titles, self.file, "jp_v1")
        self.assertEqual(
            [x["kind"] for x in self.compare(index)["exceptions"]], ["shared"]
        )

    def test_equivalent_global_and_region_rules_are_compatible(self):
        self.put(
            {
                "global_rule": dict(self.local, condition="all", songs=["B", "A"]),
                "jp_rule": self.local,
            }
        )
        index = Shadow(self.master_id, self.titles, self.file, "jp_v1")
        self.assertEqual(
            {x["kind"] for x in self.compare(index)["exceptions"]}, {"shared"}
        )

        for change in ({"songs": ["A", "C"]}, {"incomplete": True}):
            with self.subTest(change=change):
                self.put(
                    {
                        "jp_rule": self.local,
                        "global_rule": self.local | {"condition": "all"} | change,
                    }
                )
                self.assertIsNone(load_shadow(self.payload, self.titles, None))

    def test_r7_different_addons_have_distinguishable_records(self):
        # Keep all existing fields, candidate count and first two distances identical.
        records = []
        for mask in (31, 63):
            values = {
                k: f"{self.query ^ m:064x}"
                for k, m in zip(self.keys[:3], [0, 1, mask], strict=True)
            }
            self.put({}, values)
            index = Shadow(self.master_id, self.titles, self.file, "jp_v1")
            records.append(self.compare(index))
            self.assertEqual(
                records[-1]["addon_sha256"], sha256(self.file.read_bytes()).hexdigest()
            )
        self.assertEqual(records[0]["shadow"], records[1]["shadow"])
        self.assertNotEqual(
            records[0],
            records[1],
            "different reference sets are indistinguishable in the log",
        )

    def test_repeated_frame_still_logs_once(self):
        self.put({}, {self.keys[0]: f"{self.query:064x}"})
        index = Shadow(self.master_id, self.titles, self.file, "jp_v1")
        index.log = self.root / "local.jsonl"
        for _ in range(3):
            self.compare(index)
        lines = index.log.read_text(encoding="utf8").splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(
            record["addon_sha256"], sha256(self.file.read_bytes()).hexdigest()
        )
        self.assertTrue(record["legacy"]["candidate_registered"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
