"""N1: preserve the fast path; a sampled time is not game input latency."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import pack_collector as pack
from tools.pack_simulation import _Sender, demo


class ObservationTests(unittest.TestCase):
    def test_score_change_before_expected_slot(self):
        game = _Sender("plain")
        game.slot = 0
        poll = game.poll
        early = poll().image.copy()
        early.paste("white", (16, 821, 310, 865))
        moves = []

        def delayed():
            sample = poll()
            if len(game.keys) == 1:
                elapsed = round((sample.at - game.sent_at) * 1000)
                if elapsed < 100:
                    return replace(sample, image=early)
                moves.append(elapsed)
            return sample

        game.poll = delayed
        monitor = pack.Monitor()
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            root = Path(tmp)
            demo.calibration(root)
            detector = pack.ReadyDetector(pack.cap.load_calibration(root/"calibration.json"), print)
            with pack.PackCatalog(root/"originals") as catalog:
                recorder = pack.PackRecorder(catalog)
                result = pack.collect(pack.GuardedFeed(game, detector, game), detector, recorder,
                                      game, monitor=monitor, clock=lambda: game.now, sleep=game.sleep)
                self.assertEqual((result, recorder.saved), ("boundary", 7))
        self.assertEqual(game.keys, ["RIGHT"]*3 + ["DOWN", "LEFT", "LEFT", "DOWN"])
        self.assertEqual(moves[0], 100)
        first, second = monitor.trace.history[:2]
        self.assertEqual((first["first_change_field"], first["first_change_ms"],
                          first["expected_ms"], first["capture_ms"], first["result"]),
                         ("best_score", 10, 400, 400, "saved"))
        self.assertTrue(first["expected_observation_skipped"])
        self.assertEqual(first["expected_observation_gap_ms"], 390)
        self.assertFalse(second["expected_observation_skipped"])
        self.assertEqual(second["expected_observation_gap_ms"], 0)
        stats = monitor.trace.report(game.now)
        self.assertEqual(stats["RIGHT"]["expected_with_skips"], 1)
        self.assertEqual(stats["DOWN"]["expected_with_skips"], 0)
