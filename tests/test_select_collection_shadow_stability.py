"""Independent diagnostics for the gated, private Walk (synthetic input only)."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, Sample, run_auto
from tools.select_collection_route import Halt, Point, Route, Walk
from tools.select_collection_shadow import LocalEvidence, PROFILES, ShadowComparison, ShadowFrame, local_evidence
from tools.select_collection_shadow_replay import Acquisition, OfflineRouteReplay, _SplitStability
from tools.select_collection_simulate import frame
from tests import test_select_collection_integration as fixtures
from tests.test_select_collection_shadow_timing import DelayedSource, DelayedKeys, run_case
from tests.test_select_collection_r34 import scene

SPLIT = tuple(name for name in PROFILES if name != "B")


class SplitReplayStability(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.root)
        self.calibration = cap.load_calibration(self.root / "calibration.json")

    def run_local_mask(self, mask):
        before, _, _ = run_case(self.root / "off", self.calibration,
                                pre_cost=0., delay=.08, kind="normal", compare=False)
        number = 0
        def observe(*args, **kwargs):
            nonlocal number
            evidence = local_evidence(*args, **kwargs)
            if evidence.state == "candidate":
                number += 1
                if mask(number):
                    return LocalEvidence("unknown", "generated_local_read_missing")
            return evidence
        with patch("tools.select_collection_shadow.local_evidence", side_effect=observe):
            after, result, _ = run_case(self.root / "on", self.calibration,
                                       pre_cost=0., delay=.08, kind="normal")
        self.assertEqual(after, before)
        self.assertEqual(after[:2], (("DOWN",), 2))
        return result

    def test_split_window_starts_with_both_local_and_full_evidence(self):
        # Drop local-only evidence for two destination publications, while
        # the ordinary recognition, title track and A remain intact.
        report = self.run_local_mask(lambda i: i <= 2)
        first = next(f["at"] for f in report["frames"] if f["local"]["state"] == "candidate")
        for name in SPLIT:
            with self.subTest(name=name):
                result = report["profiles"][name]
                duration = PROFILES[name][1]
                self.assertEqual(result["status"], "capture_possible", result)
                self.assertEqual(result["stable_start_at"], first)
                self.assertGreaterEqual(result["provisional_capture_at"], first + duration)
                if result["post_capture_confirmed_at"] is not None:
                    self.assertGreater(result["post_capture_confirmed_at"], result["provisional_capture_at"])
        self.assertLess(report["profiles"]["C200"]["provisional_capture_at"],
                        report["profiles"]["C300"]["provisional_capture_at"])

    def test_local_gap_requires_new_window_and_no_unobserved_completion(self):
        # A new local publication after a long read-loss segment must not
        # reuse the old duration, even though A reaches its stop normally.
        complete = self.run_local_mask(lambda i: 2 <= i <= 4)
        restored = next(f["at"] for f in complete["frames"]
                        if f["local"]["state"] == "candidate"
                        and f["at"] > complete["profiles"]["C200"]["candidate_at"])
        for name in SPLIT:
            result = complete["profiles"][name]
            self.assertEqual(result["stable_start_at"], restored)
            self.assertGreaterEqual(result["provisional_capture_at"], restored + PROFILES[name][1])
        # Different temporary catalog to avoid testing a duplicate here.
        self.root = self.root / "second"
        self.root.mkdir()
        incomplete = self.run_local_mask(lambda i: 3 <= i <= 12)
        for name in SPLIT:
            result = incomplete["profiles"][name]
            self.assertIsNone(result["provisional_capture_at"], result)
            self.assertIsNone(result["post_capture_confirmed_at"], result)
            self.assertIsNone(result["capture_possible_at"], result)

    def test_candidate_deadline_does_not_extend_when_detail_stabilizes(self):
        actual, report, _ = run_case(self.root / "late", self.calibration,
                                   pre_cost=0., delay=.65, kind="normal")
        self.assertEqual(actual[:2], (("DOWN",), 2))
        for name in ("C200", "C300"):
            result = report["profiles"][name]
            self.assertIsNone(result["candidate_at"])
            self.assertIsNone(result["stable_start_at"])
            self.assertIsNone(result["provisional_capture_at"])
            self.assertIsNone(result["post_capture_confirmed_at"])
        for name in ("D1000_200", "D1000_300", "D1500_200", "D1500_300"):
            self.assertEqual(report["profiles"][name]["status"], "capture_possible")

    def test_late_generated_row_title_conflict_revokes_not_erases_capture(self):
        class ChangedTitle(DelayedSource):
            def __init__(self, clock):
                super().__init__(clock, "normal", .08)
                self.unrelated = scene(0, 901)

            def poll(self):
                sample = super().poll()
                if self.release is not None and .44 <= sample.at-self.release < .49:
                    damaged = sample.image.copy()
                    # Only the next visible title changes. The selected row
                    # and all three retained thumbnails are unchanged.
                    damaged.paste(self.unrelated.crop((648, 1002, 1056, 1044)), (648, 1176))
                    return replace(sample, image=damaged)
                return sample

        outcomes = []
        report = None
        for compare in (False, True):
            clock = fixtures.FakeClock()
            source = ChangedTitle(clock)
            keys = DelayedKeys(source, clock, 0.)
            logs = []
            with cap.Catalog(self.root / str(compare)) as catalog:
                recorder = Recorder(catalog, "down", "mock", log=logs.append)
                try:
                    run_auto(source, cap.Detector(self.calibration), recorder, keys,
                             mode="down", count=2, clock=clock, sleep=clock.sleep,
                             diagnose_one=True, compare_movement=compare, log=logs.append)
                except Halt:
                    pass
                outcomes.append((tuple(keys.taps), recorder.saved, catalog.progress["stop_reason"]))
            if compare:
                report = next(json.loads(x.partition(" ")[2]) for x in logs if x.startswith("[MOVE_COMPARE] "))
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(outcomes[0][:2], (("DOWN",), 1))
        for name in SPLIT:
            with self.subTest(name=name):
                result = report["profiles"][name]
                self.assertIsNotNone(result["provisional_capture_at"], result)
                self.assertIsNotNone(result["first_failure"], result)
                self.assertGreater(result["first_failure"]["at"], result["provisional_capture_at"])
                self.assertIsNone(result["capture_possible_at"])

    def replay_return(self, *, destination, profile="B"):
        # Construct the established prior visits for a LEFT return. This
        # exercises the actual private Route/Walk, not the live entry point.
        detector = cap.Detector(self.calibration)
        old_images = [frame(0, slot) for slot in range(4)]
        prior = [detector.observe(image) for image in old_images]
        route = Route("all", 2)
        route.starts = [Point.from_observation(prior[0])]
        route.visited = {ob.slot: Point.from_observation(ob) for ob in prior}
        route.last = route.visited[3]
        route.waiting = "LEFT"
        route.before_arrow("LEFT", prior[3], generation=1, sequence=1, at=1.)
        walk = Walk(route, 0.)
        up = 1.012
        walk._after, walk.last_frame, walk.deadline = up, 1., up+5
        walk._identity = (1, 1, 1.)
        limit, settle = PROFILES[profile]
        replay = OfflineRouteReplay(walk, up, candidate_window=limit, settle=settle or .60,
                                    split=profile!="B", duplicate_check=lambda _: self.fail("return must not save"))
        comparison = ShadowComparison("LEFT", 1, 1, 1., up)
        first_destination = None
        for seq in range(2, 12):
            at = up + (seq-1)*.1
            if destination and seq > 2:
                slot = 2
                if first_destination is None:
                    first_destination = at
            else:
                slot = 3
            sample = Sample(old_images[slot], 1, seq, at, True)
            ob = prior[slot]
            local = local_evidence(detector, sample.image, replay.witness.source, "LEFT", full_observation=ob)
            proof = replay.process(Acquisition(sample, at, sample.image, ob, at, at), local)
            comparison.observe(ShadowFrame(1, seq, at, local, proofs={profile:proof}))
        return replay, comparison.finish()["profiles"][profile], first_destination

    def test_left_return_and_source_only_B_detail_time(self):
        old, detail, first_destination = self.replay_return(destination=False)
        self.assertIsNone(detail["detail_ready_at"])
        self.assertFalse(old.returned)
        replay, detail, first_destination = self.replay_return(destination=True)
        self.assertEqual(detail["detail_ready_at"], first_destination)
        self.assertTrue(replay.returned)
        self.assertFalse(replay.captured)
        self.assertIsNone(detail["capture_possible_at"])
        self.assertIsNone(replay.post_capture_confirmed_at)
        for name in SPLIT:
            with self.subTest(profile=name):
                trial, detail, first_destination = self.replay_return(destination=True, profile=name)
                self.assertTrue(trial.returned)
                self.assertFalse(trial.captured)
                self.assertIsNone(detail["capture_possible_at"])
                self.assertIsNone(trial.post_capture_confirmed_at)
                self.assertIsNotNone(detail["stable_complete_at"])
                self.assertGreaterEqual(detail["stable_complete_at"], detail["stable_start_at"] + PROFILES[name][1])

    def test_single_window_exact_boundary_and_reset(self):
        detector = cap.Detector(self.calibration)
        ob = detector.observe(frame(0, 1))
        from math import nextafter, inf
        for duration in (.2, .3):
            for origin in (1., 500.):
                with self.subTest(duration=duration, origin=origin):
                    stable = _SplitStability(duration, None)
                    stable.current_identity = (1, "track")
                    stable.eligible = True
                    self.assertFalse(stable.push(ob, origin))
                    self.assertFalse(stable.push(ob, origin + .1))
                    self.assertFalse(stable.push(ob, nextafter(origin+duration, -inf)))
                    self.assertTrue(stable.push(ob, origin+duration))
                    self.assertEqual(stable.completed_at, origin+duration)
                    stable.eligible = False
                    self.assertFalse(stable.push(ob, origin+duration+.01))
                    self.assertEqual(stable.count, 0)
                    self.assertIsNone(stable.completed_at)
