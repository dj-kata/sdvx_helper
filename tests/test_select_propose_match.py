"""Pure counterexamples: independent labels, no application/registration IO."""
import copy
from hashlib import sha256
import math
import random
import unittest

import numpy as np

from src.select_addon import catalog
from tools import select_propose_match as match


LEVELS = [3, 8, 14, 17]
rng = random.Random(472)
HASHES = [rng.getrandbits(256) for _ in range(20)]
FAR = "ffffffffffffffff"


def master(a="0000000000000000", b=FAR):
    return {"titles": {song: [song, "artist", "", *LEVELS] for song in ("A", "B", "C")},
            "jacket": {"nov": {"A": a, "B": b}, "adv": {}, "exh": {}, "APPEND": {}}}


def row(source, slot="nov", old=0, new=0, feature=(25, 0), levels=None, **kwargs):
    return dict(source=source, digest=sha256(source.encode()).hexdigest(), slot=slot,
                levels=list(LEVELS if levels is None else levels), hash8=f"{old:016x}",
                hash16=f"{HASHES[new]:064x}", features=tuple(
                    np.array(feature, dtype=np.uint8) for _ in range(3)), reasons=[], **kwargs)


def propose(rows, m, **kwargs):
    return {r["source"]: r for r in match.propose(rows, m, catalog(m["titles"]), **kwargs)}


class ProposalMatchingTests(unittest.TestCase):
    def test_stage_evaluation_requires_matching_capture_digest(self):
        from tools.benchmark_select_propose import stage_counts
        m = master()
        rows = list(propose([row("A"), row("B", "adv", 0, 1)], m).values())
        labels = {r["source"]: {"song": "A", "digest": r["digest"]} for r in rows}
        counts = stage_counts(rows, m, labels)
        self.assertEqual(counts["distance_only"], {"correct": 1, "wrong": 0, "held": 1})
        self.assertEqual(counts["full_proposal"], {"correct": 2, "wrong": 0, "held": 0})
        labels["A"]["digest"] = "stale"
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            stage_counts(rows, m, labels)

    def test_chart_stage_counts_correct_wrong_and_held(self):
        from tools.benchmark_select_propose import stage_counts
        m = master()
        rows = list(propose([row("anchor"), row("inferred", "adv", 0, 1),
                             row("held", "exh", 0, 2, (0, 25))], m).values())
        # Independent expected slots, not copied from proposed keys.
        expected = {"anchor": "novice", "inferred": "advanced", "held": "exhaust"}
        labels = {r["source"]: {"song": "A", "digest": r["digest"],
                                "key": sha256(("A" + expected[r["source"]]).encode()).hexdigest()}
                  for r in rows}
        counts = stage_counts(rows, m, labels)
        for stage in ("distance_only", "with_gap", "with_levels"):
            self.assertEqual(counts[stage], {"correct": 1, "wrong": 0, "held": 2})
        self.assertEqual(counts["full_proposal"], {"correct": 2, "wrong": 0, "held": 1})
        # Both direct and inferred proposals get marked wrong if their slot
        # differs from the externally-labelled chart, even for the same song.
        labels["anchor"]["key"] = sha256(b"Aexhaust").hexdigest()
        labels["inferred"]["key"] = sha256(b"Amaximum").hexdigest()
        counts = stage_counts(rows, m, labels)
        for stage in ("distance_only", "with_gap", "with_levels"):
            self.assertEqual(counts[stage], {"correct": 0, "wrong": 1, "held": 2})
        self.assertEqual(counts["full_proposal"], {"correct": 0, "wrong": 2, "held": 1})
        # Legacy mode intentionally preserves the song-only answer.
        for label in labels.values():
            del label["key"]
        self.assertEqual(stage_counts(rows, m, labels)["full_proposal"],
                         {"correct": 2, "wrong": 0, "held": 1})

    def test_chart_stage_counts_reject_inconsistent_labels(self):
        from tools.benchmark_select_propose import stage_counts
        m = master()
        rows = list(propose([row("anchor"), row("inferred", "adv", 0, 1)], m).values())
        labels = {r["source"]: {"song": "A", "digest": r["digest"],
                                "key": sha256(("A" + slot).encode()).hexdigest()}
                  for r, slot in zip(rows, ("novice", "advanced"), strict=True)}
        for changes, error in (({"key": None}, "key not in master"),
                               ({"key": "a" * 64}, "key not in master"),
                               ({"song": "B"}, "key/song mismatch"),
                               ({"digest": "b" * 64}, "digest mismatch")):
            with self.subTest(changes=changes):
                broken = copy.deepcopy(labels)
                broken["anchor"].update(changes)
                with self.assertRaisesRegex(ValueError, error):
                    stage_counts(rows, m, broken)
        broken = copy.deepcopy(labels)
        del broken["anchor"]["key"]
        with self.assertRaisesRegex(ValueError, "mixed chart-level"):
            stage_counts(rows, m, broken)
        missing_chart_master = copy.deepcopy(m)
        missing_chart_master["titles"]["A"][3] = 0
        with self.assertRaisesRegex(ValueError, "key not in master"):
            stage_counts(rows, missing_chart_master, labels)

    def test_chart_stage_counts_reject_inconsistent_proposals(self):
        from tools.benchmark_select_propose import stage_counts
        m = master()
        rows = list(propose([row("anchor")], m).values())
        labels = {"anchor": {"song": "A", "digest": rows[0]["digest"],
                             "key": sha256(b"Anovice").hexdigest()}}
        for field in ("proposal", "candidate"):
            for key, error in ((None, "key not in master"),
                               (sha256(b"Bnovice").hexdigest(), "key/song mismatch")):
                with self.subTest(field=field, key=key):
                    broken = copy.deepcopy(rows)
                    if field == "proposal":
                        broken[0]["proposal_key"] = key
                    else:
                        broken[0]["candidates"][0]["key"] = key
                    with self.assertRaisesRegex(ValueError, error):
                        stage_counts(broken, m, labels)

    def test_distance_gap_and_tie_edges(self):
        for d1, d2, expected in ((9, 13, "direct"), (10, 14, "review"),
                                 (9, 12, "review"), (9, 9, "review")):
            with self.subTest(d1=d1, d2=d2):
                m = master(f"{(1 << d1)-1:016x}", f"{(1 << d2)-1:016x}")
                out = propose([row("sample")], m)["sample"]
                self.assertEqual(out["status"], expected)
                self.assertEqual(out["candidate_gap"], d2-d1)
                self.assertEqual(out["candidate_tie"], d1 == d2)
        m = master()
        del m["jacket"]["nov"]["B"]
        out = propose([row("sample")], m)["sample"]
        self.assertEqual(out["status"], "review")
        self.assertIsNone(out["candidate_gap"])

    def test_global_rank_and_filtered_rank_and_phantom_append(self):
        m = master("0000000000000000", "000000000000000f")
        m["titles"]["A"][3] = 4
        out = propose([row("sample")], m)["sample"]
        self.assertEqual(out["global_candidates"][0]["song"], "A")
        self.assertEqual(out["candidates"][0]["song"], "B")
        self.assertIn("legacy_level_mismatch", out["reasons"])
        self.assertIsNone(out["proposal_key"])
        m["titles"]["A"][6] = 0
        m["jacket"]["APPEND"] = {"A": "0000000000000000", "B": FAR}
        out = propose([row("sample", "APPEND")], m)["sample"]
        self.assertEqual([c["song"] for c in out["candidates"]], ["B"])

    def test_three_slots_require_explicit_blank_and_real_selected_slot(self):
        m = master()
        r = row("x", levels=[3, 8, 14, None])
        for status, expected in (("blank", "direct"), ("partial", "review"), ("uncertain", "review")):
            copy_row = dict(r, level_details=[{}, {}, {}, {"status": status}], reasons=[])
            self.assertEqual(propose([copy_row], m)["x"]["status"], expected)
        m["titles"]["A"][-1] = None
        self.assertIsNone(propose([row("x")], m)["x"]["proposal_key"])

    def test_filtered_winner_beyond_top_three_and_shared_hash(self):
        m = master("000000000000001f")
        for j in range(3):
            name = str(j)
            m["titles"][name] = [name, "", "", 1, 8, 14, 17]
            m["jacket"]["nov"][name] = "000000000000000f"
        out = propose([row("x")], m)["x"]
        self.assertEqual(out["proposal_song"], "A")
        self.assertNotIn("A", [c["song"] for c in out["global_candidates"]])
        m["jacket"]["nov"]["A"] = "000000000000000f"
        self.assertIsNone(propose([row("x")], m)["x"]["proposal_key"])

    def test_scroll_requires_both_titles_near_jacket_and_unambiguous_name(self):
        for changed, expected in ((1, "inferred"), (0, "review"), (2, "review")):
            a, b = row("A"), row("B", "adv")
            b["features"][changed][:] = (0, 25)
            out = propose([a, b], master())["B"]
            self.assertEqual(out["status"], expected)
        a, b = row("A"), row("B", "adv")
        b["features"][1][:] = (0, 25)
        m = master()
        m["titles"]["B"][0] = "A"
        self.assertEqual(propose([a, b], m)["B"]["status"], "review")

    def test_exact_cosine_and_no_transitive_inference(self):
        # Independent exact threshold: (25,0)·(24,7)/(25*25)=24/25.
        m = master()
        captures = [row("A", "nov", 0, 0, (25, 0)),
                    row("B", "adv", 0, 1, (24, 7)),
                    row("C", "exh", 0, 2, (21, 13))]
        out = propose(captures, m)
        self.assertEqual(out["A"]["status"], "direct")
        self.assertEqual(out["B"]["status"], "inferred")
        self.assertEqual(out["B"]["evidence"][0]["similarities"], [0.96]*3)
        self.assertIsNone(out["C"]["proposal_key"])
        self.assertEqual(out["B"]["evidence"][0]["source"], "A")
        self.assertNotEqual(out["B"]["hash16"], out["A"]["hash16"])
        # A slightly lower cosine cannot be admitted.
        out = propose([row("A"), row("B", "adv", 0, 1, (24, 8))], m)
        self.assertEqual(out["B"]["status"], "review")

    def test_disqualified_anchor_removes_already_inferred_evidence(self):
        # A and B's seed titles are NOT similar; the bridge matches each.
        # Bridge shares the same slot/hash with B so only A may infer it.
        # Once bridge is provisionally assigned A, 16x16 collides with B and
        # removes the B seed. Another target must lose its former B evidence.
        m = master()
        m["jacket"]["adv"] = {"A": FAR, "B": "0000000000000000"}
        rows = [row("A", "nov", 0, 0, (25, 0)),
                row("B", "adv", 0, 1, (21, 13)),
                row("bridge", "adv", (1 << 32) - 1, 1, (24, 7)),
                row("B_target", "exh", 0, 2, (21, 13))]
        out = propose(rows, m)
        self.assertEqual(out["A"]["status"], "direct")
        self.assertIn("batch_near_other_song", out["B"]["reasons"])
        self.assertIn("batch_near_other_song", out["bridge"]["reasons"])
        self.assertTrue(all(out[s]["proposal_key"] is None for s in ("B", "bridge", "B_target")))
        self.assertEqual(out["B_target"]["evidence"], [])
        self.assertEqual(out["B_target"]["evidence_count"], 0)

    def test_same_slot_conflict_duplicate_and_order(self):
        m = master()
        original = [row("A", "nov", 0, 0), row("T", "adv", 0, 2)]
        dup = dict(original[0], source="A_copy")
        rows = original + [dup]
        def state(out):
            return {k: (v["status"], v["proposal_song"], v["group_id"],
                        v["evidence_count"], tuple(v["reasons"])) for k, v in out.items()}
        out = propose(copy.deepcopy(rows), m)
        self.assertEqual(out["T"]["evidence_count"], 1)
        self.assertEqual(out["A_copy"]["duplicate_of"], "A")
        self.assertEqual(state(out), state(propose(copy.deepcopy(rows[::-1]), m)))
        conflict = propose(copy.deepcopy(rows)+[row("A_other", "nov", 0, 1)], m)
        self.assertTrue(all(v["proposal_song"] is None for v in conflict.values()))
        self.assertIn("same_slot_conflict", conflict["A"]["reasons"])

    def test_invalid_missing_digest_not_a_duplicate(self):
        rows = [row("missing1"), row("missing2")]
        for r in rows:
            r["digest"] = None
            r["invalid"] = True
        out = propose(rows, master())
        self.assertIsNone(out["missing1"]["duplicate_of"])
        self.assertIsNone(out["missing2"]["duplicate_of"])
        self.assertEqual(out["missing2"]["status"], "invalid")

    def test_unknown_groups_are_not_transitive(self):
        m = master()
        rows = [row("A", "nov", 0, 0, (25, 0)), row("B", "adv", 0, 1, (24, 7)),
                row("C", "exh", 0, 2, (21, 13))]
        out = propose(rows, m, exclude_songs=("A", "B", "C"))
        self.assertTrue(all(r["proposal_song"] is None for r in out.values()))
        self.assertEqual(out["A"]["group_id"], out["B"]["group_id"])
        self.assertNotEqual(out["A"]["group_id"], out["C"]["group_id"])

    def test_shared_unknown_jacket_with_different_title_blocks_known_song(self):
        rows = [row("known"), row("unknown", "adv", 0, 0, (0, 25))]
        out = propose(rows, master())
        self.assertIsNone(out["known"]["proposal_key"])
        self.assertIn("batch_near_other_song", out["known"]["reasons"])
        self.assertIsNone(out["unknown"]["proposal_key"])

    def test_same_legacy_song_does_not_clear_title_collision(self):
        rows = [row("one"), row("two", feature=(0, 25))]
        out = propose(rows, master())
        self.assertTrue(all(r["proposal_key"] is None for r in out.values()))
        self.assertTrue(all("batch_near_other_song" in r["reasons"] for r in out.values()))

    def test_addon_same_key_and_near_other_song_and_region(self):
        m = master()
        charts = catalog(m["titles"])
        key = lambda song: next(k for k, c in charts.items()
                                if c["song"] == song and c["slot"] == "nov")
        v = HASHES[0]
        for normal, expected in (({key("A"): f"{v^1:064x}"}, "addon_same_key_conflict"),
                                 ({key("B"): f"{v^((1<<16)-1):064x}"}, "addon_near_other_song")):
            out = propose([row("A")], m, addon={"normal": normal, "exceptions": {}})["A"]
            self.assertIn(expected, out["reasons"])
            self.assertIsNone(out["proposal_key"])
        addon = {"normal": {}, "exceptions": {"shared": {"kind": "shared", "condition": "jp",
                                                           "songs": ["A", "B"], "samples": [f"{v:064x}"],
                                                           "incomplete": False}}}
        for condition, expected in ((None, "review"), ("all", "review"), ("jp", "review"), ("other", "direct")):
            out = propose([row("A")], m, addon=addon, condition=condition)["A"]
            self.assertEqual(out["status"], expected)
            self.assertTrue(out["addon_checked"])


class ProposalIndexTests(unittest.TestCase):
    def test_hash_index_matches_brute_force(self):
        rand = random.Random(972)
        values = [rand.getrandbits(256) for _ in range(40)]
        # Distributed flips and exact-boundary distances, including one-bit
        # per block to exercise the pigeonhole guarantee.
        anchor = values[0]
        for n in (1, 16, 17):
            values.append(anchor ^ sum(1 << bit for bit in rand.sample(range(256), n)))
        index = match.NearHashIndex(values)
        for observed in values:
            expected = [(v, (v ^ observed).bit_count()) for v in sorted(set(values))
                        if (v ^ observed).bit_count() <= 16]
            self.assertEqual(list(index.near(observed)), expected)

    def test_title_index_matches_independent_scalar(self):
        rand = np.random.default_rng(213)
        captures = []
        for i in range(75):
            r = row(str(i), levels=[3, 8, 14, 17] if i < 70 else [4, 8, 14, 17])
            # Several near-identical patterns with variation at the final
            # projection block, plus unrelated vectors.
            v = np.zeros(257, dtype=np.uint8)
            v[(i//4)*5:(i//4)*5+5] = 100
            v[-1] = i % 4
            r["features"] = (v, v.copy(), v.copy())
            if i % 15 == 0:
                r["features"] = (v, rand.integers(0, 146, 257, dtype=np.uint8), v)
            captures.append(r)
        index = match.TitleIndex(captures, range(len(captures)))
        observed = {(a,b) for a,b,_ in index.pairs()}
        expected = set()
        for a, fa in enumerate(index.features):
            for b, fb in enumerate(index.features[a:], start=a):
                if captures[index.groups[a][0]]["levels"] != captures[index.groups[b][0]]["levels"]:
                    continue
                valid = True
                for x, y in zip(fa[::2], fb[::2]):  # identical jackets permit artist scrolling
                    # Independent Python scalar integer comparison, not dot().
                    dot = sum(int(p)*int(q) for p, q in zip(x,y))
                    nx = sum(int(p)**2 for p in x)
                    ny = sum(int(q)**2 for q in y)
                    valid &= dot**2 * 625 >= nx*ny*576
                if valid:
                    expected.add((a,b))
        self.assertSetEqual(observed, expected)
