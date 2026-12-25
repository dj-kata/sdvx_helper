"""R21: sender publication proof, separate from periodic texture readback.

All receivers, clocks, GL, game windows and input events are simulated.
Public synthetic images only. No real Windows/Qt/game/Portal operations.
"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt
from tests.test_select_collection_integration import FakeClock, Source, Keys


class ReceiverEvidence(unittest.TestCase):
    def _receive(self, events):
        """Actual receiver loop with mocked readback, per-event clock/status."""
        with patch.dict(sys.modules, {"src.logger": MagicMock()}):
            from src import spout_capture as sp
        capture = sp.SpoutCapture()
        capture._surface = MagicMock()
        capture._sender_name = "test"
        clock = SimpleNamespace(now=0.)
        clock.monotonic = lambda: clock.now
        rgba = np.full((2, 3, 4), 12, dtype=np.uint8)
        gl = MagicMock()
        gl.glGenTextures.side_effect = lambda _n, p: setattr(p._obj, "value", 1)
        module = MagicMock()
        rx = module.SpoutReceiver.return_value.__enter__.return_value
        index = [-1]
        snapshots = []

        def snapshot():
            legacy = capture.latest_sample()
            sample = capture.latest_sample_evidence()
            self.assertEqual(len(legacy), 3)
            self.assertIs(legacy[0], sample[0])
            self.assertIs(capture.get_latest_frame(), sample[0])
            self.assertEqual(legacy[1:], sample[1:3])
            self.assertIsInstance(sample[3], bool)
            self.assertEqual(capture.is_connected, sample[4])
            snapshots.append(sample)

        def event():
            return events[index[0]]

        def receive(*_args):
            # Capture previous state even when _receive skips waitFrameSync
            # during allocation/disconnect.
            if index[0] >= 0:
                snapshot()
            index[0] += 1
            if index[0] == len(events):
                capture._stop_event.set()
                return False
            clock.now += event().get("dt", .16)
            return event().get("received", True)

        rx.receiveTexture.side_effect = receive
        rx.isConnected.side_effect = lambda: event().get("connected", True) if index[0] < len(events) else False
        rx.getSenderWidth.return_value = rgba.shape[1]
        rx.getSenderHeight.return_value = rgba.shape[0]
        rx.isUpdated.side_effect = lambda: event().get("updated", False) if index[0] < len(events) else False
        rx.isFrameNew.side_effect = lambda: event().get("new", True) if index[0] < len(events) else False
        rx.getSenderList.return_value = []
        fake_np = SimpleNamespace(empty=lambda *a, **kw: rgba.copy(), uint8=np.uint8,
                                  ascontiguousarray=np.ascontiguousarray)
        with patch.dict(sys.modules, {"SpoutGL": module, "PySide6.QtGui": MagicMock()}), \
                patch.object(sp, "np", fake_np), patch.object(sp, "time", clock), \
                patch.object(sp.ctypes, "WinDLL", return_value=gl, create=True):
            capture._receive()
        return capture, snapshots

    def test_legacy_readback_contract_and_positive_evidence(self):
        capture, states = self._receive([
            {"new": True},   # initial allocation
            {"new": True},
            {"new": True},   # identical pixels, new publication
            {"new": False},  # genuine fallback readback
            {"new": False},  # again
            {"new": True},   # genuine notification resumes
        ])
        frames = [x for x in states if x[0] is not None]
        self.assertEqual([x[1][1] for x in frames], [1, 2, 3, 4, 5])
        self.assertEqual([x[3] for x in frames], [True, True, False, False, True])
        self.assertEqual(len({x[0].tobytes() for x in frames}), 1)
        self.assertEqual(len({x[2] for x in frames}), 5)
        self.assertTrue(capture.stop())
        self.assertIsNone(capture.latest_sample()[0])
        self.assertEqual(capture.latest_sample_evidence()[3:], (False, False))

    def test_no_periodic_read_means_same_publication_not_new_sequence(self):
        _, states = self._receive([
            {"dt": .03}, {"dt": .03}, {"new": False, "dt": .03},
            {"new": False, "dt": .03}, {"new": False, "dt": .16},
        ])
        frames = [x for x in states if x[0] is not None]
        self.assertEqual([x[1][1] for x in frames], [1, 1, 1, 2])
        self.assertEqual([x[3] for x in frames], [True, True, True, False])
        for state in frames[1:3]:
            self.assertIs(state[0], frames[0][0])
            self.assertEqual(state[2], frames[0][2])

    def test_failed_receive_resize_and_reconnect_invalidate_sender_proof(self):
        _, states = self._receive([
            {}, {}, {"received": False}, {"updated": True},
            {}, {"connected": False}, {}, {"new": False}, {"new": True},
        ])
        # Old pixels remain usable for legacy consumers on failed read or
        # texture allocation but cannot authorize automatic operations.
        self.assertEqual(states[1][1], states[2][1])
        self.assertIs(states[1][0], states[2][0])
        self.assertTrue(states[1][3])
        self.assertFalse(states[2][3])
        self.assertFalse(states[3][3])
        self.assertIsNone(states[5][0])
        self.assertEqual(states[5][3:], (False, False))
        self.assertEqual(states[6][1][0], 2)
        self.assertFalse(states[7][3])
        self.assertTrue(states[8][3])


def adapter(receiver, *, manual=False):
    # Same poll method as the production adapter, without creating a Qt app.
    out = app.SpoutSource.__new__(app.SpoutSource)
    out.rx, out.sender, out.cached, out.app = receiver, "mock", None, MagicMock()
    out.allow_fallback = manual
    return out


class SpoutPoll(unittest.TestCase):
    def test_cached_true_then_fallback_same_identity_and_new_true(self):
        image = np.zeros((2, 3, 3), np.uint8)
        rx = Mock()
        rx.latest_sample_evidence.return_value = image, (1, 7), 1., True, True
        source = adapter(rx)
        first = source.poll()
        self.assertIs(first, source.poll())
        self.assertTrue(first.sender_new)
        rx.latest_sample_evidence.return_value = image, (1, 7), 1., False, True
        self.assertIsNone(source.poll())
        self.assertEqual(source.poll_reason, "sender_new_unconfirmed")
        rx.latest_sample_evidence.return_value = image, (1, 8), 1.2, False, True
        self.assertIsNone(source.poll())
        rx.latest_sample_evidence.return_value = image, (1, 9), 1.3, True, True
        next_sample = source.poll()
        self.assertEqual((next_sample.sequence, next_sample.at, next_sample.sender_new),
                         (9, 1.3, True))
        self.assertEqual(next_sample.image.tobytes(), first.image.tobytes())

    def test_manual_fallback_and_legacy_receiver(self):
        image = np.zeros((2, 3, 3), np.uint8)
        old = SimpleNamespace(latest_sample=lambda: (image, (1, 1), 1.),
                              is_connected=True)
        auto, manual = adapter(old), adapter(old, manual=True)
        self.assertIsNone(auto.poll())
        self.assertEqual(auto.poll_reason, "sender_new_unconfirmed")
        self.assertEqual(manual.poll().image.size, (3, 2))
        self.assertIs(manual.poll().sender_new, False)


class Recorder:
    def __init__(self):
        self.saved = 0
        self.stop_reason = None

    def record(self, ob, **_kwargs):
        self.saved += 1
        return "saved", Path("synthetic")

    def finish(self, reason, **_kwargs):
        self.stop_reason = reason


class AutomaticGates(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(base)
        self.detector = cap.Detector(cap.load_calibration(base/"calibration.json"))
        self.clock = FakeClock()
        self.model = Source(self.clock)
        self.keys = Keys(self.model, self.clock)
        self.keys.arm = Mock(wraps=self.keys.arm)
        self.recorder = Recorder()
        self.logs = []
        self.n = 0
        self.previous_at = -1.
        self.arrays = {}
        self.evidence = lambda sample: (sample.generation, sample.sequence,
                                        sample.at, True, True)
        self.source = adapter(SimpleNamespace(latest_sample_evidence=self.next_sample))

    def next_sample(self):
        sample = self.model.poll()
        if self.previous_at == self.clock.now:
            self.n += 1
        else:
            self.previous_at, self.n = self.clock.now, 1
        key = self.model.song, self.model.slot
        if key not in self.arrays:
            self.arrays[key] = np.asarray(sample.image).copy()
        generation, seq, at, new, connected = self.evidence(sample)
        return self.arrays[key], (generation, seq), at, new, connected

    def run_auto(self, count=2):
        return app.run_auto(self.source, self.detector, self.recorder, self.keys,
                            mode="down", count=count, clock=self.clock,
                            sleep=self.clock.sleep, log=self.logs.append)

    def stop_at(self, seconds):
        pressed = self.keys.pressed
        self.keys.pressed = lambda key: (self.clock.now > seconds
                                         if key == self.keys.F9 else pressed(key))

    def test_fallback_only_never_ready_arms_saves_or_sends(self):
        self.evidence = lambda s: (s.generation, s.sequence, s.at, False, True)
        self.stop_at(2.5)
        with self.assertRaisesRegex(Halt, "F9"):
            self.run_auto()
        self.keys.arm.assert_not_called()
        self.assertFalse(any("[READY]" in log for log in self.logs))
        self.assertTrue(any("新規フレーム通知" in log for log in self.logs))
        self.assertEqual((self.recorder.saved, self.keys.taps), (0, []))

    def test_freeze_after_save_fallback_cannot_authorize_key(self):
        self.evidence = lambda s: (s.generation, s.sequence, s.at,
                                   not self.recorder.saved, True)
        with self.assertRaisesRegex(Halt, "notification unavailable"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_interleaved_readbacks_and_identical_new_pixels_can_complete(self):
        self.evidence = lambda s: (s.generation, s.sequence, s.at,
                                   s.sequence % 2 == 0, True)
        self.assertEqual(self.run_auto(), 0)
        self.assertEqual((self.recorder.saved, self.keys.taps), (2, ["DOWN"]))
        self.assertEqual(self.recorder.stop_reason, "count_limit")

    def test_pending_first_latest_sample_unconfirmed_even_same_token(self):
        self.evidence = lambda s: (s.generation, s.sequence, s.at,
                                   not (self.recorder.saved and self.n >= 2), True)
        with self.assertRaisesRegex(Halt, "unconfirmed.*before arrow"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_pending_second_latest_sample_unconfirmed_new_readback_token(self):
        self.evidence = lambda s: (s.generation, s.sequence + (1 if self.n >= 3 else 0),
                                   s.at, not (self.recorder.saved and self.n >= 3), True)
        with self.assertRaisesRegex(Halt, "unconfirmed.*final verification"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_automatic_driver_rejects_fallback_even_if_adapter_allows_manual_reads(self):
        # The strict SpoutSource default is only the first barrier. Even a
        # mistakenly supplied manual adapter returning Sample(sender_new=False)
        # must fail the final automatic gate.
        self.source.allow_fallback = True
        self.evidence = lambda s: (s.generation, s.sequence + (1 if self.n >= 3 else 0),
                                   s.at, not (self.recorder.saved and self.n >= 3), True)
        with self.assertRaisesRegex(Halt, "unconfirmed.*final verification"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_reconnect_fallback_during_explicit_start(self):
        self.evidence = lambda s: (2 if self.clock.now >= 1.0 else 1,
                                   s.sequence, s.at, self.clock.now < 1.0, True)
        with self.assertRaisesRegex(Halt, "generation changed"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (0, []))

    def test_reconnect_with_only_fallback_after_save(self):
        self.evidence = lambda s: (2 if self.recorder.saved else 1, s.sequence,
                                   s.at, not self.recorder.saved, True)
        with self.assertRaisesRegex(Halt, "generation changed"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_f9_while_waiting_on_unconfirmed_sender_after_save(self):
        self.evidence = lambda s: (1, s.sequence, s.at, not self.recorder.saved, True)
        pressed = self.keys.pressed
        self.keys.pressed = lambda key: (bool(self.recorder.saved)
                                         if key == self.keys.F9 else pressed(key))
        with self.assertRaisesRegex(Halt, "F9"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_focus_loss_while_waiting_on_unconfirmed_sender_after_save(self):
        self.evidence = lambda s: (1, s.sequence, s.at, not self.recorder.saved, True)
        check = self.keys.check

        def focus_check():
            check()
            if self.recorder.saved:
                raise Halt("focus lost")

        self.keys.check = focus_check
        with self.assertRaisesRegex(Halt, "focus lost"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_folder_candidate_from_fallback_never_confirms_boundary(self):
        self.model.song = 1
        self.evidence = lambda s: (1, s.sequence, s.at, not self.keys.taps, True)
        with self.assertRaisesRegex(Halt, "notification unavailable"):
            self.run_auto(count=2)
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, ["DOWN"]))
        self.assertNotEqual(self.recorder.stop_reason, "folder_boundary")

    def test_real_new_sender_folder_candidate_can_confirm_boundary(self):
        self.model.song = 1
        self.assertEqual(self.run_auto(count=2), 0)
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, ["DOWN"]))
        self.assertEqual(self.recorder.stop_reason, "folder_boundary")

    def test_same_verified_token_cannot_advance_post_save_window(self):
        last = [0, 0.]
        def evidence(s):
            if not self.recorder.saved:
                last[:] = [s.sequence, s.at]
            return 1, last[0], last[1], True, True
        self.evidence = evidence
        with self.assertRaisesRegex(Halt, "stalled"):
            self.run_auto()
        self.assertEqual((self.recorder.saved, self.keys.taps), (1, []))

    def test_manual_mode_explicitly_accepts_rereads_without_automatic_keys(self):
        self.source.allow_fallback = True
        self.evidence = lambda s: (1, s.sequence, s.at, False, True)
        self.assertEqual(app.run_manual(self.source, self.detector, self.recorder,
                                        once=True, clock=self.clock, sleep=self.clock.sleep,
                                        stop=lambda: self.clock.now > 3., log=self.logs.append), 0)
        self.assertEqual(self.recorder.saved, 1)
        self.assertEqual(self.recorder.stop_reason, "manual_once")
        self.assertFalse(self.keys.taps)


if __name__ == "__main__":
    unittest.main()
