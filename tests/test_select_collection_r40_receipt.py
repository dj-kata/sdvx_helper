"""R40 adapter receipts: mocked Win API only, no actual key injection."""
import json
import unittest
from unittest.mock import patch

from tests import test_select_collection_route as route_tests
from tools import select_collection_route as route
from tools.select_collection_route import Halt


class ArrowReceipt(unittest.TestCase):
    def setUp(self):
        self.win = route_tests.WindowsKeyContract.fake()
        self.now = 30.0
        self.events = []

    def send(self, *args):
        self.events.append(args[1].data.ki.flags)
        self.now += .002
        return 1

    def sleep(self, delay):
        self.now += delay

    def run_tap(self, key="DOWN"):
        self.win.u.SendInput.side_effect = self.send
        with patch.object(route.time, "monotonic", side_effect=lambda: self.now), \
                patch.object(route.time, "perf_counter_ns", side_effect=lambda: round(self.now * 1e9)), \
                patch.object(route.time, "sleep", side_effect=self.sleep):
            return self.win.tap(key)

    def receipt(self):
        receipt = self.win.last_tap_receipt
        # Local telemetry is intentionally serializable without custom types.
        self.assertEqual(json.loads(json.dumps(receipt, allow_nan=False)), receipt)
        return receipt

    def test_press_release_hold(self):
        self.assertIsNone(self.run_tap())
        r = self.receipt()
        self.assertEqual((r["key"], r["status"], r["error"], r["reason"]),
                         ("DOWN", "completed", None, None))
        self.assertEqual(self.events, [9, 11])
        self.assertTrue(r["press"]["attempted"])
        self.assertEqual(r["press"]["status"], "accepted")
        self.assertEqual([x["status"] for x in r["release_attempts"]], ["accepted"])
        # Hold includes elapsed time until acknowledged release, not merely
        # the requested sleep: here 12 ms hold+2 ms mocked release.
        self.assertAlmostEqual(r["hold_ms"], 14)
        self.assertLess(r["press"]["completed_ms"], r["release_attempts"][0]["at_ms"])

    def test_directional_hold_and_independent_high_resolution_duration(self):
        for key, requested in (("DOWN", 12), ("LEFT", 12), ("RIGHT", 12)):
            with self.subTest(key=key):
                self.win.u.SendInput.reset_mock()
                elapsed = requested * 1_000_000 + 823_417
                base = 10**17
                with patch.object(route.time, "sleep") as sleep, \
                        patch.object(route.time, "monotonic", return_value=30.), \
                        patch.object(route.time, "perf_counter_ns", side_effect=[base, base+elapsed]):
                    self.win.tap(key)
                sleep.assert_called_once_with(requested / 1000)
                receipt = self.receipt()
                self.assertEqual(receipt["requested_hold_ms"], requested)
                self.assertEqual(receipt["hold_ns"], elapsed)
                self.assertEqual(receipt["hold_ms"], elapsed / 1_000_000)
                self.assertEqual([call.args[1].data.ki.flags
                                  for call in self.win.u.SendInput.call_args_list], [9, 11])
                self.assertEqual([call.args[1].data.ki.scan
                                  for call in self.win.u.SendInput.call_args_list], [route.ARROWS[key]]*2)

    def test_rejected_press_always_releases_no_retry(self):
        self.send = lambda *args: (self.events.append(args[1].data.ki.flags) or
                                   (0 if len(self.events) == 1 else 1))
        with self.assertRaisesRegex(Halt, "press rejected"):
            self.run_tap()
        r = self.receipt()
        self.assertEqual(self.events, [9, 11])
        self.assertEqual(r["status"], "stopped")
        self.assertEqual(r["press"]["status"], "rejected")
        self.assertEqual([x["status"] for x in r["release_attempts"]], ["accepted"])
        self.assertIsNone(r["hold_ms"])

    def test_release_only_retry_records_both_attempts(self):
        for key in route.ARROWS:
            with self.subTest(key=key):
                self.events.clear()
                self.win.u.SendInput.reset_mock()
                def send(*args):
                    self.events.append(args[1].data.ki.flags)
                    self.now += .002
                    return int(len(self.events) != 2)
                self.send = send
                self.run_tap(key)
                r = self.receipt()
                self.assertEqual(self.events, [9, 11, 11])
                self.assertEqual([call.args[1].data.ki.scan
                                  for call in self.win.u.SendInput.call_args_list], [route.ARROWS[key]]*3)
                self.assertEqual([x["status"] for x in r["release_attempts"]],
                                 ["rejected", "accepted"])
                self.assertEqual(r["requested_hold_ms"], 12)
                self.assertAlmostEqual(r["hold_ms"], 16)
                self.assertEqual(r["status"], "completed")

    def test_two_rejected_releases_stop_with_unknown_hold(self):
        for key in route.ARROWS:
            with self.subTest(key=key):
                self.events.clear()
                self.win.u.SendInput.reset_mock()
                def send(*args):
                    self.events.append(args[1].data.ki.flags)
                    return int(len(self.events) == 1)
                self.send = send
                with self.assertRaisesRegex(Halt, "key release failed"):
                    self.run_tap(key)
                r = self.receipt()
                self.assertEqual(self.events, [9, 11, 11])
                self.assertEqual([call.args[1].data.ki.scan
                                  for call in self.win.u.SendInput.call_args_list], [route.ARROWS[key]]*3)
                self.assertEqual([x["status"] for x in r["release_attempts"]],
                                 ["rejected", "rejected"])
                self.assertEqual(r["requested_hold_ms"], 12)
                self.assertEqual(r["status"], "stopped")
                self.assertIsNone(r["hold_ms"])

    def test_interrupted_press_outcome_unknown_release_attested(self):
        def send(*args):
            self.events.append(args[1].data.ki.flags)
            if len(self.events) == 1:
                raise KeyboardInterrupt()
            return 1
        self.send = send
        with self.assertRaises(KeyboardInterrupt):
            self.run_tap()
        r = self.receipt()
        self.assertEqual(self.events, [9, 11])
        self.assertEqual(r["press"]["status"], "unknown")
        self.assertEqual(r["press"]["error"], "KeyboardInterrupt")
        self.assertEqual(r["release_attempts"][0]["status"], "accepted")
        self.assertIsNone(r["hold_ms"])

    def test_interrupted_release_only_retry_stops(self):
        def send(*args):
            self.events.append(args[1].data.ki.flags)
            self.now += .002
            if len(self.events) == 2:
                raise KeyboardInterrupt()
            return 1
        self.send = send
        with self.assertRaises(KeyboardInterrupt):
            self.run_tap()
        r = self.receipt()
        self.assertEqual(self.events, [9, 11, 11])
        self.assertEqual([x["status"] for x in r["release_attempts"]],
                         ["unknown", "accepted"])
        self.assertEqual(r["release_attempts"][0]["error"], "KeyboardInterrupt")
        self.assertEqual(r["status"], "stopped")
        self.assertAlmostEqual(r["hold_ms"], 16)

    def test_interrupted_hold_releases_measures_elapsed_not_requested(self):
        def sleep(_delay):
            self.now += .011
            raise KeyboardInterrupt()
        self.sleep = sleep
        with self.assertRaises(KeyboardInterrupt):
            self.run_tap("LEFT")
        r = self.receipt()
        self.assertEqual(self.events, [9, 11])
        self.assertEqual(r["status"], "stopped")
        self.assertAlmostEqual(r["hold_ms"], 13)

    def test_preflight_guard_resets_receipt_and_no_api_call(self):
        self.run_tap()
        old = self.receipt()
        self.win.pressed = lambda key: key == self.win.F8
        self.events.clear()
        with self.assertRaisesRegex(Halt, "release F8"):
            self.run_tap("RIGHT")
        r = self.receipt()
        self.assertEqual(old["status"], "completed")
        self.assertEqual(r["key"], "RIGHT")
        self.assertEqual(r["press"]["status"], "not_attempted")
        self.assertFalse(r["press"]["attempted"])
        self.assertEqual(r["release_attempts"], [])
        self.assertIsNone(r["hold_ms"])
        self.assertIn("release F8", r["reason"])
        self.assertEqual(self.events, [])

    def test_focus_loss_after_release_records_observed_api_outcome(self):
        def send(*args):
            self.events.append(args[1].data.ki.flags)
            if len(self.events) == 2:
                self.win.foreground.return_value = (19, 20)
            return 1
        self.send = send
        with self.assertRaisesRegex(Halt, "lost focus"):
            self.run_tap()
        r = self.receipt()
        self.assertEqual(self.events, [9, 11])
        self.assertEqual(r["press"]["status"], "accepted")
        self.assertEqual(r["release_attempts"][0]["status"], "accepted")
        self.assertEqual(r["status"], "stopped")
        self.assertAlmostEqual(r["hold_ms"], 12)


if __name__ == "__main__":
    unittest.main()
