"""Generated fixed-publication clock for source-echo acquisition pacing."""
import json
from math import floor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from PIL import Image, ImageOps

from tests import test_select_collection_continuous_driver as live
from tests.select_collection_test_support import FakeClock, Keys
from tests.select_collection_test_support import neighbor
from tests.test_select_collection_r47 import chart
from tests.select_collection_test_support import strokes
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt


class DownPolling(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector

    def drive(self, first_destination, *, processing=.17, poll_cost=.02,
              period=.01, phase=0., disturbances=(), mutate_cached=False):
        # All frames are generated here. Their publication times after the
        # final validated pre-key acquisition are fixed, regardless of poll
        # count or consumer processing speed.
        a, b, c, u = (chart(song, 0, seed) for song, seed in
                      ((0, 62), (1, 178), (1, 963), (0, 800)))
        # Give the three successor rows independently distinctive art.
        for im, seed in ((b, 381), (c, 581), (u, 248)):
            art = live.demo.jacket(seed)
            im.paste(art.crop((20, 20, 364, 364)), (98, 245))
            im.paste(im.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))

        source_image = neighbor(neighbor(neighbor(a, u, -174), b, 174), c, 348)
        # The old row moves up. Its art is exact but its right title is at
        # another marquee phase and cannot prove a text match: timely art
        # evidence and an expired fallback must really remain distinct.
        upper = a.copy()
        right = cap.BOXES["title_right"]
        crop = strokes(91, 408, 30, long=True).crop((0, 0, 408, 30))
        upper.paste(crop, (right[0], right[1]+5))
        target_image = neighbor(neighbor(b, upper, -174), c, 174)
        # A one-pixel change in observed UI gate outside the five saved
        # regions still requires full recognition; compare a truly unrelated
        # corner separately. Two real list contradictions remain mandatory.
        pixel = source_image.copy()
        pixel.putpixel((600, 870), tuple(v ^ 1 for v in pixel.getpixel((600, 870))))
        corner = source_image.copy()
        corner.putpixel((11, 11), tuple(v ^ 1 for v in corner.getpixel((11, 11))))
        conflict = source_image.copy()
        conflict.paste(c.crop(right), (right[0], right[1]+174))
        skip = neighbor(c, b, -174)
        disturbed = dict(pixel=pixel, corner=corner, conflict=conflict, skip=skip,
                         unconfirmed=source_image)
        clock = FakeClock()
        logs = []
        self.read_evidence = []
        self.detector_calls = []

        class Camera:
            folder = False
            sent = None
            last = None
            reads = []
            # Source continues publishing old selection until a complete
            # arrival frame appears. No synthetic frame time is advanced
            # manually by the driver's sleep callback.
            def poll(self):
                clock.sleep(.02 if self.sent is None else poll_cost)
                now = clock()
                kind = "source"
                if self.sent is None:
                    at = round(now, 3)
                    image = source_image
                else:
                    dt = now-self.sent
                    if dt < first_destination:
                        # Latest independently timed old publication.
                        # Preserve the original default schedule exactly.
                        off = (max(0, int(dt*100))/100 if period == .01 and phase == 0
                               else max(0., phase + floor((dt-phase)/period)*period))
                        image = source_image
                        for start, end, name in disturbances:
                            if start <= off < end:
                                image, kind = disturbed[name], name
                                break
                    else:
                        off = (first_destination + max(0, int((dt-first_destination)*100))/100
                               if period == .01 else
                               first_destination + max(0, floor((dt-first_destination)/period))*period)
                        image = target_image
                        kind = "destination"
                    at = round(self.sent+off, 6)
                # Keep identity monotonic across pre- and post-key frames.
                seq = round(at*1000000)
                if (mutate_cached and self.sent is not None and self.last is not None
                        and seq == self.last.sequence and kind == "source"):
                    # Sender claims the same acquisition but changes its
                    # pixels to a skip. This must stop, not be ignored.
                    image,kind = skip,"skip"
                self.reads.append((now, at, image is target_image))
                self.last_kind = kind
                self.last = app.Sample(image, 1, seq, at, sender_new=kind != "unconfirmed")
                if self.sent is not None:
                    owner.read_evidence.append((seq, round((at-self.sent)*1000), kind, self.last.sender_new))
                return self.last

        owner = self
        camera = Camera()

        class Detector:
            def observe(self, image):
                ob = DownPolling.detector.observe(image)
                if camera.sent is not None:
                    owner.detector_calls.append((camera.last.sequence,
                        round((camera.last.at-camera.sent)*1000), camera.last_kind))
                if camera.sent is not None and camera.last.at-camera.sent < first_destination:
                    cost = (processing[min(len(owner.detector_calls)-1, len(processing)-1)]
                            if isinstance(processing, tuple) else processing)
                    clock.sleep(cost)
                return ob

        class Sink(Keys):
            def pressed(self, key):
                if key == self.F9:
                    return clock() > 8 or len(self.taps) > 1
                return .25 <= clock() < .4

            def tap(self, key):
                self.check()
                self.taps.append(key)
                camera.sent = camera.last.at
                # Mock adapter/return overhead, not a physical hold duration.
                clock.sleep(.12)

        keys = Sink(camera, clock)
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"captures") as catalog:
            recorder = app.Recorder(catalog, "down", "synthetic", log=logs.append)
            try:
                app.run_auto(camera, Detector(), recorder, keys, mode="down", count=2,
                             clock=clock, sleep=clock.sleep, log=logs.append, diagnose_one=True)
            except Halt:
                pass
            count = recorder.saved
            reason = catalog.progress["stop_reason"]
        events = [json.loads(s[7:]) for s in logs if s.startswith("[MOVE] ")]
        ops = [json.loads(s[5:]) for s in logs if s.startswith("[OP] ")]
        row = next((v["row_outcome"] for v in ops if v["event"] == "transition"), None)
        ends = [e for e in events if e["event"] == "end"]
        arrival = ends[-1]["first_valid"]["ms"] if ends and ends[-1]["first_valid"] else None
        return count, keys.taps, reason, row, arrival, camera.reads, events

    def test_processing_time_is_not_followed_by_redundant_wait(self):
        result = self.drive(.35)
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "verified_one_row"), result[:5])
        self.assertLess(result[4], 400)

    def test_expired_publication_does_not_become_verified(self):
        result = self.drive(.406)
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "adjacent_matched"), result[:5])
        self.assertGreater(result[4], 400)

    def test_exact_echo_catchup_under_other_phases_and_variable_cost(self):
        cases = ((.361, (.113, .091, .141), .013, .004, .014),
                 (.373, (.154, .09), .011, .003, .013))
        for arrival, costs, period, phase, read in cases:
            with self.subTest(arrival=arrival):
                result = self.drive(arrival, processing=costs, period=period,
                                    phase=phase, poll_cost=read)
                self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "verified_one_row"),
                                 result[:5])
                self.assertLessEqual(result[4], 400)
                reads = [r for r in self.read_evidence if r[2] == "source" and r[3]]
                classified = [r for r in self.detector_calls if r[2] == "source"]
                self.assertGreater(len({r[0] for r in reads}), len(classified))
                # The first post-key frame can now use the exact complete
                # detector input from the validated pre-send publication.
                self.assertEqual(len(classified), 0)

    def test_single_changed_pixel_breaks_exact_echo_chain(self):
        result = self.drive(.385, processing=(.08, .085), disturbances=((.22, .25, "pixel"),))
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "adjacent_matched"))
        self.assertGreater(result[4], 400)
        changed = [r for r in self.read_evidence if r[2] == "pixel"]
        self.assertTrue(changed)
        self.assertTrue(any(r[2] == "pixel" and r[0] == changed[0][0] for r in self.detector_calls))
        later = [r for r in self.detector_calls
                 if r[2] == "source" and r[1] > changed[0][1]]
        self.assertTrue(later, "return to old pixels after change must be classified again")

    def test_normalized_detector_evidence_includes_all_row_and_gate_inputs(self):
        image = chart(0, 0, 173)
        corner = image.copy()
        corner.putpixel((11, 11), (1, 2, 3))
        for angle, flip in ((0,False),(90,True),(180,False),(270,True)):
            def encode(pic):
                rotations = {0:None, 90:Image.Transpose.ROTATE_90,
                             180:Image.Transpose.ROTATE_180,270:Image.Transpose.ROTATE_270}
                raw = pic if angle == 0 else pic.transpose(rotations[angle])
                return ImageOps.flip(raw) if flip else raw
            detector = cap.Detector(self.detector.calibration, rotate=str(angle), flip_y=flip)
            sample = encode(image)
            ob = detector.observe(sample)
            self.assertEqual(ob.kind, "song")
            original = detector.echo_pixels(sample, ob.geometry)
            self.assertEqual(original, detector._echo_pixels)
            self.assertEqual(detector.echo_pixels(encode(corner), ob.geometry), original)
            for xy in ((600,870), (748,700), (650,828), (800,1400),
                       (200,400), (300,1060), (160,960), (600,990)):
                changed = image.copy()
                current = changed.getpixel(xy)
                changed.putpixel(xy, tuple(v ^ 1 for v in current))
                self.assertNotEqual(detector.echo_pixels(encode(changed), ob.geometry), original)
            self.assertIsNone(detector.echo_pixels(sample.convert("RGBA"), ob.geometry))
            self.assertIsNone(detector.echo_pixels(sample.resize((320,320)), ob.geometry))
            detector.observe_checkpoint(sample, ob)
            self.assertIsNone(detector._echo_observation)
            self.assertIsNone(detector._echo_pixels)

    def test_nonjudgment_corner_does_not_repeat_detector(self):
        result = self.drive(.385, processing=.17, disturbances=((.18, .37, "corner"),))
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "verified_one_row"))
        self.assertLessEqual(result[4], 400)
        self.assertTrue(any(r[2] == "corner" for r in self.read_evidence))
        self.assertFalse(any(r[2] == "corner" for r in self.detector_calls))

    def test_changed_neighbor_or_intermediate_skip_is_not_an_echo(self):
        for kind in ("conflict", "skip"):
            with self.subTest(kind=kind):
                result = self.drive(.365, processing=(.08, .015),
                                    disturbances=((.29, .325, kind),))
                self.assertEqual(result[:2], (1, ["DOWN"]), result[:5])
                self.assertTrue(any(r[2] == kind for r in self.detector_calls))
                self.assertIn(result[3], ("contradiction", "verified_skip", "suspected_skip"))

    def test_unconfirmed_echo_breaks_chain_without_receiving_credit(self):
        result = self.drive(.385, processing=(.08, .015), disturbances=((.29, .32, "unconfirmed"),))
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "adjacent_matched"), result[:5])
        self.assertGreater(result[4], 400)
        unconfirmed = [r for r in self.read_evidence if r[2] == "unconfirmed"]
        self.assertTrue(unconfirmed)
        self.assertFalse(any(r[2] == "unconfirmed" for r in self.detector_calls))
        self.assertTrue(any(r[2] == "source" and r[1] > unconfirmed[0][1]
                            for r in self.detector_calls))

    def horizontal_drive(self, destination, processing, *, contradiction=False):
        # Fixed publication timeline independent of polling. Force one or
        # more readable old-slot frames before a same-song ADV becomes
        # visible. Mock processing cost is not key hold duration.
        source_image, target_image = chart(0, 0, 173), chart(0, 1, 173)
        foreign = chart(1, 0, 721)
        clock = FakeClock()
        logs, source_times = [], []
        class Source:
            folder = False
            sent = None
            last = None
            def poll(self):
                clock.sleep(.02)
                at = clock()
                elapsed = 0 if self.sent is None else at-self.sent
                image = source_image if elapsed < destination else target_image
                if contradiction and self.sent is not None and elapsed < destination:
                    image = foreign
                self.last = app.Sample(image, 1, round(at*1000000), at, sender_new=True)
                return self.last
        source = Source()
        class Detector:
            def observe(self, image):
                ob = DownPolling.detector.observe(image)
                if source.sent is not None and source.last.at-source.sent < destination:
                    source_times.append(round((source.last.at-source.sent)*1000))
                    clock.sleep(processing)
                return ob
        class Sink(Keys):
            def pressed(self, key):
                if key == self.F9:
                    return clock() > 6 or len(self.taps) > 1
                return .25 <= clock() < .4
            def tap(self, key):
                self.check()
                self.taps.append(key)
                source.sent = source.last.at
                clock.sleep(.20)
        keys = Sink(source, clock)
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"captures") as catalog:
            recorder = app.Recorder(catalog, "all", "synthetic", log=logs.append)
            try:
                app.run_auto(source, Detector(), recorder, keys, mode="all", count=2,
                             clock=clock, sleep=clock.sleep, log=logs.append, diagnose_one=True)
            except Halt:
                pass
            saved = recorder.saved
        events = [json.loads(x[7:]) for x in logs if x.startswith("[MOVE] ")]
        end = [x for x in events if x["event"] == "end"][-1]
        arrival = end["first_valid"]["ms"] if end["first_valid"] else None
        polls = [json.loads(x[12:]) for x in logs if x.startswith("[MOVE_POLL] ")]
        return saved, keys.taps, arrival, source_times, polls

    def test_horizontal_old_slot_processing_counts_towards_cadence(self):
        result = self.horizontal_drive(.34, .09)
        self.assertEqual(result[:2], (2, ["RIGHT"]))
        self.assertLessEqual(result[2], 400)
        self.assertTrue(result[3])
        old_poll = next(x for x in result[4] if x.get("after_pre_send_ms") == result[3][0])
        self.assertTrue(old_poll["switching"])
        self.assertEqual(old_poll["actual_wait_ms"], 0)
        self.assertGreaterEqual(old_poll["recognition_ms"], 90)

    def test_horizontal_early_poll_may_find_old_slot_again(self):
        result = self.horizontal_drive(.35, .025)
        # This actual second source publication is still old. Faster
        # polling does not guarantee every arrival will beat the deadline;
        # the late static direct route is separately allowed.
        self.assertEqual(result[:2], (2, ["RIGHT"]))
        self.assertGreaterEqual(len(result[3]), 2)
        self.assertGreater(result[2], 400)
        for elapsed in result[3]:
            poll = next(x for x in result[4] if x.get("after_pre_send_ms") == elapsed)
            self.assertTrue(poll["switching"])
            self.assertLess(poll["actual_wait_ms"], 50)

    def test_horizontal_conflict_still_stops_after_one_input(self):
        result = self.horizontal_drive(.34, .09, contradiction=True)
        self.assertEqual(result[:2], (1, ["RIGHT"]))

    def test_mutated_cached_source_stops_instead_of_discarding_skip(self):
        result = self.drive(.35, processing=0., period=.10, phase=.0,
                            poll_cost=.003, mutate_cached=True)
        self.assertEqual(result[:2],(1,["DOWN"]),result[:5])
        self.assertIn("cached source acquisition changed",result[2])
        self.assertTrue(any(r[2]=="skip" for r in self.read_evidence))

    def test_cached_publications_are_not_observed_again(self):
        result = self.drive(.34, processing=.09, period=.035, phase=.007, poll_cost=.003)
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "verified_one_row"),
                         result[:5])
        reads = [r[0] for r in self.read_evidence if r[2] == "source"]
        self.assertGreater(len(reads), len(set(reads)))
        frames = [r["sequence"] for r in result[-1] if r["event"] == "frame"]
        self.assertEqual(len(frames), len(set(frames)))


if __name__ == "__main__":
    unittest.main()
