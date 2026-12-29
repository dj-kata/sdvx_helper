"""Synthetic publications and virtual input only. No assumptions about game events."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests import test_select_collection_continuous_driver as live
from tests import test_select_collection_r40_receipt as receipts
from tests.select_collection_test_support import FakeClock, Keys
from tests.select_collection_test_support import neighbor
from tests.test_select_collection_r47 import chart
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Win, Halt


class Controller(unittest.TestCase):
    def test_shared_reservation_closes_both_handles(self):
        win = Win.__new__(Win)
        win.c = Mock()
        win.k = Mock()
        win.k.CreateMutexW.side_effect = [9, 12]
        win.c.get_last_error.side_effect = [0, 183]
        with win.exclusive():
            with self.assertRaisesRegex(Halt, "already running"), win.exclusive():
                self.fail("duplicate live controller")
        self.assertEqual([c.args for c in win.k.CloseHandle.call_args_list], [(12,), (9,)])

    def test_absolute_receipts(self):
        adapter = receipts.ArrowReceipt()
        adapter.setUp()
        adapter.run_tap()
        event = adapter.receipt()
        self.assertEqual(event["press"]["at"], 30)
        self.assertAlmostEqual(event["release_attempts"][0]["at"]-event["press"]["completed_at"], .012)
        self.assertAlmostEqual(event["release_attempts"][0]["completed_at"], adapter.now)


class Movements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector
        a, b, c = [chart(min(i, 1), 0, seed) for i, seed in enumerate((122, 685, 931))]
        cls.images = [neighbor(neighbor(a, b, 174), c, 348), neighbor(neighbor(b, a, -174), c, 174),
                      neighbor(c, b, -174)]

    def drive(self, plan=None, *, passive=False, interrupt=False, cost=.15, change=None):
        clock = FakeClock()
        mode = "down" if plan else "all"
        images = self.images
        logs = []

        class Camera:
            song = slot = n = 0

            def poll(self):
                if plan:
                    image = images[plan[min(self.n, len(plan)-1)] if self.song else 0]
                else:
                    dx = int(200*clock())
                    with patch.object(live, "phases", return_value=(dx, 0, dx)):
                        slot = 2 if self.slot and change == "slot" else self.slot
                        image = live.picture(0, slot, 0, different_title=change == "song" and self.slot)
                    other = images[2 if self.slot and change == "row" else 1]
                    image = neighbor(image, other, 174)
                    if self.slot and not self.n:
                        image.paste("black", cap.BOXES["levels"])
                    elif self.slot and self.n >= 2 and change == "occluded":
                        image.paste("black", cap.BOXES["jacket"])
                    elif self.slot and self.n == 1 and change in ("jacket", "difficulty"):
                        x, y, *_ = cap.BOXES[change]
                        xy = x+42, y+35
                        r, g, b = image.getpixel(xy)
                        image.putpixel(xy, (r ^ 1, g, b))
                if self.song or self.slot:
                    self.n += 1
                return app.Sample(image, 1, round(clock()*1000), clock(), True)

        camera = Camera()

        class Detector:
            def observe(self, image):
                ob = detector.observe(image)
                if camera.slot and camera.n == 1:
                    clock.sleep(cost)
                return ob

        class Sink(Keys):
            _check_target = Keys.check

            def pressed(self, key):
                if key == self.F9:
                    return clock() > 10 or interrupt and camera.n >= 1
                return .25 <= clock() < .40

            def tap(self, key):
                super().tap(key)
                clock.sleep(.17)

        def log(line):
            logs.append(line)
            if line.startswith("[PASSIVE]"):
                camera.song = 1

        detector = self.detector
        keys = Sink(camera, clock)
        root = Path(self.enterContext(TemporaryDirectory())) / "test"
        with cap.Catalog(root) as catalog:
            rec = app.Recorder(catalog, mode, "mock", log=log)
            try:
                app.run_auto(camera, Detector(), rec, keys, mode=mode, count=2, clock=clock,
                             sleep=clock.sleep, log=log, observe_down=passive, diagnose_one=not passive)
            except Halt:
                pass
            reason = catalog.progress["stop_reason"]
        with cap.Catalog(root) as again:
            self.assertEqual(len(again.paths), rec.saved)
        self.assertEqual(keys.taps, [] if passive else ["DOWN" if plan else "RIGHT"], reason)
        self.ops = [json.loads(s[5:]) for s in logs if s.startswith("[OP] ")]
        events = [json.loads(s[7:]) for s in logs if s.startswith("[MOVE] ")]
        self.assertEqual(len({e["run_id"] for e in events+self.ops}), 1, reason)
        self.source, self.frames, self.end = events[0], events[1:-1], events[-1]
        self.assertEqual(self.end["event"], "end")
        return rec.saved, reason

    def test_one_row_after_echo(self):
        self.assertEqual(self.drive([0, 1])[0], 2)
        self.assertEqual(self.frames[0]["status"], "source_echo")
        self.assertEqual(self.ops[-1]["row_outcome"], "verified_one_row")

    def test_intermediate_and_direct_skip(self):
        for plan in ([1, 2], [2]):
            with self.subTest(plan=plan):
                self.assertEqual(self.drive(plan)[0], 1)
                self.assertEqual(self.end["skip"]["skip_above"], "match")
                self.assertEqual(self.ops[-1]["row_outcome"],
                                 "verified_skip" if plan == [2] else "suspected_skip")
                self.assertTrue(all(self.source[k] for k in ("selected", "below", "two_below")))
                pair, = [f for f in self.frames if f["sequence"] == self.end["skip"]["skip_frame"]]
                rows = pair["rows"]
                self.assertEqual([rows[k]["result"] for k in ("selected", "expected", "two_below",
                                                              "skip_above")],
                                 ["contradiction", "contradiction", "match", "match"])

    def test_interrupt_preserves_veto(self):
        self.assertEqual(self.drive([2], interrupt=True), (1, "F9 stop"))
        self.assertTrue(self.end["skip"])

    def test_passive_observes_without_request(self):
        self.assertEqual(self.drive([0, 1], passive=True), (1, "passive_observation_complete"))
        self.assertFalse(self.ops)
        self.assertTrue(self.end["first_valid"])
        self.assertEqual(self.drive([1, 2], passive=True), (1, "passive suspected skip"))
        self.assertFalse(self.ops)
        self.assertTrue(self.end["skip"])

    def test_unreadable_processing_counts_towards_poll_period(self):
        self.assertEqual(self.drive(), (2, "single_operation_complete"))
        self.assertEqual(self.frames[0]["status"], "unreadable")
        self.assertEqual(self.end["first_valid"]["ms"], 370)
        self.assertTrue(self.end["comparison"]["bridge"])
        self.assertGreater(self.end["settled_ms"], 400)

    def test_late_moving_arrival_fails_closed(self):
        self.assertEqual(self.drive(cost=.21)[0], 1)
        self.assertEqual(self.end["first_valid"]["ms"], 430)
        self.assertEqual(self.end["link"], "arrival_expired")
        self.assertFalse(self.end["comparison"]["bridge"])

    def test_changed_neighbor_and_different_song(self):
        self.assertIn("contradiction", self.drive(change="row")[1])
        self.assertEqual(self.drive(change="song")[0], 1)

    def test_wrong_slot_or_obstruction_cannot_save(self):
        for change in ("slot", "occluded"):
            with self.subTest(change=change):
                self.assertEqual(self.drive(change=change)[0], 1)

    def test_no_repin_on_small_difference(self):
        for region in ("jacket", "difficulty"):
            with self.subTest(region=region):
                self.assertEqual(self.drive(change=region)[0], 1)
                last = self.frames[-1]
                self.assertTrue(last["rejected"])
                self.assertGreater(last["at"], last["pin"]["at"])
                self.assertEqual(last["pin"]["slot"], 1)
                self.assertEqual(last["changes"][region],
                                 dict(box=[42, 35, 43, 36], changed=1, maximum=1))
