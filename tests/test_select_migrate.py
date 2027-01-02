"""Legacy review transfer: decisions are not recognition predictions."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import select_migrate as mig
from tools import select_independent as ev, select_truth as labels


class Migration(unittest.TestCase):
    def setUp(self):
        self.master = {"titles": {"owner": ["", "", "", 5, 12, 15, 17],
                                  "alias": ["", "", "", 4, 9, 13, 16]}}
        self.charts = {
            "owner": dict(song="owner", slot="APPEND", level=17, registered=False, test="T3"),
            "alias": dict(song="alias", slot="APPEND", level=16, registered=True, test="T2"),
            "ordinary": dict(song="owner", slot="nov", level=5, registered=True, test=""),
        }
        self.prior = deepcopy(self.charts)
        self.index = SimpleNamespace(header={"addon_sha256": "prior"})
        e = dict(exact=False, levels=[5, 12, 15, 17], right_slot="APPEND", right_level=17,
                 candidate="alias", reasons=["level_conflict"])
        self.old = dict(practice=False, basis="frozen", header=self.index.header,
                        code=mig.LEGACY[0], conditions=ev.CONDITIONS, references={},
                        rows={"T3/chart_1":dict(auto=None, stamp="1", seal="seal1", test="T3", evidence=e),
                              "T1/chart_2":dict(auto="ordinary", stamp="2", seal="seal2", test="T1",
                                                evidence=dict(e, right_slot="nov", right_level=5))})
        self.truth = labels.initial(self.old, mig.identity(self.old))
        self.truth["rows"]["T3/chart_1"].update(key="owner", method="manual", reason="visual")
        self.truth["scope"] = {"owner":"exception"}
        self.new = dict(deepcopy(self.old), legacy_basis="frozen", basis="rebuilt")

    def transfer(self):
        return mig.transfer(self.old, self.truth, self.new, self.prior, self.charts, self.master)

    def test_manual_survives_conflicting_text_and_auto_is_recomputed(self):
        before = deepcopy(self.truth)
        migrated, report = self.transfer()
        self.assertEqual(before, self.truth)
        self.assertNotEqual(migrated["plan"], before["plan"])
        self.assertEqual(migrated["scope"], before["scope"])
        self.assertEqual(migrated["rows"], before["rows"])
        self.assertEqual(report["totals"]["reused"], 1)
        self.assertEqual(report["totals"]["recalculated"], 1)

    def test_changed_auto_is_held_and_hold_never_upgraded(self):
        row = self.new["rows"]["T1/chart_2"]
        for replacement in (None, "alias"):
            row["auto"] = replacement
            answer, report = self.transfer()
            self.assertEqual(answer["rows"]["T1/chart_2"]["method"], "hold")
            self.assertEqual(report["totals"]["recalculated_conflict"], 1)
        row["auto"] = "ordinary"
        self.truth["rows"]["T1/chart_2"].update(key=None, method="hold")
        self.assertIsNone(self.transfer()[0]["rows"]["T1/chart_2"]["key"])

    def test_wrong_badge_key_levels_or_scope_requires_review(self):
        for change in ("key", "badge", "levels", "scope", "chart"):
            with self.subTest(change):
                self.setUp()
                e = self.new["rows"]["T3/chart_1"]["evidence"]
                if change == "key":
                    self.truth["rows"]["T3/chart_1"]["key"] = "alias"
                elif change == "badge":
                    e["right_slot"] = "nov"
                elif change == "levels":
                    e["levels"][2] = 14
                elif change == "scope":
                    self.truth["scope"]["owner"] = "not_physical"
                else:
                    self.charts["owner"]["level"] = 16
                answer, _ = self.transfer()
                self.assertFalse(answer["scope"])
                self.assertIsNone(answer["rows"]["T3/chart_1"]["key"])

    def test_drift_or_missing_capture_stops(self):
        for field in ("seal", "stamp", "test"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.setUp()
                self.new["rows"]["T3/chart_1"][field] = "different"
                self.transfer()
        self.setUp()
        del self.new["rows"]["T3/chart_1"]
        with self.assertRaises(ValueError):
            self.transfer()
        self.setUp()
        self.new["legacy_basis"] = "changed"
        with self.assertRaises(ValueError):
            self.transfer()

    def test_old_truth_must_be_bound(self):
        with patch.object(ev, "targets", return_value=self.charts):
            sha = mig.identity(self.old)
            mig.old_pair(self.old, self.truth, self.index, False, sha)
            for name in ("plan", "seal", "key"):
                changed = deepcopy(self.truth)
                if name == "plan":
                    changed[name] = "other"
                else:
                    changed["rows"]["T3/chart_1"][name] = "other"
                with self.assertRaises(ValueError):
                    mig.old_pair(self.old, changed, self.index, False, sha)
            with self.assertRaises(ValueError):
                mig.old_pair(self.old, self.truth, self.index, False, "wrong")

    def test_rules_and_provenance_must_be_separate(self):
        a = dict(basis="old", references={}, code="prior",
                 rows={"T1/chart_A":dict(stamp="a", seal="a")})
        visual = dict(rows={"T1/chart_A":dict(key="chosen")})
        rules = dict(basis="old", rows=a["rows"], answers=visual["rows"], limits=[0.999, 0.01])
        final = dict(a, limits=rules["limits"], rows={"T1/chart_B":dict(stamp="b", seal="b")})
        with patch.object(labels, "calibrate", return_value=(0.999, 0.01)):
            mig.check_fit(a, visual, rules, final, self.charts)
            with self.assertRaises(ValueError):
                mig.check_fit(a, visual, dict(rules, answers={}), final, self.charts)
            for rows in ({"T1/chart_A":dict(stamp="b", seal="b")},
                         {"T1/chart_B":dict(stamp="a", seal="b")},
                         {"T1/chart_B":dict(stamp="b", seal="a")}):
                with self.assertRaises(ValueError):
                    mig.check_fit(a, visual, rules, dict(final, rows=rows), self.charts)

    def test_existing_t3_survives_new_policy_but_not_reclassification(self):
        self.charts["owner"].update(fixed_t3=True, can_defer=False)
        self.prior["owner"].update(fixed_t3=False, can_defer=False)
        self.assertEqual(self.transfer()[0]["scope"], {"owner": "exception"})
        self.charts["owner"]["can_defer"] = True
        self.assertEqual(self.transfer()[0]["scope"], {})
