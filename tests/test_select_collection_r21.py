"""R21: sender publication proof, separate from periodic texture readback.

All receivers, clocks, GL, game windows and input events are simulated.
Public synthetic images only. No real Windows/Qt/game/Portal operations.
"""
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from tools import select_collection as app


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
