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
        self.c.songs.set_select_source(spout=True, japanese=True)
        self.set_refs({self.a: 0, self.b: 32, self.other: 82})

    def sample(self, distance):
        return f"{self.c.value ^ ((1 << distance) - 1):064x}"

    def set_refs(self, refs):
        self.c.data["normal"] = {k: self.sample(d) for k, d in refs.items()}

    def reload(self, slot="nov"):
        c = self.c
        # Enough real synthetic distinct charts to support the schema checks.
        for n in range(50):
            name = f"filler{n}"
            c.db["titles"][name] = [name, "", "", 2, 6, 11, 17]
            for d in (difficulty.novice, difficulty.advanced, difficulty.exhaust, difficulty.maximum):
                c.data["normal"][calc_chart_id(name, d)] = sha256(name.encode()).hexdigest()
        c.write_master()
        c.data["master"] = sha256(c.master.read_bytes()).hexdigest()
        c.addon.write_text(json.dumps(c.data))
        c.songs.load()
        from src.select_hybrid import candidate
        counts = dict(tested=50, distinct=50, correct=50, wrong=0, held=0,
                      unknown_wrong=0, exception_wrong=0)
        self.approval = candidate(c.songs._snapshot.shadow, "1"*64, {
            k: counts.copy() for k in ("nov", "adv", "exh", "APPEND")})
        self.approval["state"] = "approved"
        for k, rule in self.approval["slots"].items():
            rule["enabled"] = k == slot
        self.write_policy()

    def write_policy(self):
        self.policy.write_text(json.dumps(self.approval))
        self.c.songs.load()
        self.index = self.c.songs._snapshot.shadow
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

    def test_partial_coverage_wrong_legacy(self):
        self.c.db["jacket"]["nov"] = {"B": str(imagehash.average_hash(self.c.jacket))}
        self.set_refs({self.a: 0, self.other: 82})
        self.reload()
        self.check("A", "adopt")
        self.assertEqual(self.index.last["coverage"]["missing"], 1)
        self.assertIsNone(self.index.last["legacy"])
        self.group(distance=1)
        self.reload()
        self.check(None, "title_required", True)
        self.assertEqual(self.index.last["exceptions"][0]["songs"], ["A", "B"])

    def test_zero_partial_full_and_legacy_miss(self):
        self.c.db["jacket"]["nov"] = {}
        for refs in ({}, {self.b: 5, self.other: 82}, {self.a: 0, self.b: 32, self.other: 82}):
            self.set_refs(refs)
            self.reload()
            if not refs:
                self.check(None, "no_close_match", True)
            else:
                self.check("A" if self.a in refs else "B", "adopt")

    def test_approval_and_rollback(self):
        self.reload()
        self.check("A", "adopt")
        self.c.db["jacket"]["nov"] = {}
        self.reload()
        self.check("A", "adopt")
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
        self.check("A", "adopt")  # compatible validated index
        self.c.db["titles"]["D"] = ["D", "", "", 2, 6, 11, None]
        self.c.write_master()
        self.c.songs.load()
        self.assertIsNone(self.c.songs._snapshot.shadow)
        self.assertIsNone(self.c.reader.read_from_select()["title"])
        os.environ["SDVXH_SELECT_MODE"] = "legacy"
        self.c.songs.load()
        self.assertIsNone(self.c.songs._snapshot.shadow)

    def test_failed_tab_calculation_holds_then_recovers(self):
        self.reload()
        with patch.object(self.c.reader, "_read_difficulty_from_select", side_effect=ValueError):
            self.assertIsNone(self.c.reader.read_from_select())
            self.assertTrue(self.c.reader.select_held)
            self.assertIsNone(self.c.reader.select_edit_token)
        self.check("A", "adopt")

    def test_legacy_policy_and_candidate_do_not_switch(self):
        self.reload()
        original = self.approval
        self.approval = {**self.index.header, "condition": "jp",
                         "slots": {"nov": {"enabled": True, "verified_exceptions": {},
                                           "limits": original["slots"]["nov"]["limits"],
                                           "evaluation": {"independent": True, "tested": 50,
                                                          "held": 0, "wrong": 0}}}}
        self.write_policy()
        self.check("A", "legacy_unswitched")
        self.approval = {**original, "state": "candidate"}
        self.write_policy()
        self.check("A", "legacy_unswitched")

    def test_stale(self):
        self.reload()
        self.c.data["normal"][self.other] = self.sample(83)
        self.c.addon.write_text(json.dumps(self.c.data))
        self.c.songs.load()
        self.check("A", "legacy_unswitched")
        self.reload()
        os.environ["SDVXH_SELECT_CONDITION"] = "us"
        self.c.songs.load()
        self.check("A", "legacy_unswitched")

    def test_uncertain_rank_never_uses_legacy(self):
        for refs, reason in [
            ({self.a: 9, self.b: 32}, "no_close_match"),
            ({self.a: 1, self.b: 2}, "ambiguous"),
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
        self.check(None, "no_candidate", True)

    def test_no_image_one_song_and_region(self):
        self.set_refs({self.b: 32, self.other: 82})
        self.group("no_image", ["A"], condition="jp")
        self.reload()
        self.check(None, "title_required", True)
        self.assertEqual(self.index.last["coverage"]["missing"], 1)
        self.assertEqual(self.index.last["coverage"]["verified_exception"], 0)
        self.group("no_image", ["A"], incomplete=True)
        self.reload()
        self.check(None, "title_required", True)
        self.group("no_image", ["A"], condition="us")
        self.reload()
        self.check(None, "no_close_match", True)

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
        self.assertEqual(self.check("B", "adopt")["difficulty"], difficulty.maximum)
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
            self.check(None, "frame_error", True)

    def test_same_song_other_slot(self):
        self.c.data["normal"][calc_chart_id("A", difficulty.advanced)] = self.sample(0)
        self.reload()
        self.check("A", "adopt")

    def test_approved_frame_does_not_read_files_or_search_legacy(self):
        self.reload()
        with patch("pathlib.Path.read_bytes", side_effect=AssertionError), patch.object(
                self.c.songs, "_match", side_effect=AssertionError):
            self.check("A", "adopt")
            with patch("src.select_shadow.select_hash", side_effect=RuntimeError):
                self.check(None, "frame_error", True)

    def test_bad_report(self):
        self.reload()
        rule = self.approval["slots"]["nov"]
        for section, field, value in [
            ("limits", "max_distance", True),
            ("limits", "min_gap", 0),
            ("limits", "min_tab_margin", -1),
            ("evaluation", "wrong", 1),
            ("evaluation", "tested", 50.0),
            ("evaluation", "distinct", 49),
            ("evaluation", "held", 1),
            ("evaluation", "exception_wrong", 1),
            ("evaluation", "unknown_wrong", -1),
        ]:
            with patch.dict(rule[section], {field: value}):
                self.write_policy()
                self.check("A", "legacy_unswitched")
        for field, value in (("state", "candidate"), ("logic", "old"), ("report_sha256", None),
                             ("source", "obs"), ("exception_radius", 16.0)):
            with patch.dict(self.approval, {field: value}):
                self.write_policy()
                self.check("A", "legacy_unswitched")

    def test_source_changes_and_unswitched_margin(self):
        self.reload()
        for spout, jp in [(True,False), (False,True), (False,False)]:
            self.c.songs.set_select_source(spout=spout, japanese=jp)
            self.check("A", "legacy_unswitched")
        self.c.songs.set_select_source(spout=True, japanese=True)
        self.reload("adv")
        self.check("A", "legacy_unswitched")
        self.c.frame.paste("black", RECT_SELECT_NOV)
        self.check(None, "uncertain_slot", True)

    def test_boundaries_and_no_runner(self):
        from src.select_hybrid import evaluate
        self.reload()
        def probe(d, gap, margin=10000):
            self.index.slots["nov"] = {self.a:int(self.sample(d),16),
                                       self.b:int(self.sample(d+gap),16)}
            return evaluate(self.index,self.c.value,"nov",margin)["reason"]
        self.assertEqual([probe(n,8) for n in (7,8,9)], ["adopt","adopt","no_close_match"])
        self.assertEqual([probe(7,n) for n in (7,8,9)], ["ambiguous","adopt","adopt"])
        self.assertEqual([probe(8,8,n) for n in (9999,10000,10001)], ["uncertain_slot","adopt","adopt"])
        self.index.slots["nov"].pop(self.b)
        self.assertEqual(evaluate(self.index,self.c.value,"nov",10000)["reason"], "ambiguous")
        self.assertIsNone(evaluate(self.index,self.c.value,"nov",10000,exclude_song="A")["selected_key"])
        for n in (15,16,17):
            self.group(songs=["B","C"],distance=n)
            self.reload()
            self.check(None if n<=16 else "A", "title_required" if n<=16 else "adopt", n<=16)
        self.group(songs=["A","B"],distance=17)
        self.reload()
        self.check(None,"title_required",True)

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
            ("disagreement", "B", full, False, "wrong", "correct"),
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
            ("empty", None, {}, False, "miss", "held"),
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
