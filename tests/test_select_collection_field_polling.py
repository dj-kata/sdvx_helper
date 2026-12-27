"""Generated fixed-publication clock for source-echo acquisition pacing."""
import json
from math import floor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests import test_select_collection_continuous_driver as live
from tests.test_select_collection_integration import FakeClock, Keys
from tests.test_select_collection_r40 import neighbor
from tests.test_select_collection_r47 import chart
from tests.test_select_collection_r34 import strokes
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt


class DownPolling(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector

    def drive(self, first_destination, *, processing=.17, poll_cost=.02,
              period=.01, phase=0., disturbances=()):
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
        # Source-only one-pixel change outside the five saved regions;
        # and two real contradictions within the observed list.
        pixel = source_image.copy()
        pixel.putpixel((11, 11), tuple(v ^ 1 for v in pixel.getpixel((11, 11))))
        conflict = source_image.copy()
        conflict.paste(c.crop(right), (right[0], right[1]+174))
        skip = neighbor(c, b, -174)
        disturbed = dict(pixel=pixel, conflict=conflict, skip=skip,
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
                self.assertEqual(len(classified), 1)

    def test_single_changed_pixel_breaks_exact_echo_chain(self):
        result = self.drive(.385, processing=(.08, .015, .015), disturbances=((.29, .32, "pixel"),))
        self.assertEqual(result[:4], (2, ["DOWN"], "count_limit", "adjacent_matched"))
        self.assertGreater(result[4], 400)
        changed = [r for r in self.read_evidence if r[2] == "pixel"]
        self.assertTrue(changed)
        self.assertTrue(any(r[2] == "pixel" and r[0] == changed[0][0] for r in self.detector_calls))
        later = [r for r in self.detector_calls
                 if r[2] == "source" and r[1] > changed[0][1]]
        self.assertTrue(later, "return to old pixels after change must be classified again")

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
