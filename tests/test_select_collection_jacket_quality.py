"""Virtual receiver and timing tests with scripted score results."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np

from tests.select_collection_test_support import generated_calibration
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, Sample, run_auto
from tools.select_collection_route import Halt
from tools.select_collection_simulate import Simulation, frame


class Scores(unittest.TestCase):
    def test_periodic_axes_and_zero_energy(self):
        # Numerical signals only. No captured pixels or reference scores.
        y, x = np.indices((286, 320))
        for dx, dy in ((False, False), (True, False), (False, True), (True, True)):
            # Absolute differences double the signal frequencies.
            signal = 128 + dx * 25 * np.cos(2 * np.pi * 58 * x / 319)
            signal += dy * 25 * np.cos(2 * np.pi * 52 * y / 285)
            jacket = Mock()
            jacket.crop.return_value.convert.return_value = signal.astype(np.uint8)
            sx, sy = cap.quality_scores(jacket)
            jacket.crop.assert_called_once_with((32, 33, 352, 319))
            for enabled, score in ((dx, sx), (dy, sy)):
                if enabled:
                    self.assertGreater(score, 0.3)
                else:
                    self.assertEqual(score, 0.0)
            self.assertEqual(cap.JacketQuality(sx, sy, 0).low, dx and dy)

    def test_threshold(self):
        self.assertTrue(cap.JacketQuality(0.15, 0.15, 0).low)
        for pair in ((0.149999, 0.3), (0.3, 0.149999)):
            self.assertFalse(cap.JacketQuality(*pair, 0).low)


class Sequence(Simulation):
    """Override the first arrow's publications without changing the game clock."""

    def __init__(self, recovery=1001, gap_until=0, failure=None):
        super().__init__()
        self.recovery, self.gap_until, self.failure = recovery, gap_until, failure
        self.low = frame(1)
        self.low.putpixel(cap.BOXES["jacket"][:2], (1, 2, 3))
        self.low.paste("red", cap.BOXES["title"])
        self.low.paste("red", cap.BOXES["title_right"])
        self.low.paste("red", cap.BOXES["difficulty"])
        self.low.putpixel(cap.BOXES["levels"][:2], (1, 2, 3))
        self.wrong = frame(1, 1)
        self.folder = frame(folder=True)

    def tap(self, key):
        super().tap(key)
        self.origin = self.now

    def check(self):
        super().check()
        if (
            self.keys
            and self.failure in ("F9 stop", "game lost focus")
            and self.now - self.origin > 0.45
        ):
            raise Halt(self.failure)

    def poll(self):
        sample = super().poll()
        if len(self.keys) != 1:
            return sample
        ms = round(1000 * (sample.at - self.origin))
        if ms >= 450:
            if self.failure == "disconnect":
                return None
            if self.failure == "folder":
                return Sample(self.folder, 1, sample.sequence, sample.at, True)
            if self.failure == "wrong":
                return Sample(self.wrong, 1, sample.sequence, sample.at, True)
        if ms >= 890 and ms < self.gap_until:
            return self.cached
        if ms < self.recovery:
            sample = Sample(self.low, 1, sample.sequence, sample.at, True)
        self.cached = sample
        return sample


class QualityWait(unittest.TestCase):
    def setUp(self):
        # Score doubles exercise wait logic independently of real-image validation.
        self.scores = self.enterContext(
            patch.object(
                cap,
                "quality_scores",
                side_effect=lambda jacket: (
                    (0.3, 0.3) if jacket.getpixel((0, 0)) == (1, 2, 3) else (0.0, 0.0)
                ),
            )
        )

    def test_399_not_evaluated(self):
        game = Simulation()
        poll = game.poll

        def read():
            s = poll()
            at = {0.55: 0.549, 0.555: 0.55}.get(game.now, game.now)
            return Sample(s.image, 1, round(game.now * 1000), at, True)

        game.poll = read
        self.drive(game, count=1)
        self.assertEqual(game.now, 0.555)
        self.assertEqual(self.scores.call_count, 1)

    def drive(self, game, mode="down", count=2, root=None):
        root = root or Path(self.enterContext(TemporaryDirectory()))
        self.logs = []
        self.root = root
        with cap.Catalog(root) as cat:
            self.paths = cat.paths
            recorder = Recorder(cat, mode, "spout", log=self.logs.append)
            run_auto(
                game,
                cap.Detector(generated_calibration()),
                recorder,
                game,
                mode=mode,
                count=count,
                clock=lambda: game.now,
                sleep=game.sleep,
                log=self.logs.append,
            )
        stats = json.loads((root / cap.PROGRESS).read_text())["metrics"]
        self.assertEqual(stats, json.loads(self.logs[-1].removeprefix("[SUMMARY] ")))
        return stats

    def test_recovery_originals_through_900(self):
        for ms in (400, 520, 800, 860, 900):
            game = Sequence(recovery=ms)
            self.scores.reset_mock()
            stats = self.drive(game)
            skipped = (ms - 400) // 10
            self.assertEqual(self.scores.call_count, 2 + skipped)
            self.assertEqual(stats["quality_retries"], int(ms > 400))
            self.assertEqual(stats["quality_skipped_frames"], skipped)
            self.assertEqual(stats["low_quality_accepted"], 0)
            self.assertFalse(any(s.startswith(("[WARN]", "[LOW_QUALITY]")) for s in self.logs))
            self.assertEqual(self.progress()["low_quality_captures"], [])
            self.assertEqual(cap.read_parts(self.paths[1]), cap.crops(frame(1)))
            source = json.loads((self.paths[1] / "meta.json").read_text())["source"]
            self.assertEqual((source["quality_ms"], source["elapsed_ms"]), (400, ms))
            self.assertEqual(game.keys, ["DOWN"])

    def test_limit_and_missing_publications(self):
        for gap, elapsed, skips in ((0, 900, 50), (950, 950, 49)):
            game = Sequence(gap_until=gap)
            stats = self.drive(game, count=3)
            self.assertEqual((stats["songs"], stats["saved"], stats["duplicates"]), (2, 2, 0))
            self.assertEqual((stats["quality_retries"], stats["low_quality_accepted"]), (1, 1))
            self.assertEqual(stats["quality_skipped_frames"], skips)
            self.assertEqual(game.keys, ["DOWN", "DOWN"])
            self.assertEqual(stats["reason"], "folder_boundary")
            self.assertEqual(cap.read_parts(self.paths[1]), cap.crops(game.low))
            meta = json.loads((self.paths[1] / "meta.json").read_text())
            self.assertFalse(meta["source"]["forced"])
            self.assertEqual(meta["stability"], "input_wait")
            (warning,) = [s for s in self.logs if s.startswith("[WARN]")]
            for token in ("song=2", "slot=1", f"frame_ms={elapsed}", "sx=", "sy=", self.paths[1].name):
                self.assertIn(token, warning)
            captures = [s for s in self.logs if s.startswith("[CAPTURE]")]
            self.assertEqual(len(captures), 2)
            self.assertIn(f"quality_skipped={skips} low_quality_accepted=1", captures[-1])

            (entry,) = self.progress()["low_quality_captures"]
            self.assertEqual(
                entry,
                dict(
                    song=2,
                    slot=1,
                    difficulty=meta["observed_slot"],
                    level=meta["observed_levels"][0],
                    observed_levels=meta["observed_levels"],
                    path=self.paths[1].name,
                    frame_ms=elapsed,
                    sx=0.3,
                    sy=0.3,
                    quality_skipped=skips,
                ),
            )
            self.assertTrue(self.logs[-3].startswith("[LOW_QUALITY] 1 "))
            for field in (
                "song",
                "slot",
                "difficulty",
                "level",
                "path",
                "frame_ms",
                "sx",
                "sy",
                "quality_skipped",
            ):
                self.assertIn(f"{field}={entry[field]}", self.logs[-2])

    def progress(self):
        return json.loads((self.root / cap.PROGRESS).read_text())

    def test_new_low_saves_only_across_restart(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / cap.PROGRESS).write_text('{"schema":1}')
        self.scores.side_effect = None
        self.scores.return_value = (0.25, 0.35)
        stats = self.drive(Simulation(slot=1), "all", 1, root)
        rows = self.progress()["low_quality_captures"]
        self.assertEqual((stats["low_quality_accepted"], stats["crossings"]), (4, 1))
        self.assertEqual([r["slot"] for r in rows], [2, 1, 3, 4])
        self.assertEqual([r["path"] for r in rows], [p.name for p in self.paths])
        self.assertTrue(self.logs[-6].startswith("[LOW_QUALITY] 4 "))
        stats = self.drive(Simulation(), "down", 2, root)
        self.assertEqual((stats["duplicates"], stats["low_quality_accepted"]), (1, 1))
        history = self.progress()["low_quality_captures"]
        self.assertEqual(history[:-1], rows)
        self.assertEqual(history[-1]["song"], 2)
        self.assertTrue(self.logs[-3].startswith("[LOW_QUALITY] 1 "))
        self.assertIn(history[-1]["path"], self.logs[-2])
        self.assertEqual(sum(s.startswith("[WARN]") for s in self.logs), 1)

    def test_stop_keeps_only_committed_entries(self):
        self.scores.side_effect = None
        self.scores.return_value = (0.25, 0.35)
        write = cap._write_capture_pngs
        for stop in ("F9 stop", "disconnect", "disk full"):
            game = Sequence(failure=stop)

            def save(stage, parts):
                if game.keys:
                    raise OSError("disk full")
                write(stage, parts)

            with self.subTest(stop=stop), patch.object(cap, "_write_capture_pngs", save):
                with self.assertRaises(OSError if stop == "disk full" else Halt):
                    self.drive(game)
                progress = self.progress()
                self.assertEqual(progress["metrics"]["low_quality_accepted"], 1)
                self.assertEqual(
                    [r["path"] for r in progress["low_quality_captures"]], [self.paths[0].name]
                )
                self.assertIn(self.paths[0].name, self.logs[-2])
                self.assertEqual(len(self.paths), 1)

    def test_timeout_and_protections(self):
        for failure in ("F9 stop", "game lost focus", "disconnect", "wrong", "cached"):
            game = Sequence(failure=failure, gap_until=1100 if failure == "cached" else 0)
            with self.subTest(failure=failure), self.assertRaises(Halt):
                self.drive(game)
            self.assertEqual(len(self.paths), 1)
            self.assertEqual(game.keys, ["DOWN"])
            if failure in ("cached", "wrong"):
                self.assertAlmostEqual(game.now - game.origin, 1.0)
        game = Sequence(failure="folder")
        stats = self.drive(game)
        self.assertEqual((stats["reason"], stats["saved"]), ("folder_boundary", 1))
        self.assertEqual(game.keys, ["DOWN"])

    def test_f8_and_crossings(self):
        game = Simulation(slot=1)
        with patch.object(cap, "quality_scores", side_effect=[(0.2, 0.2)] + [(0.0, 0.0)] * 4) as scores:
            stats = self.drive(game, "all", 1)
        self.assertEqual(scores.call_count, 5)
        self.assertEqual((stats["crossings"], stats["quality_retries"]), (1, 1))
        self.assertEqual(
            json.loads((self.paths[0] / "meta.json").read_text())["source"]["elapsed_ms"], 410
        )

    def test_diag_only_on_post_write_change(self):
        for lost in (False, True):
            game = Simulation()
            poll = game.poll
            changed = frame()
            if lost:
                changed.paste("black", cap.BOXES["levels"])
            else:
                changed.paste("white", (16, 821, 310, 865))

            def read():
                s = poll()
                return Sample(changed, 1, s.sequence, s.at, True) if s.at > 0.55 else s

            game.poll = read
            with self.assertRaisesRegex(Halt, "selection changed before input"):
                self.drive(game)
            (diag,) = [s for s in self.logs if s.startswith("[DIAG]")]
            self.assertIn("slot_base=1 before=1", diag)
            self.assertIn("after=UNKNOWN field=level0" if lost else "after=1 field=best_score", diag)
            self.assertIn("jacket_distance=0", diag)
            self.assertEqual(game.keys, [])
