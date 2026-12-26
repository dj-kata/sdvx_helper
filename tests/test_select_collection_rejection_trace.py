"""Exercise the F8 event loop with synthetic observations and an in-memory sender."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

from tests import test_select_collection_continuous_driver as live
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_propose_image import DIGIT_X


class RejectionTrace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.image = live.frame(0, 0)
        cls.first = live.ContinuousCollector.detector.observe(cls.image)

    def trace(self, second, *, sender=True, focus=True, missing=False,
              repoll=None, press=.05):
        clock = live.FakeClock()
        source = Mock()
        def poll():
            if repoll and clock.now > .05:
                return repoll(clock.now)
            return app.Sample(self.image, ("secret-sender", 8), round(clock.now * 20), clock.now,
                              sender_new=sender and (not missing or clock.now > 0))
        source.poll.side_effect = poll
        detector = Mock()
        detector.observe.side_effect = lambda _: replace(
            second if clock.now else self.first, reason="secret-title")
        keys = live.Keys(source, clock)
        keys.pressed = lambda key: clock.now > press if key == keys.F9 else clock.now == press
        if not focus:
            keys.arm = Mock(side_effect=app.Halt("level digit image changed /secret-path/approval"))
        logs = []
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"captures") as catalog:
            recorder = app.Recorder(catalog, "down", "secret-sender", log=logs.append)
            archive = Path(tmp)/"diagnostic.zip"
            with self.assertRaisesRegex(app.Halt, "F9"):
                app.run_auto(source, detector, recorder, keys, mode="down", count=2,
                             diagnostic_archive=archive, clock=clock, sleep=clock.sleep, log=logs.append)
            self.assertEqual((recorder.saved, keys.taps), (0, []))
            with ZipFile(archive) as z:
                self.assertEqual(z.namelist(), ["start-trace.jsonl"])
                raw = z.read("start-trace.jsonl")
        self.assertNotIn(b"secret", raw)
        rejection, end = map(json.loads, raw.splitlines())
        self.assertEqual((rejection["stage"], end["result"]), ("F8 rejected", "F9"))
        return rejection

    def test_slot_change_precedes_digit_evaluation(self):
        row = self.trace(replace(self.first, slot=2))
        self.assertEqual(row["reason_code"], "slot_changed")
        self.assertEqual((row["previous_slot"], row["slot"], row["interval_ms"]), (0, 2, 50))
        self.assertIsNone(row["digit_failures"])

    def test_decoded_change_only_names_the_affected_place(self):
        levels = list(self.first.levels)
        levels[0] += 1
        row = self.trace(replace(self.first, levels=tuple(levels)))
        self.assertEqual(row["reason_code"], "levels_changed")
        self.assertEqual(row["digit_failures"], [{"slot": "nov", "place": "ones"}])

    def test_image_failure_is_separate_from_decoded_change(self):
        image = self.image.copy()
        image.paste("white", (24 + DIGIT_X[0], 1060, 28 + DIGIT_X[0], 1064))
        parts = cap.crops(image)
        row = self.trace(replace(self.first, parts=parts, sig=cap.Signature.make(parts)))
        self.assertEqual(row["reason_code"], "digit_changed")
        self.assertEqual(row["digit_failures"], [{"slot": "nov", "place": "tens"}])

    def test_focus_error_text_is_private(self):
        row = self.trace(self.first, focus=False)
        self.assertEqual((row["reason_code"], row["interval_ms"]), ("focus_rejected", 50))

    def test_no_previous_candidate_or_unconfirmed_sender(self):
        for kwargs, code in ((dict(missing=True), "candidate_missing"),
                             (dict(sender=False), "sender_unconfirmed")):
            row = self.trace(self.first, **kwargs)
            self.assertEqual(row["reason_code"], code)
            self.assertIsNone(row["interval_ms"])
            self.assertIsNone(row["digit_failures"])

    def test_repeated_cached_poll_keeps_original_comparison_separate(self):
        frame = app.Sample(self.image, ("secret-sender", 8), 1, .05, True)
        row = self.trace(replace(self.first, slot=3), repoll=lambda _: frame, press=.2)
        self.assertEqual((row["source"], row["acquired"], row["times"]["poll_end"]),
                         ("cached", .05, .2))
        self.assertNotIn("recognition_start", row["times"])
        self.assertIsNone(row["interval_ms"])
        self.assertEqual(row["comparison"], {"previous_slot": 0, "slot": 3, "interval_ms": 50})
        self.assertEqual(row["reason_code"], "slot_changed")

    def test_no_comparison_reuse_across_publications_or_loss(self):
        frame = app.Sample(self.image, ("secret-sender", 8), 1, .05, True)
        levels = list(self.first.levels)
        levels[0] += 1
        second = replace(self.first, levels=tuple(levels))
        for other in (None, replace(frame, sender_new=False), replace(frame, at=.08),
                      replace(frame, generation=("secret-sender", 9)), replace(frame, sequence=7)):
            with self.subTest(other=other is None):
                row = self.trace(second, repoll=lambda t: other if t == .1 else frame, press=.15)
                self.assertNotIn("comparison", row)
                self.assertNotEqual(row["reason_code"], "levels_changed")
                self.assertIsNone(row["digit_failures"])

    def test_expired_cached_frame_does_not_reuse_slots(self):
        frame = app.Sample(self.image, ("secret-sender", 8), 1, .05, True)
        row = self.trace(replace(self.first, slot=2), repoll=lambda _: frame, press=.45)
        self.assertEqual(row["reason_code"], "stale_frame")
        self.assertNotIn("comparison", row)
        self.assertNotIn("previous_slot", row)
