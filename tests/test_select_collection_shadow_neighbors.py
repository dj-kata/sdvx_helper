"""Late comparison-only row vetoes on generated observations and private Walks."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.test_select_collection_r40 import neighbor
from tests.test_select_collection_r47 import chart
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Sample
from tools.select_collection_route import Point, Route, Walk
from tools.select_collection_shadow import PROFILES, ShadowComparison, ShadowFrame, local_evidence
from tools.select_collection_shadow_replay import Acquisition, OfflineRouteReplay


class RetainedNeighborReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            demo.calibration(root)
            cls.detector = cap.Detector(cap.load_calibration(root / "calibration.json"))
        # Same artwork in the neighboring row; vary its title only.
        row = chart(1, 0, 749)
        other = chart(1, 0, 227)
        cls.images = [neighbor(chart(0, slot, 593), row, 174) for slot in range(4)]
        cls.normal = [cls.detector.observe(image) for image in cls.images]
        cls.gap_images, cls.bad_images = [], []
        for image in cls.images:
            missing, bad = image.copy(), image.copy()
            missing.paste("black", (648, 1176, 1056, 1218))
            bad.paste(other.crop((648, 1002, 1056, 1044)), (648, 1176))
            cls.gap_images.append(missing)
            cls.bad_images.append(bad)
        cls.gaps = [cls.detector.observe(image) for image in cls.gap_images]
        cls.bad = [cls.detector.observe(image) for image in cls.bad_images]

    def replay(self, name, *, left=False, duplicate=False, missing_source=False):
        start, dest, key = (3, 2, "LEFT") if left else (0, 1, "RIGHT")
        sources = self.gaps if missing_source else self.normal
        self.assertIsNone(self.gaps[dest].adjacent_below)
        self.assertEqual(Route._compare_row(self.normal[start].adjacent_below,
                                           self.normal[dest].adjacent_below), "match")
        self.assertEqual(Route._compare_row(self.normal[start].adjacent_below,
                                           self.bad[dest].adjacent_below), "contradiction")
        self.assertEqual(cap.crop_digest(self.normal[dest].parts),
                         cap.crop_digest(self.bad[dest].parts))
        route = Route("all", 2)
        route.starts = [Point.from_observation(sources[0])]
        route.visited = {i: Point.from_observation(sources[i]) for i in range(start+1)}
        route.last = route.visited[start]
        route.waiting = key
        route.before_arrow(key, sources[start], generation=7, sequence=1, at=1.)
        self.assertEqual(route._arrow_witness.source.adjacent_below is None, missing_source)
        walk = Walk(route, 0.)
        up = 1.012
        walk._after, walk.last_frame, walk.deadline = up, 1., up + 5
        walk._identity = (7, 1, 1.)
        limit, settle = PROFILES[name]
        calls = []
        def would_save(ob):
            self.assertFalse(left, "return must not save")
            calls.append(ob)
            return "duplicate" if duplicate else "saved"
        replay = OfflineRouteReplay(walk, up, candidate_window=limit,
                                    settle=settle or .60, split=name != "B",
                                    duplicate_check=would_save)
        comparison = ShadowComparison(key, 7, 1, 1., up)
        return replay, comparison, key, dest, up, calls

    def drive(self, name, stages, **kwargs):
        replay, comparison, key, dest, up, calls = self.replay(name, **kwargs)
        views = {
            "gap": (self.gap_images[dest], self.gaps[dest]),
            "normal": (self.images[dest], self.normal[dest]),
            "changed": (self.bad_images[dest], self.bad[dest]),
            "unreadable": (self.gap_images[dest], replace(self.gaps[dest], kind="unknown", sig=None)),
        }
        for i, stage in enumerate(stages, 1):
            image, ob = views[stage]
            at = up + i * .05
            sample = Sample(image, 7, i+1, at, True)
            local = local_evidence(self.detector, image, replay.witness.source, key, full_observation=ob)
            proof = replay.process(Acquisition(sample, at, image, ob, at, at), local)
            comparison.observe(ShadowFrame(7, i+1, at, local, proofs={name: proof}))
        return replay, comparison.finish()["profiles"][name], up, calls

    def test_right_conflict_after_post_confirmation_is_sticky(self):
        for name in ("C200", "C300", "D1000_200", "D1500_300"):
            with self.subTest(name=name):
                r, p, up, calls = self.drive(name, ["gap"] + ["normal"]*8 +
                                             ["changed"] + ["normal"]*3)
                self.assertEqual(len(calls), 1)
                self.assertIsNotNone(p["provisional_capture_at"])
                self.assertIsNone(p["capture_possible_at"])
                self.assertEqual(p["status"], "stopped")
                self.assertIn("adjacent_below", p["first_failure"]["reason"])
                self.assertEqual(p["first_failure"]["sequence"], 11)
                self.assertAlmostEqual(p["first_failure"]["at"], up + .5)
                self.assertLess(r.post_capture_confirmed_at, up + .5)

    def test_no_retained_source_row_is_not_minted(self):
        r, p, _, calls = self.drive("C200", ["gap"] + ["normal"]*8 +
                                    ["changed"], missing_source=True)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(r.terminal)
        self.assertEqual(p["status"], "capture_possible")
        self.assertIsNone(r.witness.source.adjacent_below)

    def test_continuous_optional_loss_remains_unverified_not_veto(self):
        r, p, _, calls = self.drive("C300", ["gap"]*12)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(r.terminal)
        self.assertEqual(p["status"], "capture_possible")

    def test_duplicate_has_no_capture_and_late_conflict_latches(self):
        r, p, up, calls = self.drive("C200", ["gap"] + ["normal"]*8 +
                                    ["changed", "normal"], duplicate=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r.duplicate_status, "duplicate")
        self.assertIsNone(r.post_capture_confirmed_at)
        self.assertLess(r.post_route_confirmed_at, up + .5)
        self.assertIsNone(p["provisional_capture_at"])
        self.assertIsNone(p["capture_possible_at"])
        self.assertEqual(p["status"], "stopped")
        self.assertIn("adjacent_below", p["first_failure"]["reason"])

    def test_left_return_has_no_capture_and_late_conflict_latches(self):
        r, p, up, calls = self.drive("C200", ["gap"] + ["normal"]*8 +
                                    ["changed", "normal"], left=True)
        self.assertTrue(r.returned)
        self.assertEqual(calls, [])
        self.assertIsNone(r.post_capture_confirmed_at)
        self.assertLess(r.post_route_confirmed_at, up + .5)
        self.assertIsNone(p["provisional_capture_at"])
        self.assertIsNone(p["capture_possible_at"])
        self.assertEqual(p["status"], "stopped")
        self.assertIn("adjacent_below", p["first_failure"]["reason"])

    def test_unreadable_post_capture_does_not_confirm(self):
        r, p, _, calls = self.drive("C200", ["gap"] + ["normal"]*4 +
                                    ["unreadable", "normal", "changed"])
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(p["provisional_capture_at"])
        self.assertIsNone(r.post_capture_confirmed_at)
        self.assertIsNone(p["capture_possible_at"])
        self.assertEqual(p["status"], "stopped")
        self.assertEqual(p["first_failure"]["reason"], "post_capture_continuity_unverified")


if __name__ == "__main__":
    unittest.main()
