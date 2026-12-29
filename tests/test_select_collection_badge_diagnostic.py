"""Generated-only calibration coverage and comparison-report regressions.

The only alternate reference is restored inside the disarmed comparison. The
actual collector always uses the same synthetic baseline calibration: no real
images, receiver, key events, or calibration file changes are involved.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, run_auto
from tools.select_collection_badge_diagnostic import apply_badge_calibration_summary
from tools.select_collection_route import Point
from tools.select_collection_shadow import local_evidence
from tools.select_collection_shadow_replay import ComparisonSession
from tools.select_collection_simulate import frame
from tools.select_propose_image import _right_feature, right_reference_coverage
from tests import test_select_collection_integration as fixtures
from tests.test_select_collection_shadow_driver import ReceiptKeys


class BadgeCalibrationDiagnostic(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.root)
        self.cal = cap.load_calibration(self.root / "calibration.json")
        # The target-level sample has an independent slot component, which
        # is also covered by a different synthetic level sample. Removing
        # the whole target level therefore does not remove the slot label.
        self.complete = dict(self.cal, right={**self.cal["right"], ("adv", 11): [
            _right_feature(demo.difficulty_image("adv", 11))]})
        self.reduced = dict(self.complete, right={key: value for key, value in self.complete["right"].items()
                                                 if key[1] != 8})
        detector = cap.Detector(self.reduced)
        self.source = Point.from_observation(detector.observe(frame(0, 0)))

    def compare(self, calibration, image, key="RIGHT", source=None):
        detector = cap.Detector(calibration)
        evidence = local_evidence(detector, image, source or self.source, key)
        row = evidence.as_dict()["detail"]["right_badge_diagnostic"]
        self.assertEqual(json.loads(json.dumps(row, allow_nan=False)), row)
        return evidence, row

    def test_missing_level_with_recognized_slot_and_restore(self):
        evidence, row = self.compare(self.reduced, frame(0, 1))
        self.assertEqual(evidence.state, "unknown")
        self.assertEqual(evidence.reason, "tab_badge_pair_unverified")
        self.assertEqual(row["slot"]["measured"], "adv")
        self.assertTrue(row["slot"]["reference_available"])
        self.assertEqual(row["level"]["expected"], 8)
        self.assertFalse(row["level"]["reference_available"])
        self.assertIsNone(row["level"]["measured"])
        self.assertEqual(row["level"]["coverage_status"], "outside_calibration")
        self.assertEqual(row["level"]["unconfirmed_reason"], "expected_reference_unavailable")
        self.assertEqual(row["level"]["measurement_reason"], "right_uncertain")
        restored, row = self.compare(self.complete, frame(0, 1))
        self.assertEqual(restored.state, "candidate")
        self.assertEqual(row["level"]["measured"], 8)
        self.assertEqual(row["status"], "covered")
        self.assertIsNone(row["level"]["unconfirmed_reason"])

    def test_component_valid_ink_not_key_or_slot_level_pair(self):
        # A labelled file with no usable ink for one region does not cover
        # that component, despite the other region being valid.
        slot_only = demo.difficulty_image("adv", 8)
        slot_only.paste("black", (15, 6, 67, 49))
        references = dict(self.reduced["right"])
        references["adv", 8] = [_right_feature(slot_only)]
        coverage = right_reference_coverage(references, "adv", 8)
        self.assertTrue(coverage["slot"]["reference_available"])
        self.assertFalse(coverage["level"]["reference_available"])
        self.assertEqual(coverage["level"]["valid_reference_count"], 0)
        # A level seen with another slot is valid; samples are independent,
        # not exact tuple entries keyed to the expected chart.
        references["nov", 8] = [_right_feature(demo.difficulty_image("nov", 8))]
        coverage = right_reference_coverage(references, "adv", 8)
        self.assertEqual(coverage["slot"]["coverage_status"], "covered")
        self.assertEqual(coverage["level"]["coverage_status"], "covered")
        self.assertEqual(coverage["level"]["valid_reference_count"], 1)

    def test_expected_slot_missing_but_level_covered(self):
        references = {key: value for key, value in self.complete["right"].items()
                      if key[0] != "adv"}
        references["nov", 8] = [_right_feature(demo.difficulty_image("nov", 8))]
        evidence, row = self.compare(dict(self.complete, right=references), frame(0, 1))
        self.assertNotEqual(evidence.state, "candidate")
        self.assertFalse(row["slot"]["reference_available"])
        self.assertEqual(row["slot"]["expected"], "adv")
        self.assertEqual(row["level"]["measured"], 8)
        self.assertTrue(row["level"]["reference_available"])

    def test_calibration_covered_but_badge_unreadable(self):
        image = frame(0, 1)
        image.paste("black", cap.BOXES["difficulty"])
        evidence, row = self.compare(self.complete, image)
        self.assertEqual(evidence.state, "unknown")
        self.assertEqual(evidence.reason, "tab_badge_pair_unverified")
        self.assertEqual(row["status"], "covered")
        for name in ("slot", "level"):
            self.assertTrue(row[name]["reference_available"])
            self.assertEqual(row[name]["measurement_reason"], "right_low_signal")
            self.assertEqual(row[name]["unconfirmed_reason"], "right_low_signal")

    def test_single_label_is_covered_but_insufficient_to_classify(self):
        references = {("adv", 8): self.complete["right"]["adv", 8]}
        evidence, row = self.compare(dict(self.complete, right=references), frame(0, 1))
        self.assertEqual(evidence.state, "unknown")
        self.assertEqual(row["status"], "calibration_incomplete")
        for name in ("slot", "level"):
            self.assertTrue(row[name]["reference_available"])
            self.assertEqual(row[name]["measurement_reason"], "right_calibration_incomplete")
            self.assertEqual(row[name]["valid_label_count"], 1)

    def test_expected_destination_is_independent_of_source_echo_and_left_read(self):
        evidence, row = self.compare(self.reduced, frame(0, 0))
        self.assertEqual(evidence.state, "source_echo")
        self.assertEqual(row["slot"]["expected"], "adv")
        self.assertEqual(row["slot"]["measured"], "nov")
        self.assertEqual(row["level"]["expected"], 8)
        self.assertEqual(row["level"]["measured"], 3)
        image = frame(0, 1)
        image.paste("black", cap.BOXES["levels"])
        evidence, row = self.compare(self.complete, image)
        self.assertEqual(evidence.state, "unknown")
        self.assertEqual(evidence.reason, "left_tab_unverified")
        self.assertEqual(row["slot"]["measured"], "adv")
        self.assertEqual(row["level"]["measured"], 8)
        # A right component alone cannot authorize a pair.
        evidence, row = self.compare(self.reduced, Image.new("RGB", (2, 2)))
        self.assertEqual(evidence.reason, "pinned_normalization_unavailable")
        self.assertEqual(row["status"], "outside_calibration")
        self.assertEqual(row["slot"]["measurement_status"], "not_observed")
        self.assertEqual(row["slot"]["measurement_reason"], "pinned_normalization_unavailable")

    def test_reverse_expected_destination_and_preserve_trusted_disagreement(self):
        detector = cap.Detector(self.complete)
        source = Point.from_observation(detector.observe(frame(0, 1)))
        evidence, row = self.compare(self.complete, frame(0, 0), key="LEFT", source=source)
        self.assertEqual(evidence.state, "candidate")
        self.assertEqual(row["slot"]["expected"], "nov")
        self.assertEqual(row["level"]["expected"], 3)
        # The existing mixed/conflict condition is not masked by missing
        # destination references. Independent trusted mismatches survive.
        image = frame(0, 1)
        image.paste(demo.difficulty_image("exh", 14), cap.BOXES["difficulty"][:2])
        evidence, row = self.compare(self.reduced, image)
        self.assertEqual(evidence.state, "mixed")
        self.assertEqual(evidence.reason, "mixed_tab_and_badge")
        self.assertEqual(row["status"], "outside_calibration")
        self.assertEqual(row["slot"]["measured"], "exh")
        self.assertEqual(row["slot"]["destination_status"], "different")

    def test_summary_separates_outside_from_timing_and_stronger_stops(self):
        def profile(status="undetected", first_failure=None):
            return dict(status=status, reason="arrival_deadline_exceeded",
                        first_failure=first_failure, candidate_at=None, capture_possible_at=None)
        for calibration, expectation in ((self.reduced, "calibration_outside"),
                                         (self.complete, "undetected")):
            summary = {"profiles": {"A": {}, "B": profile(), "C200": profile(),
                "C300": profile("stopped", {"reason": "conflict"}),
                "D1000_200": profile("observation_incomplete"),
                "D1000_300": profile("observation_unavailable")}}
            apply_badge_calibration_summary(summary, cap.Detector(calibration),
                                              self.source, "RIGHT", "RIGHT", "LEFT")
            profiles = summary["profiles"]
            self.assertEqual(profiles["B"], profile())
            self.assertEqual(profiles["C200"]["status"], expectation)
            self.assertEqual(profiles["C300"], profile("stopped", {"reason": "conflict"}))
            self.assertEqual(profiles["D1000_200"], profile("observation_incomplete"))
            self.assertEqual(profiles["D1000_300"]["status"], "observation_unavailable")
            if calibration is self.reduced:
                self.assertEqual(profiles["C200"]["reason"], "expected_right_reference_unavailable")
                self.assertEqual(profiles["D1000_300"]["arrival_blocker"], "expected_right_reference_unavailable")
            else:
                self.assertNotIn("arrival_blocker", profiles["D1000_300"])

    def run_operation(self, tag, compare, *, restored=False):
        clock = fixtures.FakeClock()
        source = fixtures.Source(clock)
        win = ReceiptKeys(source, clock)
        detector = cap.Detector(self.reduced)
        logs = []
        original_finish = ComparisonSession.finish
        def comparison_only(session, *args, **kwargs):
            self.assertFalse(win.armed)
            self.assertIs(session.detector, detector)
            try:
                session.detector = cap.Detector(self.complete, detector.rotate, detector.flip_y)
                return original_finish(session, *args, **kwargs)
            finally:
                session.detector = detector
        with cap.Catalog(self.root / tag) as catalog:
            rec = Recorder(catalog, "all", "mock", log=lambda *_: None)
            if restored:
                with patch.object(ComparisonSession, "finish", comparison_only):
                    run_auto(source, detector, rec, win, mode="all", count=2, diagnose_one=True,
                             compare_movement=compare, clock=clock, sleep=clock.sleep, log=logs.append)
            else:
                run_auto(source, detector, rec, win, mode="all", count=2, diagnose_one=True,
                         compare_movement=compare, clock=clock, sleep=clock.sleep, log=logs.append)
            actual = (tuple(win.taps), rec.saved, rec.duplicates, catalog.progress["stop_reason"])
        reports = [json.loads(row.partition(" ")[2]) for row in logs if row.startswith("[MOVE_COMPARE] ")]
        self.assertFalse(win.armed)
        self.assertIs(detector.calibration, self.reduced)
        self.assertEqual(len(reports), int(compare))
        return actual, reports[0] if reports else None

    def test_actual_entrypoint_off_on_and_reference_restore_only_offline(self):
        off, _ = self.run_operation("off", False)
        missing, miss = self.run_operation("missing", True)
        complete, good = self.run_operation("restored", True, restored=True)
        self.assertEqual(off, missing)
        self.assertEqual(off, complete)
        self.assertEqual(off[:3], (("RIGHT",), 2, 0))
        self.assertEqual(miss["right_badge_calibration"]["status"], "outside_calibration")
        self.assertEqual(good["right_badge_calibration"]["status"], "covered")
        self.assertEqual(miss["profiles"]["B"], good["profiles"]["B"])
        self.assertEqual(good["profiles"]["B"]["status"], "capture_possible")
        self.assertEqual(miss["profiles"]["C200"]["status"], "calibration_outside")
        for name, profile in miss["profiles"].items():
            if name.startswith(("C", "D")):
                self.assertIsNone(profile["capture_possible_at"])
                self.assertEqual(profile["arrival_blocker"], "expected_right_reference_unavailable")
                self.assertEqual(good["profiles"][name]["status"], "capture_possible")
        relevant = [row["local"]["detail"]["right_badge_diagnostic"] for row in miss["frames"]
                    if "right_badge_diagnostic" in row["local"]["detail"]]
        self.assertTrue(relevant)
        self.assertTrue(any(row["slot"]["measured"] == "adv" and row["level"]["measured"] is None
                            for row in relevant))
