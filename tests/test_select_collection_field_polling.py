"""Generated fixed-publication clock for source-echo acquisition pacing."""
import json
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

    def drive(self, first_destination, *, processing=.17):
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
        clock = FakeClock()
        logs = []

        class Camera:
            folder = False
            sent = None
            last = None
            reads = []
            # Source continues publishing old selection until a complete
            # arrival frame appears. No synthetic frame time is advanced
            # manually by the driver's sleep callback.
            def poll(self):
                clock.sleep(.02)
                now = clock()
                if self.sent is None:
                    at = round(now, 3)
                    image = source_image
                else:
                    dt = now-self.sent
                    if dt < first_destination:
                        # Latest old publication every 10ms.
                        off = max(0, int(dt*100))/100
                        image = source_image
                    else:
                        off = first_destination+max(0, int((dt-first_destination)*100))/100
                        image = target_image
                    at = round(self.sent+off, 6)
                # Keep identity monotonic across pre- and post-key frames.
                seq = round(at*1000000)
                self.reads.append((now, at, image is target_image))
                self.last = app.Sample(image, 1, seq, at, sender_new=True)
                return self.last

        camera = Camera()

        class Detector:
            def observe(self, image):
                ob = DownPolling.detector.observe(image)
                if camera.sent is not None and camera.last.at-camera.sent < first_destination:
                    clock.sleep(processing)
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


if __name__ == "__main__":
    unittest.main()
