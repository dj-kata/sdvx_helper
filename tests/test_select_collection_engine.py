"""Exercise the live loop with generated pixels, virtual time and no OS input."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.select_collection_test_support import generated_calibration
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, Sample, run_auto
from tools.select_collection_route import Halt, scan
from tools.select_collection_simulate import Simulation, frame
from tools.select_collection_transition import COMMON


class Game(Simulation):
    delay = 0.01
    stop = None
    stale = False
    score_first = False

    def __init__(self, slot=0):
        super().__init__(slot)
        self.times = []
        self.images = {}

    def tap(self, key):
        self.previous = self.song, self.selected
        self.times.append(self.now)
        super().tap(key)

    def check(self):
        super().check()
        if self.keys and self.stop and self.now - self.times[-1] >= 0.10:
            raise Halt(self.stop)

    def poll(self):
        sample = super().poll()
        index = self.song, self.selected
        if self.keys and round(sample.at - self.times[-1], 5) < self.delay:
            index = self.previous
        if index not in self.images:
            self.images[index] = sample.image
        image = self.images[index]
        if self.keys and self.score_first and index == self.previous:
            image = image.copy()
            image.paste("white", COMMON["best_score"])
        at = sample.at
        if self.stale:
            at -= 0.05
        return Sample(image, 1, sample.sequence, round(at, 6), True)


class ScoreFlash(Game):
    """One changed publication at +10 ms, independent of actual movement."""

    def poll(self):
        sample = super().poll()
        if self.keys and round(sample.at - self.times[-1], 5) == 0.01:
            image = sample.image.copy()
            image.paste("white", COMMON["best_score"])
            return Sample(image, sample.generation, sample.sequence, sample.at, True)
        return sample


class Engine(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.cat = self.enterContext(cap.Catalog(root))
        self.detector = cap.Detector(generated_calibration())
        self.log = []

    def drive(self, game, mode="down", count=2):
        recorder = Recorder(self.cat, mode, "spout", log=self.log.append)
        run_auto(
            game,
            self.detector,
            recorder,
            game,
            mode=mode,
            count=count,
            clock=lambda: game.now,
            sleep=game.sleep,
            log=self.log.append,
        )
        return self.cat.progress["metrics"]

    def meta(self):
        return [json.loads((path / "meta.json").read_text()) for path in self.cat.paths]

    def short_start(self, retry=False, race=False):
        from tests.test_select_collection_route import WindowsKeyContract

        win = WindowsKeyContract.fake()
        win.disarm()
        game = Game()
        first = True

        def pressed(key):
            nonlocal first
            if key == win.F9:
                return game.now >= 1.0
            if key != win.F8:
                return False
            if race and game.now == .1 and first:
                first = False
                return True  # Released before Win.arm checks again.
            return (not race or retry) and .213 <= game.now < .243

        win.pressed = pressed
        recorder = Recorder(self.cat, "down", "spout", log=self.log.append)
        run_auto(game, self.detector, recorder, win, mode="down", count=1,
                 clock=lambda: game.now, sleep=game.sleep, log=self.log.append)
        win.u.SendInput.assert_not_called()
        self.assertGreaterEqual(game.now, .643)
        self.assertEqual(len(self.cat.paths), 1)

    def test_30ms_f8_between_old_polls_starts_once(self):
        self.short_start()

    def test_f8_release_race_returns_to_ready(self):
        self.short_start(race=True, retry=True)
        self.assertEqual(sum(line.startswith("[READY]") for line in self.log), 2)

    def test_release_race_alone_cannot_arm(self):
        with self.assertRaisesRegex(Halt, "F9 stop"):
            self.short_start(race=True)
        self.assertFalse(self.cat.paths)

    def test_shortest_paths(self):
        for size, routes in [(3, ["012", "1012", "210"]), (4, ["0123", "10123", "23210", "3210"])]:
            for slot, route in enumerate(routes):
                self.assertEqual([slot, *scan(slot, size)], list(map(int, route)))

    def test_T10_T11_T12_T14_T15_T16(self):
        game = Game()
        stats = self.drive(game, "all", 3)
        self.assertEqual(game.keys, ["RIGHT"] * 3 + ["DOWN", "LEFT", "LEFT", "DOWN"])
        self.assertEqual(stats["reason"], "folder_boundary")
        self.assertEqual(stats["saved"], 7)
        self.assertEqual(
            [m["observed_slot"] for m in self.meta()], [*cap.SLOTS, *reversed(cap.SLOTS[:3])]
        )
        self.assertEqual(len({(p / "jacket.png").read_bytes() for p in self.cat.paths}), 7)

    def test_T13_T20_T23(self):
        game = Game(1)
        jacket = frame().crop(cap.BOXES["jacket"])
        for slot in range(4):
            image = frame(slot=slot)
            image.paste(jacket, cap.BOXES["jacket"])
            image.paste((slot * 40, 33, 22), cap.BOXES["title"])
            game.images[0, slot] = image
        stats = self.drive(game, "all", 1)
        self.assertEqual((stats["crossings"], stats["saved"]), (1, 4))
        self.assertEqual(game.keys, ["LEFT", "RIGHT", "RIGHT", "RIGHT"])
        self.assertLess(game.times[2] - game.times[1], 0.05)
        for folder, slot in zip(self.cat.paths, (1, 0, 2, 3), strict=True):
            parts = cap.read_parts(folder)
            for name, box in cap.BOXES.items():
                self.assertEqual(parts[name], game.images[0, slot].crop(box))

    def test_down_transient_score_does_not_count_as_movement(self):
        game = ScoreFlash()
        game.delay = 2
        with self.assertRaisesRegex(Halt, "timeout"):
            self.drive(game)
        metrics = self.cat.progress["metrics"]
        self.assertEqual((metrics["songs"], metrics["saved"], metrics["duplicates"]), (1, 1, 0))
        self.assertEqual(metrics["timeouts"], 1)
        self.assertEqual(game.keys, ["DOWN"])
        self.assertAlmostEqual(game.now - game.times[0], 1.0)

    def test_down_transient_score_then_late_arrival(self):
        game = ScoreFlash()
        game.delay = 0.58
        self.assertEqual(self.drive(game)["saved"], 2)
        self.assertEqual(self.meta()[1]["source"]["elapsed_ms"], 580)
        self.assertEqual(cap.read_parts(self.cat.paths[1]), cap.crops(frame(1)))

    def test_down_score_then_jacket_only_at_first_eligible_frame(self):
        game = ScoreFlash()
        destination = frame()
        destination.paste(frame(1).crop(cap.BOXES["jacket"]), cap.BOXES["jacket"])
        game.images[1, 0] = destination
        game.delay = 0.20
        self.assertEqual(self.drive(game)["saved"], 2)
        self.assertTrue(any("field=best_score" in line for line in self.log))
        self.assertEqual(self.meta()[1]["source"]["elapsed_ms"], 400)
        self.assertEqual(cap.read_parts(self.cat.paths[1]), cap.crops(destination))

    def test_T17_no_retry(self):
        game = Game()
        game.delay = 2
        with self.assertRaisesRegex(Halt, "timeout"):
            self.drive(game)
        self.assertEqual(game.keys, ["DOWN"])
        self.assertEqual(self.cat.progress["metrics"]["timeouts"], 1)
        self.assertEqual(len(self.cat.paths), 1)

    def test_configured_wait_saved_by_recorder(self):
        for ms in (200, 250, 300, 400):
            with self.subTest(ms=ms), patch("tools.select_collection.QUALITY_MS", ms):
                with cap.Catalog(Path(self.enterContext(TemporaryDirectory()))) as catalog:
                    game = Game()
                    recorder = Recorder(catalog, "down", "spout", log=self.log.append)
                    run_auto(game, self.detector, recorder, game, mode="down", count=2,
                             clock=lambda: game.now, sleep=game.sleep, log=self.log.append)
                    self.assertEqual(len(catalog.paths), 2)
                    for path in catalog.paths:
                        meta = json.loads((path / "meta.json").read_text())
                        self.assertEqual(meta["stability"], "input_wait")
                        self.assertEqual(meta["source"]["quality_ms"], ms)
                        self.assertEqual(meta["source"]["elapsed_ms"], ms)

    def test_T18_acquisition_not_poll_time(self):
        game = Game()
        game.stale = True
        self.drive(game)
        self.assertGreaterEqual(game.now - game.times[0], 0.449)
        self.assertEqual(self.meta()[1]["source"]["elapsed_ms"], 400)
        self.assertNotIn("stable_ms", self.meta()[1]["source"])
        self.assertEqual(self.meta()[1]["stability"], "input_wait")

    def test_T19_no_second_wait(self):
        game = Game()
        game.delay = 0.58
        self.drive(game)
        self.assertEqual(self.meta()[1]["source"]["elapsed_ms"], 580)

    def test_score_before_tab(self):
        game = Game()
        game.song = 1
        game.delay = 0.52
        game.score_first = True
        self.drive(game, "all", 1)
        self.assertIn("field=best_score", next(s for s in self.log if "[CHANGE]" in s))
        self.assertEqual([m["observed_slot"] for m in self.meta()], list(cap.SLOTS[:3]))

    def test_T21_suspicion_is_advisory(self):
        game = Game()
        first, second = frame(), frame(1)
        second.paste(first.crop((578, 884, 724, 964)), (578, 536))
        game.images[1, 0] = second
        stats = self.drive(game, count=3)
        self.assertEqual((stats["possible_double"], stats["saved"]), (1, 2))
        self.assertEqual(game.keys, ["DOWN", "DOWN"])
        self.assertEqual(
            self.cat.progress["possible_double_moves"],
            [dict(song=2, previous=self.cat.paths[0].name, capture=self.cat.paths[1].name)],
        )

    def test_T22_both_match(self):
        game = Game()
        second = frame(1)
        for y in (710, 536):
            second.paste(frame().crop((578, 884, 724, 964)), (578, y))
        game.images[1, 0] = second
        self.assertEqual(self.drive(game)["saved"], 2)
        self.assertIn("[MOVE] song=2 unknown", self.log)

    def test_inherited_fourth(self):
        game = Game(3)
        game.images[2, 3] = frame(0, 3)
        self.drive(game, count=3)
        self.assertEqual(game.keys, ["DOWN"] * 2)
        self.assertEqual([m["observed_slot"] for m in self.meta()], ["APPEND", "exh"])
        self.assertEqual(self.cat.progress["last_confirmed"]["slot"], "APPEND")
        self.assertEqual(self.cat.progress["metrics"]["duplicates"], 1)

    def test_stop_during_quality_wait(self):
        for stop in ("F9 stop", "game lost focus"):
            game = Game()
            game.stop = stop
            with self.assertRaisesRegex(Halt, stop):
                self.drive(game)
            self.assertFalse(game.armed)
            self.assertEqual(game.keys, ["DOWN"])
            self.assertEqual(len(self.cat.paths), 1)

    def test_failed_save_no_more_keys(self):
        game = Game()
        write = cap._write_capture_pngs

        def fail(stage, parts):
            if game.keys:
                raise OSError("disk full")
            write(stage, parts)

        with patch.object(cap, "_write_capture_pngs", fail), self.assertRaises(OSError):
            self.drive(game, "all", 2)
        self.assertEqual(game.keys, ["RIGHT"])
        self.assertEqual(len(self.cat.paths), 1)
        self.assertEqual(cap.read_parts(self.cat.paths[0]), cap.crops(frame()))
        self.assertEqual(self.cat.progress["stop_reason"], "disk full")

    def test_unknown_after_down_is_not_a_folder(self):
        game = Game()
        image = frame(folder=True)
        image.paste("white", (73, 1070, 88, 1080))
        game.images[1, 0] = image
        with self.assertRaisesRegex(Halt, "timeout"):
            self.drive(game)
        self.assertEqual(game.keys, ["DOWN"])

    def test_generation_loss_and_cached_publications(self):
        for failure in ("generation", "cached", "unconfirmed"):
            game = Game()
            poll = game.poll

            def read():
                sample = poll()
                if not game.keys:
                    game.last_sample = sample
                    return sample
                if failure == "cached":
                    return game.last_sample
                return Sample(
                    sample.image,
                    2 if failure == "generation" else 1,
                    sample.sequence,
                    sample.at,
                    failure != "unconfirmed",
                )

            game.poll = read
            with self.assertRaises(Halt):
                self.drive(game)
            self.assertEqual(game.keys, ["DOWN"])
            self.assertEqual(len(self.cat.paths), 1)
