"""Single compatible chart: evidence must survive unrestricted slot ranking."""
import unittest

from tests.test_select_propose_match import master, propose, row
from tools.select_propose_match import strong_global


def single(a=9, b=13):
    m = master(f"{(1 << a)-1:016x}", f"{(1 << b)-1:016x}")
    m["titles"]["B"][3] = 4
    return m


class SingleCandidateTests(unittest.TestCase):
    def test_singleton_boundaries(self):
        for a, b, reason in ((9, 13, "passed"), (10, 14, "global_distance"),
                             (9, 12, "global_ambiguous"), (5, 9, "passed"),
                             (8, 6, "global_leader_mismatch"), (8, 8, "global_ambiguous")):
            with self.subTest(a=a, b=b):
                m = single(a, b)
                if a == b:
                    m["jacket"]["nov"]["B"] = "000000000000ff00"
                result = propose([row("x")], m)["x"]
                self.assertEqual(result["status"], "direct" if reason == "passed" else "review")
                self.assertIsNone(result["candidate_gap"])
                self.assertEqual(result["global_gap"], abs(b-a))
                self.assertEqual(result["single_candidate_check"], reason)

    def test_missing_runner_up_and_other_slot(self):
        m = single()
        del m["jacket"]["nov"]["B"]
        m["jacket"]["adv"]["B"] = "ffffffffffffffff"
        result = propose([row("x")], m)["x"]
        self.assertIsNone(result["global_gap"])
        self.assertIn("legacy_no_runner_up", result["reasons"])
        self.assertEqual(result["status"], "review")

    def test_shared_and_invalid_images(self):
        shared = propose([row("x")], single(8, 8))["x"]
        self.assertIn("shared_legacy_hash", shared["reasons"])
        for col, value in (("hash16", "0"*64), ("hash8", None), ("features", None)):
            with self.subTest(col=col):
                r = row("x")
                r[col] = value
                self.assertIsNone(propose([r], single())["x"]["proposal_key"])

    def test_direct_seed_chart_identity(self):
        out = propose([row("x"), row("y", "adv", new=1)], single())
        x, y = out["x"], out["y"]
        self.assertEqual((x["status"], y["status"]), ("direct", "inferred"))
        self.assertEqual(y["evidence"][0]["key"], x["proposal_key"])
        self.assertTrue(strong_global(x, "A", x["proposal_key"]))
        self.assertFalse(strong_global(x, "A", y["proposal_key"]))

    def test_two_compatible_keep_original_gap(self):
        m = master()
        m["titles"]["C"][3] = 4
        m["jacket"]["nov"]["C"] = "0000000000000001"
        result = propose([row("x")], m)["x"]
        self.assertEqual(result["status"], "direct")
        self.assertEqual((result["candidate_gap"], result["global_gap"]), (64, 1))
        self.assertIsNone(result["single_candidate_check"])
