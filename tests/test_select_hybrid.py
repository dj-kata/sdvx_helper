"""Synthetic select decisions. The numeric limits are test fixtures only."""

import json
import os
import unittest
from hashlib import sha256
from unittest.mock import patch

import imagehash

from src.classes import difficulty
from src.define import RECT_SELECT_APPEND, RECT_SELECT_NOV
from src.funcs import calc_chart_id
from tests import test_select_shadow as fixture


class HybridTests(unittest.TestCase):
    def setUp(self):
        c = fixture.SelectComparison()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.c = c
        self.a, self.b, self.other = c.keys
        self.policy = c.addon.with_name("approval.json")
        os.environ.update(
            SDVXH_SELECT_MODE="hybrid", SDVXH_SELECT_APPROVAL=str(self.policy)
        )
        self.rule = {
            "enabled": True,
            "limits": {"max_distance": 6, "min_gap": 8, "min_tab_margin": 100},
            "evaluation": {"independent": True, "tested": 10, "wrong": 0, "held": 1},
            "verified_exceptions": {},
        }
        self.set_refs({self.a: 0, self.b: 32, self.other: 82})

    def sample(self, distance):
        return f"{self.c.value ^ ((1 << distance) - 1):064x}"

    def set_refs(self, refs):
        self.c.data["normal"] = {k: self.sample(d) for k, d in refs.items()}

    def reload(self, slot="nov"):
        c = self.c
        c.write_master()
        c.data["master"] = sha256(c.master.read_bytes()).hexdigest()
        c.addon.write_text(json.dumps(c.data))
        header = {k: c.data[k] for k in ("master", "algorithm", "version", "screen")}
        approval = {
            **header,
            "addon_sha256": sha256(c.addon.read_bytes()).hexdigest(),
            "condition": "jp",
            "slots": {slot: self.rule},
        }
        self.policy.write_text(json.dumps(approval))
        c.songs.load()
        self.index = c.songs._snapshot.shadow
        self.assertIsNotNone(self.index)

    def check(self, title, reason, held=False):
        result = self.c.reader.read_from_select()
        self.assertIsNotNone(result)
        self.assertEqual(result["title"], title)
        self.assertEqual(self.c.reader.select_held, held)
        self.assertEqual(self.c.songs._snapshot.shadow.last["decision"], reason)
        return result

    def group(
        self, kind="shared", songs=None, condition="all", incomplete=False, distance=0
    ):
        self.c.data["exceptions"] = {
            "alias": {
                "kind": kind,
                "condition": condition,
                "incomplete": incomplete,
                "songs": ["A", "B"] if songs is None else songs,
                "samples": [self.sample(distance)],
            }
        }

    def test_partial_agreement_on_wrong_song(self):
        # A is absent. The legacy hash incorrectly points at B as well.
        self.c.db["jacket"]["nov"] = {"B": str(imagehash.average_hash(self.c.jacket))}
        self.set_refs({self.b: 5, self.other: 82})
        self.reload()
        self.check("B", "legacy_unswitched")
        self.assertEqual(self.index.last["shadow"]["gap"], 77)
        self.assertEqual(
            self.index.last["shadow"]["key"], self.index.last["legacy"]["accepted_key"]
        )
        self.assertEqual(self.index.last["coverage"]["missing"], 1)
        self.group()
        self.reload()
        self.check(None, "title_required", True)
        self.check(None, "title_required", True)
        self.assertEqual(self.index.last["exceptions"][0]["songs"], ["A", "B"])

    def test_zero_partial_full_and_legacy_miss(self):
        self.c.db["jacket"]["nov"] = {}
        for refs in ({}, {self.b: 5, self.other: 82}):
            self.set_refs(refs)
            self.reload()
            self.check(None, "legacy_unswitched")
        self.set_refs({self.a: 0, self.b: 32, self.other: 82})
        self.reload()
        self.check("A", "new_only")

    def test_approval_and_rollback(self):
        self.reload()
        self.check("A", "agreement")
        self.c.db["jacket"]["nov"] = {}
        self.reload()
        self.check("A", "new_only")
        for value in ("{}", "{"):
            self.policy.write_text(value)
            self.c.songs.load()
            self.check(None, "legacy_unswitched")
        self.reload()
        self.policy.unlink()
        self.c.songs.load()
        self.check(None, "legacy_unswitched")
        self.reload()
        self.c.addon.unlink()
        self.c.songs.load()
        self.check("A", "new_only")  # compatible validated index
        self.c.db["titles"]["D"] = ["D", "", "", 2, 6, 11, None]
        self.c.write_master()
        self.c.songs.load()
        self.assertIsNone(self.c.songs._snapshot.shadow)
        self.assertIsNone(self.c.reader.read_from_select()["title"])
        os.environ["SDVXH_SELECT_MODE"] = "legacy"
        self.c.songs.load()
        self.assertIsNone(self.c.songs._snapshot.shadow)

    def test_no_implicit_approval(self):
        self.c.db["jacket"]["nov"] = {}
        self.rule["enabled"] = False
        self.reload()
        self.check(None, "legacy_unswitched")
        self.rule["enabled"] = True
        self.rule["evaluation"]["independent"] = False
        self.reload()
        self.check(None, "legacy_unswitched")
        self.rule["evaluation"]["independent"] = True
        self.reload()
        self.c.data["normal"][self.other] = self.sample(83)
        self.c.addon.write_text(json.dumps(self.c.data))
        self.c.songs.load()
        self.check(None, "legacy_unswitched")
        self.reload()
        os.environ["SDVXH_SELECT_CONDITION"] = "us"
        self.c.songs.load()
        self.check(None, "legacy_unswitched")

    def test_uncertain_rank_never_uses_legacy(self):
        for refs, reason in [
            ({self.a: 7, self.b: 32, self.other: 82}, "no_close_match"),
            ({self.a: 1, self.b: 2, self.other: 82}, "ambiguous"),
            ({self.a: 32, self.b: 0, self.other: 82}, "disagreement"),
        ]:
            self.set_refs(refs)
            self.reload()
            self.check(None, reason, True)
        self.c.data["normal"][self.a] = f"{self.c.value ^ 1:064x}"
        self.c.data["normal"][self.b] = f"{self.c.value ^ 2:064x}"
        self.reload()
        self.check(None, "ambiguous", True)
        self.assertTrue(self.index.last["shadow"]["tie"])
        self.c.frame.paste("black", RECT_SELECT_NOV)
        self.check(None, "uncertain_slot", True)
        self.c.frame.paste("white", RECT_SELECT_NOV)
        self.c.frame.paste("black", (137, 261, 417, 541))
        self.check(None, "no_close_match", True)

    def test_no_image_one_song_and_region(self):
        self.set_refs({self.b: 32, self.other: 82})
        self.group("no_image", ["A"], condition="jp")
        self.reload()
        self.check(None, "title_required", True)
        self.assertEqual(self.index.last["coverage"]["missing"], 1)
        self.rule["verified_exceptions"] = {self.a: "alias"}
        self.reload()
        self.check(None, "title_required", True)
        self.assertEqual(
            self.index.last["coverage"],
            {"normal": 2, "verified_exception": 1, "missing": 0},
        )
        self.group("no_image", ["A"], incomplete=True)
        self.reload()
        self.check(None, "title_required", True)
        self.assertNotIn("nov", self.index.hybrid.limits)
        self.group("no_image", ["A"], condition="us")
        self.reload()
        self.check("A", "legacy_unswitched")

    def test_phantom_append_hash_does_not_register_exh(self):
        c = self.c
        c.frame.paste("black", RECT_SELECT_NOV)
        c.frame.paste("white", RECT_SELECT_APPEND)
        for t in "BC":
            c.db["titles"][t][6] = 17
        c.db["jacket"]["APPEND"] = {
            "A": str(imagehash.average_hash(c.frame.crop(fixture.RECT_SELECT_JACKET)))
        }
        self.set_refs(
            {calc_chart_id(t, difficulty.maximum): d for t, d in [("B", 0), ("C", 82)]}
        )
        self.reload("APPEND")
        self.check(None, "invalid_legacy_chart", True)
        self.assertEqual(self.index.last["total"], 2)
        for mode in ("legacy", "shadow"):
            os.environ["SDVXH_SELECT_MODE"] = mode
            c.songs.load()
            result = c.reader.read_from_select()
            self.assertEqual(
                (result["title"], result["difficulty"]), ("A", difficulty.exhaust)
            )
            self.assertFalse(c.reader.select_held)

    def test_exception_priority_and_log_failure(self):
        self.set_refs({self.a: 1, self.b: 32, self.other: 82})
        self.group()
        self.reload()
        self.index.log = self.policy.parent
        self.check(None, "title_required", True)
        with patch("src.select_shadow.select_hash", side_effect=ValueError):
            self.assertEqual(self.c.reader.read_from_select()["title"], "A")
            self.assertFalse(self.c.reader.select_held)

    def test_same_song_other_slot(self):
        self.c.data["normal"][calc_chart_id("A", difficulty.advanced)] = self.sample(0)
        self.reload()
        self.check("A", "agreement")

    def test_approved_frame_does_not_read_files(self):
        self.reload()
        with patch("pathlib.Path.read_bytes", side_effect=AssertionError):
            self.check("A", "agreement")

    def test_bad_report_and_no_runner_up(self):
        for field, value in (
            ("max_distance", True),
            ("min_gap", 0),
            ("min_tab_margin", -1),
        ):
            with patch.dict(self.rule["limits"], {field: value}):
                self.reload()
                self.check("A", "legacy_unswitched")
        self.rule["evaluation"]["wrong"] = 1
        self.reload()
        self.check("A", "legacy_unswitched")
        self.rule["evaluation"]["wrong"] = 0
        self.set_refs({self.a: 0})
        self.group(songs=["B", "C"], distance=80)
        self.rule["verified_exceptions"] = {self.b: "alias", self.other: "alias"}
        self.reload()
        self.check(None, "ambiguous", True)

    def test_three_mode_outcomes(self):
        """Truth A, except the unknown input. Never supply a level to the reader."""
        c = self.c
        reference = str(imagehash.average_hash(c.jacket))
        full = {self.a: 0, self.b: 32, self.other: 82}
        partial = {self.b: 5, self.other: 82}
        # (input, old nearest, new distances, known exception, legacy outcome, hybrid outcome)
        cases = [
            ("agreement", "A", full, False, "correct", "correct"),
            ("old miss", None, full, False, "miss", "correct"),
            ("partial", "B", partial, False, "wrong", "wrong"),
            ("shared", "B", partial, True, "wrong", "held"),
            ("disagreement", "B", full, False, "wrong", "held"),
            (
                "unknown",
                "A",
                {self.a: 50, self.b: 82, self.other: 99},
                False,
                "wrong",
                "held",
            ),
            (
                "close",
                "A",
                {self.a: 1, self.b: 2, self.other: 82},
                False,
                "correct",
                "held",
            ),
            ("empty", None, {}, False, "miss", "miss"),
        ]
        for label, old, refs, exception, baseline, hybrid in cases:
            c.db["jacket"]["nov"] = {old: reference} if old else {}
            self.set_refs(refs)
            c.data["exceptions"] = {}
            if exception:
                self.group()
            for mode in ("legacy", "shadow", "hybrid"):
                with self.subTest(case=label, mode=mode):
                    os.environ["SDVXH_SELECT_MODE"] = "hybrid"
                    self.reload()
                    os.environ["SDVXH_SELECT_MODE"] = mode
                    c.songs.load()
                    data = c.reader.read_from_select()
                    self.assertEqual(data["jacket_img"], c.jacket)
                    key = calc_chart_id(data["title"], data["difficulty"])
                    if c.reader.select_held:
                        self.assertIsNone(key)
                        outcome = "held"
                    elif key is None:
                        outcome = "miss"
                    else:
                        outcome = (
                            "correct"
                            if label != "unknown" and key == self.a
                            else "wrong"
                        )
                    self.assertEqual(outcome, hybrid if mode == "hybrid" else baseline)
