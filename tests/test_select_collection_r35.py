"""Independent synthetic F8 start-guard regressions; no Windows or game I/O."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from dataclasses import replace
from PIL import Image, ImageDraw
import random

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Point
from tools.select_collection_simulate import frame
from tests.test_select_collection_integration import FakeClock, Keys


def left_pane(shift=0, seed=811):
    """Artificial long glyph-like strokes, no real game samples."""
    raw = Image.new("RGB", (380, 28))
    draw = ImageDraw.Draw(raw)
    rng = random.Random(seed)
    for x in range(-5, 380, 12):
        for y in range(3, 25, 5):
            if rng.randrange(3):
                draw.rectangle((x, y, x+5, y+2), fill="white")
    # x=0 and x=379 have visible strokes independently of pseudo-random ink.
    draw.rectangle((0, 4, 4, 24), fill="white")
    draw.rectangle((375, 4, 379, 24), fill="white")
    region = Image.new("RGB", raw.size)
    region.paste(raw, (shift, 0))
    return region


def long_frame(shift=0):
    image = frame(0, 0)
    x, y, _, _ = cap.BOXES["title"]
    image.paste(left_pane(shift), (x+2, y+3))
    return image


class Source:
    def __init__(self, clock, before, scenario):
        self.clock, self.before, self.scenario = clock, before, scenario
        self.folder = False
        self.generation = 1
        self.slot = self.song = 0
        self.last = None

    def poll(self):
        seq = round(self.clock.now*20)
        sample = app.Sample(self.before, self.generation, seq, self.clock.now, sender_new=True)
        self.last = self.scenario(self.clock.now, sample)
        return self.last


class ExplicitStart(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.base)
        self.detector = cap.Detector(cap.load_calibration(self.base/"calibration.json"))
        self.before, self.moved = long_frame(), long_frame(35)
        self.clock = FakeClock()
        a, b = (self.detector.observe(image) for image in (self.before, self.moved))
        self.assertEqual((a.kind, b.kind, a.slot, b.slot, a.levels, b.levels),
                         ("song", "song", 0, 0, demo.LEVELS, demo.LEVELS))
        self.assertFalse(Point.from_observation(a).unchanged(b),
                         "synthetic marquee must reproduce the old F8 rejection")

    def execute(self, scenario, *, focus_loss=None, f9_at=None, expected=None, name="capture"):
        source = Source(self.clock, self.before, scenario)
        keys = Keys(source, self.clock, focus_loss=focus_loss)
        if f9_at is not None:
            original = keys.pressed
            keys.pressed = lambda key: self.clock.now >= f9_at if key == keys.F9 else original(key)
        messages = []
        with cap.Catalog(self.base/name) as catalog:
            recorder = app.Recorder(catalog, "down", "mock", log=messages.append)
            if expected is not None:
                with self.assertRaisesRegex(Halt, expected):
                    app.run_auto(source, self.detector, recorder, keys, mode="down", count=1,
                                 clock=self.clock, sleep=self.clock.sleep, log=messages.append)
                self.assertEqual((recorder.saved, recorder.duplicates, keys.taps), (0, 0, []))
                reason = catalog.progress["stop_reason"]
                self.assertTrue(any(reason in m and "[STOP]" in m for m in messages), messages)
            else:
                self.assertEqual(app.run_auto(source, self.detector, recorder, keys,
                                     mode="down", count=1, clock=self.clock,
                                     sleep=self.clock.sleep, log=messages.append), 0)
                self.assertEqual((recorder.saved, recorder.duplicates, keys.taps), (1, 0, []))
                reason = catalog.progress["stop_reason"]
                self.assertEqual(reason, "count_limit")
            self.assertEqual(catalog.progress["saved_this_run"], recorder.saved)
            self.assertEqual(catalog.progress["duplicates_this_run"], recorder.duplicates)
        return reason, messages

    def temporary_motion(self, now, sample):
        return replace(sample, image=self.moved) if 1.0 <= now < 1.65 else sample

    def persistent_motion(self, now, sample):
        return replace(sample, image=self.moved) if now >= 1.0 else sample

    def test_wait_for_same_selection_then_fresh_stable_reference(self):
        self.execute(self.temporary_motion)
        self.assertGreaterEqual(self.clock.now, 1.65+.60)

    def test_moved_position_never_becomes_new_reference(self):
        reason, _ = self.execute(self.persistent_motion, expected="initial.*(motion|position).*timeout")
        self.assertLess(self.clock.now, 5.)

    def test_disappearance_during_motion_is_terminal(self):
        def scenario(now, sample):
            return None if now >= 1.25 else self.temporary_motion(now, sample)
        self.execute(scenario, expected="capture disconnected")

    def test_foreground_lost_while_waiting(self):
        self.execute(self.temporary_motion, focus_loss=1.30, expected="focus lost")

    def test_f9_while_waiting(self):
        self.execute(self.temporary_motion, f9_at=1.30, expected="F9 stop")

    def test_generation_changed(self):
        self.execute(lambda now, s: replace(s, generation=2) if now >= 1 else s,
                     expected="capture generation changed")

    def test_slot_changed(self):
        other = frame(0, 1)
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="selected slot changed")

    def test_level_list_changed(self):
        other = frame(1, 0)
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="level list changed")

    def test_classification_lost(self):
        other = Image.new("RGB", self.before.size)
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="song screen.*(unavailable|lost)")

    def test_input_geometry_changed(self):
        other = self.before.resize((540, 960))
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="input dimensions changed")

    def test_artist_changed_with_matching_art_titles_and_levels(self):
        other = self.before.copy()
        title, _ = demo.title_images(99)
        x, y, _, _ = cap.BOXES["title"]
        other.paste(title.crop((2, 35, 382, 64)), (x+2, y+35))
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="artist")

    def test_same_level_artwork_different_title_not_waited(self):
        other = self.before.copy()
        x, y, _, _ = cap.BOXES["title"]
        other.paste(left_pane(seed=999), (x+2, y+3))
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="left title")
        self.assertLess(self.clock.now, 1.3)

    def test_stale_frame_after_arm(self):
        self.execute(lambda now, s: replace(s, at=now-.4) if now >= 1 else s,
                     expected="stale capture during arm")

    def test_stale_frame_during_postrelease_wait(self):
        def scenario(now, sample):
            return replace(sample, at=now-.4) if now >= 1.3 else self.temporary_motion(now, sample)
        self.execute(scenario, expected="stale capture during arm")

    def test_intermittent_return_does_not_accumulate_stability(self):
        def scenario(now, sample):
            if now >= 1 and int(round((now-1)*20)) % 6 < 3:
                return replace(sample, image=self.moved)
            return sample
        self.execute(scenario, expected="initial.*(motion|position).*timeout")

    def test_original_position_return_with_changed_best_is_not_saved(self):
        other = self.before.copy()
        # An intentionally tiny raw image difference, still the same coarse
        # perceptual art/number signature, but independent support is lost.
        x, y, _, _ = cap.BOXES["jacket"]
        rgb = other.getpixel((x+220, y+330))
        other.putpixel((x+220, y+330), (rgb[0] ^ 1, rgb[1], rgb[2]))
        def scenario(now, sample):
            return replace(sample, image=other) if now >= 1.45 else self.temporary_motion(now, sample)
        self.execute(scenario, expected="jacket center/BEST image changed")

    def test_shift_with_no_independent_stationary_title_is_not_waited(self):
        other = self.moved.copy()
        _, right = demo.title_images(652)
        other.paste(right, cap.BOXES["title_right"][:2])
        self.execute(lambda now, s: replace(s, image=other) if now >= 1 else s,
                     expected="no complete stationary title pane")

    def test_sender_readback_without_publication_cannot_extend_wait(self):
        def scenario(now, sample):
            return replace(sample, sender_new=False) if now >= 1.25 else self.temporary_motion(now, sample)
        self.execute(scenario, expected="(stalled|notification unavailable)")

    def test_cached_verified_token_is_not_a_new_frame(self):
        cached = []
        def scenario(now, sample):
            sample = self.temporary_motion(now, sample)
            if now < 1.3:
                cached[:] = [sample]
                return sample
            return cached[0]
        self.execute(scenario, expected="stale capture during arm")

    def test_fresh_timestamp_cannot_disguise_regressed_sequence(self):
        def scenario(now, sample):
            return replace(sample, sequence=0) if now >= 1.35 else self.temporary_motion(now, sample)
        self.execute(scenario, expected="capture sequence/time regressed")

    def test_normal_down_one_unchanged(self):
        self.execute(lambda _now, s: s)


if __name__ == "__main__":
    import unittest
    unittest.main()
