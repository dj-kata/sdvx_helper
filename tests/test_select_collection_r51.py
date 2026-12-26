"""Virtual publications continue during slow recognition and durable storage."""
from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from tests import test_select_collection_continuous_driver as live
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt


class SaveInterval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector

    def drive(self, *, delay=0., disconnected=False, diagnostic=False, mode="down",
              slow_analysis=False, cached=False, buffered=False, work=0., fault=None):
        clock = live.FakeClock()
        logs, taps = [], []
        root = Path(self.enterContext(TemporaryDirectory()))
        archive = root / "trace.zip" if diagnostic else None

        lower = live.frame(1, 0)
        lower.paste((205, 215, 220), (748, 960, 1044, 1002))

        class Source:
            song = slot = 0
            last = None
            buffered_sent = False

            def poll(self):
                if work and 1.05 < clock.now < 1.05 + work + delay:
                    if fault == "frozen":
                        return self.last
                    if fault == "unconfirmed":
                        return app.Sample(self.last.image, self.last.generation, self.last.sequence,
                                          self.last.at, False)
                if recorder.saved:
                    if disconnected:
                        return None
                    if cached:
                        return self.last
                # A 100 Hz sender publishes independently of the polling loop.
                at = clock.now
                if buffered and recorder.saved and not self.buffered_sent:
                    # Captured during the write and delivered after commit.
                    at -= .06
                    self.buffered_sent = True
                seq = round(at * 100)
                if self.last and self.last.sequence == seq:
                    return self.last
                if self.song:
                    image = live.neighbor(lower, upper, -174)
                else:
                    image = live.neighbor(live.picture(0, 0, seq // 5), lower, 174)
                generation = ("private sender", 9)
                if work and 1.05 < clock.now < 1.05 + work + delay:
                    if fault == "different":
                        image = lower
                    if fault == "digit":
                        from tools.select_propose_image import DIGIT_X
                        x = cap.BOXES["levels"][0] + DIGIT_X[0]
                        image.putpixel((x, cap.BOXES["levels"][1] + 20), (199,)*3)
                    if fault == "generation":
                        generation = ("private sender", 10)
                self.last = app.Sample(image, generation, seq, at, True)
                return self.last

        stream = Source()
        class Keys(live.Keys):
            def pressed(self, key):
                return clock.now > (1.4 if fault == "stop" else 9) if key == self.F9 else .25 <= clock.now < .4

            def check(self):
                super().check()
                if fault == "focus" and clock.now >= 1.4:
                    raise Halt("focus lost")

            def tap(self, key):
                nonlocal upper
                upper = stream.last.image
                taps.append((clock.now, stream.last.at, key))
                super().tap(key)

        keys = Keys(stream, clock)
        upper = None
        with cap.Catalog(root / "local") as cat:
            recorder = app.Recorder(cat, mode, "mock", log=logs.append)
            original_save = cat.save
            detect = self.detector.observe
            def save(*args, **kwargs):
                if not recorder.saved and not slow_analysis:
                    clock.sleep(delay)
                    if fault == "save":
                        raise Halt("storage failed")
                return original_save(*args, **kwargs)
            def analyze(image):
                ob = detect(image)
                if clock.now == 1.05:
                    clock.sleep(work)
                if slow_analysis and clock.now == .95:
                    clock.sleep(delay)
                return ob
            with patch.object(cat, "save", save), patch.object(self.detector, "observe", analyze):
                try:
                    app.run_auto(stream, self.detector, recorder, keys, mode=mode, count=2,
                                 clock=clock, sleep=clock.sleep, log=logs.append,
                                 diagnostic_archive=archive)
                except Halt:
                    pass
            reason = cat.progress["stop_reason"]
            self.assertEqual(len(cat.paths), recorder.saved)
            if recorder.saved:
                self.assertEqual(cat.progress["last_confirmed"]["status"], "saved")
        lines = [line.removeprefix("[START_TRACE] ") for line in logs if line.startswith("[START_TRACE] ")]
        self.assertTrue(lines, logs[-4:])
        self.assertNotIn("private sender", str(lines))
        self.assertNotIn(str(root), str(lines))
        if diagnostic:
            with ZipFile(archive) as z:
                self.assertEqual(z.namelist(), ["start-trace.jsonl"])
                self.assertEqual(z.read("start-trace.jsonl").decode().splitlines(), lines)
        rows = list(map(json.loads, lines))
        self.assertEqual(len({r["trial"] for r in rows}), 1)
        if not taps:
            self.assertFalse(any(s.startswith(("[KEY]", "[OP]")) for s in logs))
        return reason, recorder.saved, taps, rows

    def test_processing_and_write_overlap_live_publications(self):
        for diagnostic in (True, False):
            reason, saved, taps, rows = self.drive(work=.18, delay=.23, diagnostic=diagnostic)
            store = next(r for r in rows if r.get("record"))
            times = store["times"]
            self.assertAlmostEqual(times["record_start"] - store["acquired"], .18)
            self.assertAlmostEqual(times["record_end"] - times["record_start"], .23)
            samples = [r for r in rows if r["stage"] == "save_checkpoint"]
            self.assertEqual([r["interval_ms"] for r in samples], [180, 230])
            self.assertTrue(all(r["tracking"] == "tracking" for r in samples))
            self.assertGreater(rows[-2]["acquired"], times["record_end"])
            if diagnostic:
                self.assertEqual((reason, saved, taps), ("diagnostic_before_input", 1, []))
            else:
                self.assertEqual((reason, saved, [k for _, _, k in taps]), ("count_limit", 2, ["DOWN"]))
                self.assertGreater(taps[0][0], times["record_end"])
                self.assertEqual(taps[0][1], rows[-2]["acquired"])

    def test_checkpoint_fault_cannot_be_hidden_by_a_good_final_frame(self):
        for fault in ("different", "digit", "generation", "frozen", "unconfirmed", "stop", "focus", "save"):
            with self.subTest(fault=fault):
                reason, saved, taps, rows = self.drive(work=.18, delay=.23, fault=fault)
                self.assertEqual((saved, taps), (0 if fault == "save" else 1, []), reason)
                self.assertNotEqual(reason, "count_limit")
                if fault == "digit":
                    self.assertEqual(rows[-2]["reason_code"], "digit_changed")
                    self.assertEqual(rows[-2]["tracking"], "not evaluated")
                if fault == "different":
                    self.assertEqual(rows[-2]["stage"], "save_checkpoint")
                    self.assertEqual(rows[-2]["reason_code"], "levels_changed")

    def test_slow_storage_loses_observations_without_losing_publications(self):
        reason, saved, taps, rows = self.drive(delay=.32)
        self.assertEqual((saved, taps), (1, []), reason)
        store = next(r for r in rows if "record_end" in r.get("times", {}))
        last = rows[-2]
        self.assertEqual(last["source"], "new")
        self.assertGreater(last["sequence"] - store["sequence"], 30)
        self.assertEqual(last["tracking"], "acquisition gap")
        self.assertEqual(last["reason_code"], "acquisition_gap")
        self.assertEqual(last["interval_ms"], 370)
        self.assertIsNone(last["panes"])
        self.assertIn("measured_dx", last["vs_previous"])
        self.assertIn("rows", last["vs_f8"])
        t = store["times"]
        self.assertAlmostEqual(t["record_end"] - t["record_start"], .32)
        for name in ("duplicate", "png", "verify", "progress", "wait", "recognition"):
            self.assertLessEqual(t[name+"_start"], t[name+"_end"])

    def test_analysis_delay_is_separate_from_record_time(self):
        reason, saved, taps, rows = self.drive(delay=.32, slow_analysis=True)
        slow = next(r for r in rows if r.get("acquired") == .95)
        times = slow["times"]
        self.assertAlmostEqual(times["recognition_end"] - times["recognition_start"], .32)
        self.assertEqual(rows[-2]["tracking"], "acquisition gap")
        self.assertEqual(taps, [], reason)

    def test_sender_loss_is_not_a_new_frame(self):
        for fault, status in (("disconnected", "disconnected"), ("cached", "cached")):
            reason, saved, taps, rows = self.drive(**{fault: True})
            self.assertEqual((saved, taps), (1, []), reason)
            self.assertEqual(rows[-2]["source"], status)
            self.assertEqual(rows[-2]["tracking"], "not evaluated")

    def test_fresh_after_commit_required_for_one_arrow(self):
        reason, saved, taps, rows = self.drive(delay=.05)
        self.assertEqual((reason, saved), ("count_limit", 2))
        self.assertEqual([k for _, _, k in taps], ["DOWN"])
        store = next(r for r in rows if "record_end" in r.get("times", {}))
        self.assertGreater(taps[0][1], store["times"]["record_end"])

    def test_frame_published_during_save_cannot_trigger_input(self):
        reason, saved, taps, rows = self.drive(delay=.10, buffered=True)
        self.assertEqual((reason, saved), ("count_limit", 2))
        end = next(r["times"]["record_end"] for r in rows if "record_end" in r.get("times", {}))
        first, second = [r for r in rows if r["stage"] == "post_save"]
        self.assertLess(first["acquired"], end)
        self.assertGreater(second["acquired"], end)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1], second["acquired"])

    def test_diagnostic_stops_before_request_and_archives_measurements(self):
        for mode in ("down", "all"):
            reason, saved, taps, rows = self.drive(diagnostic=True, mode=mode)
            self.assertEqual((reason, saved, taps), ("diagnostic_before_input", 1, []))
            self.assertIn("post_save_check", rows[-2]["times"])
            self.assertEqual(len(rows[-2]["panes"]), 3)
