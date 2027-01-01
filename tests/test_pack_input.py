"""R7: synthetic Spout and fake key adapter only."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from tests import test_select_collection_route as route
from tools import pack_archive, pack_collector as pack, pack_input as config
from tools.pack_simulation import _Sender, demo
from tools.select_collection_simulate import frame


class InputTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.home / config.NAME

    def test_ini(self):
        self.assertEqual(config.load(self.home), config.Settings())
        for encoding in ("utf-8", "utf-8-sig"):
            self.path.write_text(config.TEMPLATE.decode("utf-8-sig"), encoding=encoding)
            self.assertEqual(config.load(self.home), config.Settings(config_source="ini"))
            self.path.write_text("[Input]\nKeyHoldMs=70\n[Capture]\nTransitionTimeoutMs=3000", encoding=encoding)
            self.assertEqual(config.load(self.home), config.Settings(70, 0, 3000, "ini"))

    def test_bad_ini_stops_before_input(self):
        for value in ("", "-1", "9", "81", "50.0", "50\nKeyHoldMs=50", "50\n[Input]",
                      "50\nPreInputDelayMs=501", "50\nKeyHold=10", "50\n[Other]",
                      "50\n[Capture]\nTransitionTimeoutMs=999", "50\n[Capture]\nTransitionTimeoutMs=5001"):
            self.path.write_text("[Input]\nKeyHoldMs=" + value, encoding="utf-8")
            with self.assertRaises(ValueError):
                config.load(self.home)
        for body in (b"\xff", b"[Input]\nKeyHoldMs=PRIVATE"):
            self.path.write_bytes(body)
            with patch.object(pack.sys, "frozen", True, create=True), patch.object(
                    pack.sys, "executable", str(self.home / "PackCollector.exe")), patch.object(
                    pack, "live") as live, patch("builtins.input", return_value=""), redirect_stdout(StringIO()) as out:
                self.assertEqual(pack.main([]), 1)
                live.assert_not_called()
                self.assertIn("10～80", out.getvalue())
                self.assertNotIn("PRIVATE", out.getvalue())

    def test_hold(self):
        for key in ("LEFT", "RIGHT", "DOWN"):
            for ms in (12, 30, 50, 80):
                win = route.WindowsKeyContract.fake()
                win.__class__ = pack.PackWin
                win.settings = config.Settings(ms)
                trace = config.Trace()
                with patch("time.sleep") as sleep, patch("time.perf_counter_ns", side_effect=[0, ms*10**6]):
                    win.tap(key)
                sleep.assert_called_once_with(ms/1000)
                trace.receipt(win.last_tap_receipt)
                self.assertEqual(trace.fields, dict(press_status="accepted", release_status="accepted",
                                                     requested_hold_ms=ms, actual_hold_ms=ms))
                with patch("time.sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    win.tap(key)
                self.assertEqual(win.last_tap_receipt["release_attempts"][0]["status"], "accepted")
            with patch("time.sleep") as sleep:
                route.WindowsKeyContract.fake().tap(key)
                sleep.assert_called_once_with(.012)

    def play(self, case, delay=0, limit=1500, vertical=None):
        root = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(root)
        detector = pack.ReadyDetector(pack.cap.load_calibration(root / "calibration.json"), lambda _: None)
        game = _Sender("plain")
        game.slot = 3 if case == "second" else 0
        tap, poll, check = game.tap, game.poll, game.check
        monitor = pack.Monitor("a"*40, config.Settings(80, delay, limit, vertical=vertical), root)
        times = []

        def send(key):
            times.append(game.now)
            if (case in ("stuck", "animated", "late", "io") and len(times) == 3
                    or case == "second" and game.song == 1 and game.selected == 0):
                game.keys.append(key)
                return
            tap(key)
            if case == "repeat":
                game.slot = 2

        def read():
            if case == "down_late" and game.keys and game.keys[-1] == "DOWN" and game.now-times[-1] < 1.15:
                return replace(poll(), image=game.cache[game.song-1, 0 if game.song == 2 else 3])
            if case == "late" and len(times) == 3 and game.now-times[-1] >= 1.15:
                game.slot = 3
            sample = poll()
            if case == "changed" and monitor.stage == "pre_input" and game.now > 1.04:
                return replace(sample, image=frame(0, 1, pack=True))
            if case == "animated" and len(times) == 3:
                image = sample.image.copy()
                image.paste("white", (16, 821, 310, 865))
                return replace(sample, image=image)
            if times and (case == "level" or case == "unknown" and game.now-times[-1] < .25):
                image = sample.image.copy()
                image.paste("black", (24, 1060, 512, 1110) if case == "level" else pack.cap.BOXES["levels"])
                return replace(sample, image=image)
            return sample

        def guard():
            check()
            if monitor.stage == "pre_input" and game.now > 1.04 and case in ("f9", "focus"):
                raise pack.Halt("F9 stop" if case == "f9" else "game lost focus")

        game.tap, game.poll, game.check = send, read, guard
        if case == "io":
            (root / "levels_before.png").mkdir()
        with pack.PackCatalog(root / "originals") as catalog, redirect_stdout(StringIO()):
            rec = pack.PackRecorder(catalog, log=lambda _: None)
            result = pack.collect(pack.GuardedFeed(game, detector, game), detector, rec, game,
                                  clock=lambda: game.now, sleep=game.sleep, monitor=monitor)
            monitor.write(root)
            if rec.paths:
                self.path.write_bytes(config.TEMPLATE)
                archive = pack_archive.build(root, rec.paths, result, "a"*40, "b"*64, True, songs=rec.songs)
                self.assertEqual(pack_archive.verify(archive)["complete"], result == "boundary")
                with ZipFile(archive) as z:
                    self.assertFalse(any("diagnostic" in n or "levels_" in n or n.endswith(".ini")
                                         for n in z.namelist()))
        return result, game.keys, monitor.trace.fields, root, times

    def test_stalled(self):
        for case in ("stuck", "animated", "io"):
            reason, keys, f, root, times = self.play(case)
            self.assertEqual((reason, keys), ("timeout", ["RIGHT"]*3))
            self.assertEqual(f["last_observed_slot"], "EXH")
            self.assertEqual(f["same_slot_frames"], f["fresh_frames"])
            self.assertEqual(f["first_change_field"], "best_score" if case == "animated" else None)
            if case != "io":
                for stem in ("before", "timeout"):
                    with Image.open(root / f"levels_{stem}.png") as im:
                        self.assertEqual(im.size, (488, 112))
            else:
                self.assertEqual(f["panels"], "unavailable")

    def test_second_song(self):
        reason, keys, f, root, _ = self.play("second")
        self.assertEqual((reason, keys), ("timeout", ["LEFT"]*3 + ["DOWN", "RIGHT"]))
        self.assertEqual(f["last_observed_slot"], "NOV")

    def test_delay_guards(self):
        for case, reason in (("changed", "selection"), ("f9", "f9"), ("focus", "focus")):
            self.assertEqual(self.play(case, 100)[:2], (reason, []))
        for delay in (0, 50, 100):
            result, keys, _, _, times = self.play("normal", delay)
            self.assertEqual((result, len(keys)), ("boundary", 7))
            self.assertGreaterEqual(times[0], 1 + delay/1000)

    def test_delayed_and_repeat(self):
        self.assertEqual(self.play("late", limit=1000)[:2], ("timeout", ["RIGHT"]*3))
        self.assertEqual(self.play("late")[0], "boundary")
        reason, keys, f, root, _ = self.play("repeat")
        self.assertEqual((reason, keys, f["unexpected_slot_frames"]), ("selection", ["RIGHT"], 1))
        self.assertFalse(list(root.glob("levels_*.png")))

    def test_down_deadline(self):
        self.assertEqual(self.play("down_late", limit=1000)[:2], ("timeout", ["RIGHT"]*3 + ["DOWN"]))
        self.assertEqual(self.play("down_late", limit=2000)[0], "boundary")

    def test_recognition(self):
        reason, keys, f, root, _ = self.play("level")
        self.assertEqual((reason, keys), ("timeout", ["RIGHT"]))
        self.assertGreater(f["expected_slot_frames"], 0)
        self.assertGreater(f["classification_failures"], 0)
        self.assertFalse(list(root.glob("levels_*.png")))
        self.assertEqual(self.play("unknown")[0], "boundary")

    def test_direction_priority(self):
        self.path.write_text("[Input]\nKeyHoldMs=70\nHorizontalKeyHoldMs=80\n"
                             "VerticalPreInputDelayMs=150\n[Capture]\nVerticalTransitionTimeoutMs=5000")
        settings = config.load(self.home)
        self.assertEqual(settings.direction("DOWN"), (70, 150, 5000))
        self.assertEqual(settings.direction("RIGHT"), (80, 0, 1500))
        for bad in ("KeyHoldMs=0", "HorizontalKeyHoldMs=10", "VertcalKeyHoldMs=12",
                    "VerticalPreInputDelayMs=501", "VerticalKeyHoldMs=9"):
            self.path.write_text("[Input]\nHorizontalKeyHoldMs=50\nVerticalKeyHoldMs=70\n" + bad)
            with self.assertRaises(ValueError):
                config.load(self.home)

    def test_direction_keys(self):
        for horizontal, vertical in ((50, 80), (80, 30)):
            win = route.WindowsKeyContract.fake()
            win.__class__ = pack.PackWin
            win.settings = config.Settings(horizontal, vertical=(vertical, 0, 1500))
            for key in ("LEFT", "RIGHT", "DOWN"):
                with patch("time.sleep") as sleep:
                    win.tap(key)
                sleep.assert_called_once_with((vertical if key == "DOWN" else horizontal)/1000)

    def test_direction_timeout(self):
        self.assertEqual(self.play("down_late", limit=1000, vertical=(50, 100, 2000))[0], "boundary")
        self.assertEqual(self.play("down_late", limit=2000, vertical=(50, 100, 1000))[0], "timeout")

    def test_bounded_trace(self):
        from types import SimpleNamespace
        trace = config.Trace()
        trace.frames.start = 0
        for i in range(2200):
            trace.frames.fresh((i+1)*.25)
            trace.start("RIGHT", SimpleNamespace(slot=0), 1)
            trace.fields.update(press_status="accepted", release_status="accepted", actual_hold_ms=51)
            trace.close("saved")
            trace.close("error")
        self.assertEqual([row["number"] for row in trace.history + [trace.fields]], list(range(2181, 2201)))
        result = trace.report(551)
        self.assertEqual(result["RIGHT"]["accepted"], 2200)
        self.assertEqual(result["RIGHT"]["actual_hold_ms"]["p95"], 51)
        self.assertEqual(result["RIGHT"]["saved"], 2200)
        self.assertEqual(result["interval_ms"]["tail"], 2048)
        self.assertEqual(result["interval_ms"]["median"], 250)
        self.assertEqual(result["max_no_new_ms"], 1000)
