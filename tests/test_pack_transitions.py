"""Pixel-level regressions for the pack route. No Windows or real game required."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from tools import demo_select_propose as demo
from tools import pack_archive, pack_collector as pack
from tools.select_collection import Sample
from tools.select_collection_route import Halt
from tools.select_collection_simulate import Simulation, frame


class Sequence(Simulation):
    """20 Hz publications; every repeated poll between publications is cached."""
    def __init__(self, case, start=0, songs=2, wide=False):
        super().__init__(slot=start)
        self.case, self.songs, self.wide = case, songs, wide
        self.sent = []
        self.images = {}
        self.problem = False
        self.bad_input = False
        self.frozen = None

    @property
    def target(self):
        return 1 if self.armed else None

    @property
    def selected(self):
        # Alternate 4- and 3-slot songs; reacquire the actual slot on arrival.
        return min(self.slot, 3 - self.song % 2)

    def sleep(self, seconds):
        super().sleep(seconds)
        if self.now > 7 * self.songs + 4:
            raise AssertionError("deadline exceeded")

    def watch(self, done):
        done.wait()

    def tap(self, key):
        self.bad_input |= self.problem
        self.sent.append(self.now)
        super().tap(key)
        if self.case == "long" and key == "DOWN":
            self.images.clear()

    def check(self):
        if not self.armed:
            raise AssertionError("not armed")
        if self.problem and self.now - self.sent[-1] >= .47:
            if self.case.endswith("-f9"):
                raise Halt("F9 stop")
            if self.case.endswith("-focus"):
                raise Halt("game lost focus")

    def pixels(self, kind):
        song = self.song % 2
        slot = 2 if kind == "wrong" else self.selected
        key = (kind, song, slot)
        if key not in self.images:
            if kind == "black":
                image = Image.new("RGB", (1080, 1920))
            else:
                image = frame(song, slot, folder=kind == "folder", pack=True, shaded=True)
                if self.case == "long" and kind != "folder":
                    # Give every song distinct artwork while alternating the two layouts.
                    image.paste(demo.jacket(800 + self.song).crop((38, 38, 346, 330)), (116, 263))
                    image.paste(image.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))
                if kind == "fade":
                    # Invalidate only UI border evidence. The selected tab survives.
                    image.paste("black", (568, 867, 1050, 874))
                    image.paste("black", (568, 1046, 1050, 1053))
                    image.paste("black", (536, 893, 542, 1024))
            if self.wide:
                image = image.transpose(Image.Transpose.ROTATE_90).resize((2560, 1440))
            self.images[key] = image
        return self.images[key]

    def poll(self):
        seq = int(self.now * 20 + 1e-6)
        at = seq / 20
        kind = "folder" if self.song >= self.songs else "song"
        self.problem = False
        if self.keys:
            elapsed = round(at - self.sent[-1], 5)
            if self.case.startswith("edge") and self.keys[-1] == "DOWN" and self.song == 1:
                if self.case == "edge-one":
                    if elapsed == .05:
                        kind = "folder"
                elif self.case == "edge-short":
                    if .4 <= elapsed <= .45:
                        kind = "folder"
                elif self.case == "edge-frozen":
                    if elapsed >= .4:
                        if self.frozen.sequence != seq and elapsed == .4:
                            self.frozen = Sample(self.pixels("folder"), 1, seq, at, True)
                        return self.frozen
                elif self.case == "edge-alternate":
                    kind = "folder" if round(elapsed * 20) % 2 else "fade"
                else:
                    kind = "folder"
            elif self.case == "long" and self.song < self.songs:
                if .05 <= elapsed <= .2:
                    kind = "fade"
                elif self.keys[-1] == "DOWN" and elapsed == .4:
                    kind = "folder"
            elif ((self.case == "down" and self.song == 1 and self.keys[-1] == "DOWN")
                  or (self.case.startswith("ui") and len(self.keys) == 1)):
                if self.case == "ui-frozen" and elapsed >= .1:
                    return self.frozen
                if self.case == "ui-skip":
                    if .1 <= elapsed < .35:
                        kind = "fade"
                elif elapsed < .5:
                    kind = "fade"
                elif self.case == "ui-wrong":
                    kind = "wrong"
                elif self.case == "ui-black":
                    kind = "black"
                elif self.case == "ui-offline":
                    return None
                elif self.case == "ui-changed":
                    return Sample(self.pixels("song"), 2, seq, at, True)
                elif self.case == "ui-unproven":
                    return Sample(self.pixels("song"), 1, seq, at, False)
                elif self.case == "ui-permanent":
                    kind = "fade"
            self.problem = kind != "song"
        self.frozen = Sample(self.pixels(kind), 1, seq, at, True)
        return self.frozen


class PackTransitions(unittest.TestCase):
    def trial(self, case, **kwargs):
        game = Sequence(case, **kwargs)
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            root = Path(tmp)
            demo.calibration(root)
            cal = pack.cap.load_calibration(root / "calibration.json")
            detector = pack.ReadyDetector(cal, lambda _: None)
            with pack.cap.Catalog(root / "originals") as catalog:
                recorder = pack.PackRecorder(catalog, log=lambda _: None)
                reason = pack.collect(pack.GuardedFeed(game, detector, game),
                                      detector, recorder, game, clock=lambda: game.now,
                                      sleep=game.sleep)
                self.assertFalse(game.armed)
                self.assertFalse(game.bad_input)
                self.assertLessEqual(game.now - game.sent[-1], 1.01)
                path = pack_archive.build(root, recorder.paths, reason, "a"*40,
                                          cal["identity"]["json_sha256"], True,
                                          songs=recorder.songs, suspects=recorder.suspects)
                result = pack_archive.verify(path)
                return game, result

    def full(self, case, **kwargs):
        game, result = self.trial(case, **kwargs)
        self.assertEqual(result["reason"], "boundary")
        self.assertTrue(result["complete"])
        self.assertEqual(result["charts"], game.songs * 4 - game.songs // 2)
        self.assertEqual(result["songs"], game.songs)
        self.assertEqual(game.keys.count("DOWN"), game.songs)
        self.assertEqual(game.keys[-1], "DOWN")
        self.assertGreaterEqual(game.now - game.sent[-1], .499)
        self.assertTrue(all(row["frame_ms"] >= 400 for row in result["captures"]))
        return game, result

    def test_horizontal_fade_all_starting_slots(self):
        for slot, keys in enumerate(("RRRDLLD", "LRRRDLLD", "RLLLDRRD", "LLLDRRD")):
            with self.subTest(slot=slot):
                game, result = self.full("ui", start=slot)
                self.assertEqual("".join(k[0] for k in game.keys), keys)
                self.assertGreaterEqual(result["captures"][1]["frame_ms"], 500)

    def test_rotated_spout(self):
        self.full("ui", wide=True)

    def test_skip_before(self):
        self.full("ui-skip")

    def test_down_fade(self):
        _, result = self.full("down")
        self.assertGreaterEqual(result["captures"][4]["frame_ms"], 500)

    def test_interrupted_or_wrong_slot(self):
        for case in ("permanent", "f9", "focus", "offline", "wrong", "frozen", "black",
                     "changed", "unproven"):
            with self.subTest(case=case):
                game, result = self.trial("ui-" + case)
                self.assertEqual(game.keys, ["RIGHT"])
                self.assertFalse(result["complete"])
                self.assertNotIn(result["reason"], ("boundary", "limit", "error"))
                self.assertEqual(result["charts"], 1)
                if case in ("focus", "f9"):
                    self.assertEqual(result["reason"], case)

    def test_false_boundary_then_next_song(self):
        for case in ("edge-one", "edge-short"):
            with self.subTest(case=case):
                game, result = self.full(case)
                self.assertEqual(game.keys, ["RIGHT"] * 3 + ["DOWN", "LEFT", "LEFT", "DOWN"])
                self.assertEqual(result["captures"][4]["origin"], "DOWN")

    def test_true_boundary_after_four_slots(self):
        self.full("normal", songs=1)

    def test_boundary_requires_fresh_continuous_evidence(self):
        for case in ("edge-frozen", "edge-alternate", "edge-f9", "edge-focus"):
            with self.subTest(case=case):
                game, result = self.trial(case)
                self.assertFalse(result["complete"])
                self.assertNotIn(result["reason"], ("boundary", "limit", "error"))
                self.assertEqual(result["charts"], 4)
                self.assertEqual(game.keys, ["RIGHT"] * 3 + ["DOWN"])
                if case in ("edge-focus", "edge-f9"):
                    self.assertEqual(result["reason"], case[5:])

    def test_twenty_song_mixed_pack(self):
        game, result = self.full("long", songs=20)
        self.assertEqual(len(game.keys), 70)
        self.assertEqual(len(result["captures"]), 70)
