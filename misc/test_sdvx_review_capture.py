from types import SimpleNamespace as NS
import unittest

from src.developer_api_state import DeveloperApiState


class Sink:
    def __init__(self):
        self.events = []

    def play_generation(self):
        return 1

    def submit(self, topic, event, **kwargs):
        self.events.append(event)
        return True

    def last(self, topic):
        return next(e for e in reversed(self.events) if e["type"] == topic)


def tick(state, mode, t, token=None, sampled=None):
    fresh = state.frame(True, token, sampled_at=t if sampled is None else sampled, now=t)
    state.transition(mode, now=t)
    return fresh


class CaptureTests(unittest.TestCase):
    def test_spout_disconnected_boolean(self):
        from src.spout_capture import SpoutCapture
        capture = SpoutCapture()
        self.assertIs(capture.is_connected, False)

    def test_spout_screenshot_on_and_off(self):
        from src.obs_websocket_manager import OBSWebSocketManager
        from src.spout_capture import SpoutCapture

        # Exercise the real consumer and producer. Do not mock latest_sample.
        capture = SpoutCapture()
        manager = NS(spout_capture=capture, is_spout_capture=lambda: True)
        OBSWebSocketManager.screenshot(manager)
        self.assertIsNone(manager.screen)
        OBSWebSocketManager.screenshot(manager, track_sample=True)
        self.assertIsNone(manager.screen)
        self.assertEqual((manager.screen, manager.capture_sample, manager.capture_sample_at),
                         capture.latest_sample())

    def simulate_stalled_selection(self):
        sink = Sink()
        state = DeveloperApiState(sink)
        for t in (0, 1.1, 1.2, 2.1, 2.2):
            tick(state, "select", t, (1, 1), 0)
            # A cached image may still be passed to the existing selection reader.
            state.selection("OLD", NS(name="exhaust"), 16)
        return state, sink

    def test_timeout_does_not_republish_cached_selection(self):
        state, sink = self.simulate_stalled_selection()
        self.assertFalse(state.capture_ready)
        titles = [(e["data"]["music"] or {}).get("title")
                  for e in sink.events if e["type"] == "select"]
        self.assertEqual(titles, ["OLD", None])

    def test_long_gap_drops_old_chart(self):
        state, sink = self.simulate_stalled_selection()
        tick(state, "play", 4, (1, 2))
        self.assertTrue(sink.last("play")["data"]["active"])
        self.assertIsNone(sink.last("play")["data"]["music"])

    def test_delayed_new_token_already_past_frame_timeout(self):
        sink = Sink()
        state = DeveloperApiState(sink)
        tick(state, "play", 0, (1, 1))
        tick(state, "play", 1.3, (1, 2), .1)
        self.assertFalse(state.capture_ready)
        self.assertFalse(sink.last("play")["data"]["valid"])
        self.assertIsNone(sink.last("play")["data"]["observed_at_ms"])


    def test_spout_real_class_frame_disconnect_and_reconnect(self):
        import numpy as np
        from src.obs_websocket_manager import OBSWebSocketManager
        from src.spout_capture import SpoutCapture

        capture = SpoutCapture()
        manager = NS(spout_capture=capture, is_spout_capture=lambda: True)
        for generation in (1, 2):
            frame = np.full((2, 3, 3), generation * 23, dtype=np.uint8)
            sampled_at = generation + .01
            with capture._lock:
                capture._generation = generation
                capture._sequence = 1
                capture._latest_frame = frame
                capture._sample_at = sampled_at
                capture._connected = True
            self.assertIs(capture.is_connected, True)
            OBSWebSocketManager.screenshot(manager)
            off = manager.screen
            OBSWebSocketManager.screenshot(manager, track_sample=True)
            self.assertEqual((off.mode, off.size, off.tobytes()),
                             ("RGB", (3, 2), manager.screen.tobytes()))
            self.assertEqual(manager.screen.tobytes(), frame.tobytes())
            self.assertEqual((manager.capture_sample, manager.capture_sample_at),
                             ((generation, 1), sampled_at))
            self.assertIs(capture.latest_sample()[0], frame)
            self.assertTrue(capture.stop())
            self.assertIs(capture.is_connected, False)
            for tracking in (False, True):
                OBSWebSocketManager.screenshot(manager, track_sample=tracking)
                self.assertIsNone(manager.screen)

    def test_both_token_paths_share_strict_timeout(self):
        for reused in (False, True):
            for age in (.999, 1., 1.001):
                with self.subTest(reused=reused, age=age):
                    state = DeveloperApiState(Sink())
                    if reused:
                        tick(state, "select", 0, (1, 1), 0)
                    fresh = tick(state, "select", age, (1, 1), 0)
                    self.assertEqual(state.capture_ready, age < 1)
                    self.assertEqual(fresh, not reused and age < 1)

    def test_source_switch_while_disconnected_retires_previous_chart(self):
        sink = Sink()
        state = DeveloperApiState(sink)
        tick(state, "select", 0, (1, 1))
        state.selection("OLD", NS(name="exhaust"), 16)
        state.frame(False, (2, 0), now=.1)
        tick(state, "play", .2, (2, 1))
        self.assertIsNone(sink.last("play")["data"]["music"])

    def test_wrong_mode_and_invalid_selection_do_not_replace_candidate(self):
        sink = Sink()
        state = DeveloperApiState(sink)
        tick(state, "select", 0)
        state.selection("OK", NS(name="exhaust"), 16)
        state.selection("WRONG", NS(name="exhaust"), 17, source="detect")
        state.selection("BAD", NS(name="unknown"), 18)
        tick(state, "play", .1)
        self.assertEqual(sink.last("play")["data"]["music"]["title"], "OK")
