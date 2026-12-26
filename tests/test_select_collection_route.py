"""Entry-point-like simulation of a traversal; no Windows injection."""
from dataclasses import dataclass
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools.select_collection_route import Halt, Route, Walk, Win


@dataclass(frozen=True)
class Sig:
    song: str
    art: int
    slot: int
    certain: bool = True

    def same(self, other, settling=False):
        return (self.same_song(other) and self.art == other.art
                and self.slot == other.slot)

    def same_song(self, other):
        return self.certain and other.certain and self.song == other.song

    def different_song(self, other):
        # The actual detector uses independent title panes, not art.
        return self.certain and other.certain and self.song != other.song


@dataclass(frozen=True)
class Ob:
    kind: str
    sig: object
    slot: int | None
    levels: tuple
    geometry: tuple = (1080, 1920, 0)
    reason: str = ""
    adjacent_below: object | None = None

    def stable_with(self, other):
        return (self.kind == other.kind and self.geometry == other.geometry
                and self.slot == other.slot and self.levels == other.levels
                and self.sig.same(other.sig, settling=True))


def song(name="A", slot=0, top=3, *, art=None, certain=True, geometry=(1080, 1920, 0),
         adjacent=None):
    return Ob("song", Sig(name, slot if art is None else art, slot, certain),
              slot, (3, 10, 15, 18 if top == 3 else None), geometry,
              adjacent_below=adjacent)


FOLDER = Ob("folder", Sig("folder", 0, 0), None, (None,) * 4)
UNKNOWN = Ob("unknown", None, None, (), reason="unreadable badge/UI")


class Clock:
    def __init__(self):
        self.now = 0.

    def __call__(self):
        return self.now


class Driver:
    def __init__(self, mode="all", count=2, reverse=False, catalog=None):
        self.clock = Clock()
        self.messages = []
        self.walk = Walk(Route(mode, count, reverse), 0., log=self.messages.append,
                         clock=self.clock)
        self.sequence = 0
        self.catalog = set() if catalog is None else catalog
        self.saved = []
        self.keys = []
        self.taps = None
        self.fail_save = None

    def save(self, ob):
        if self.fail_save:
            raise self.fail_save
        key = ob.sig.song, ob.slot
        self.saved.append(key)
        if key in self.catalog:
            return "duplicate", str(key)
        self.catalog.add(key)
        return "saved", str(key)

    def tap(self, key):
        self.keys.append(key)
        if self.taps:
            self.taps(key)

    def frame(self, ob, *, dt=.11, generation=1, sequence=None, stamp=None):
        self.clock.now += dt
        if sequence is None:
            self.sequence += 1
            sequence = self.sequence
        self.walk.frame(ob, generation=generation, sequence=sequence,
                        timestamp=self.clock.now if stamp is None else stamp,
                        save=self.save, tap=self.tap)

    def hold(self, ob, frames=8):
        for _ in range(frames):
            self.frame(ob)

    def until_saved(self, ob):
        for _ in range(20):
            if self.walk.pending is not None or self.walk.done:
                break
            self.frame(ob)
        self.assert_active_or_done()

    def assert_active_or_done(self):
        assert self.walk.pending is not None or self.walk.done

    def model(self, tops, *, folder=False, reverse=False, start_slot=0,
              wrap=False, transient_blank=False):
        """Apply only emitted arrows to a fake 3/4-chart list."""
        row, slot = 0, start_slot
        blank = 0

        def moved(key):
            nonlocal row, slot, blank
            if key == "DOWN":
                row += 1
                if row >= len(tops) and wrap:
                    row = 0
                if row < len(tops):
                    slot = min(slot, tops[row])
                if transient_blank:
                    blank = 2
            elif key == ("LEFT" if reverse else "RIGHT"):
                slot += 1
            elif key == ("RIGHT" if reverse else "LEFT"):
                slot -= 1
            else:
                raise AssertionError(key)
        self.taps = moved
        for _ in range(400):
            if self.walk.done:
                break
            if blank:
                # Candidate non-song is not a stable boundary yet.
                ob = FOLDER
                blank -= 1
            elif row < len(tops):
                if not 0 <= slot <= tops[row]:
                    raise AssertionError("test model exceeded slot range")
                ob = song(str(row), slot, tops[row])
            elif folder:
                ob = FOLDER
            else:
                ob = UNKNOWN
            self.frame(ob)
        assert self.walk.done, "fake traversal did not finish"


class Traversals(unittest.TestCase):
    def test_all_four_then_three_and_repeat(self):
        catalog = set()
        for iteration in range(2):
            d = Driver(catalog=catalog)
            d.model([3, 2])
            self.assertEqual(d.keys, ["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN"] + ["RIGHT"]*2)
            self.assertEqual(d.saved, [("0", i) for i in range(4)] + [("1", i) for i in range(3)])
            self.assertEqual((d.walk.saved, d.walk.duplicates), (7, 0) if iteration == 0 else (0, 7))
            self.assertEqual((d.walk.songs, d.walk.reason), (2, "count_limit"))
            self.assertEqual(d.walk.last_confirmed.slot, 2)

    def test_3_4_counts_and_reverse(self):
        for a, b in [(2, 3), (2, 2), (3, 3)]:
            for reverse in (False, True):
                with self.subTest(a=a, b=b, reverse=reverse):
                    d = Driver(reverse=reverse)
                    d.model([a, b], reverse=reverse)
                    up, back = ("LEFT", "RIGHT") if reverse else ("RIGHT", "LEFT")
                    self.assertEqual(d.keys, [up]*a + [back]*a + ["DOWN"] + [up]*b)
                    self.assertEqual(d.walk.saved, a + b + 2)
                    self.assertEqual(d.walk.songs, 2)
                    self.assertEqual(d.walk.last_confirmed.slot, b)

    def test_down_count_limits_and_any_slot(self):
        for count in (1, 2):
            d = Driver(mode="down", count=count)
            d.model([3, 2], start_slot=3)
            self.assertEqual(d.keys, ["DOWN"]*(count-1))
            self.assertEqual(d.saved, [("0", 3), ("1", 2)][:count])
            self.assertEqual(d.walk.reason, "count_limit")

    def test_all_count_one_saves_3_or_4_no_return(self):
        for top in (2, 3):
            d = Driver(count=1)
            d.model([top])
            self.assertEqual(d.keys, ["RIGHT"]*top)
            self.assertEqual(d.walk.saved, top+1)

    def test_all_boundary_4_then_3_no_extra_input(self):
        catalog = set()
        for iteration in range(2):
            d = Driver(count=3, catalog=catalog)
            d.model([3, 2], folder=True)
            self.assertEqual(d.keys, ["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN"]
                             + ["RIGHT"]*2 + ["LEFT"]*2 + ["DOWN"])
            self.assertEqual(d.walk.reason, "folder_boundary")
            self.assertEqual(d.walk.songs, 2)
            self.assertEqual(d.walk.last_confirmed.slot, 2)  # not NOV or folder
            self.assertEqual((d.walk.saved, d.walk.duplicates), (7, 0) if not iteration else (0, 7))
            before = list(d.keys), list(d.saved)
            d.hold(FOLDER, 100)
            self.assertEqual((d.keys, d.saved), before)

    def test_down_and_all_boundary_both_top_variants(self):
        for top in (2, 3):
            for mode in ("down", "all"):
                catalog = set()
                for iteration in range(2):
                    with self.subTest(top=top, mode=mode, iteration=iteration):
                        d = Driver(mode=mode, count=2, catalog=catalog)
                        d.model([top], folder=True)
                        keys = ["DOWN"] if mode == "down" else ["RIGHT"]*top+["LEFT"]*top+["DOWN"]
                        self.assertEqual(d.keys, keys)
                        self.assertEqual(d.walk.reason, "folder_boundary")
                        count = 1 if mode == "down" else top+1
                        self.assertEqual((d.walk.saved, d.walk.duplicates),
                                         (count, 0) if iteration == 0 else (0, count))

    def test_transient_folder_then_normal_song(self):
        d = Driver(mode="down", count=2)
        d.model([3, 2], transient_blank=True)
        self.assertEqual(d.keys, ["DOWN"])
        self.assertEqual(d.walk.reason, "count_limit")

    def test_same_art_new_song_allowed_by_both_titles(self):
        d = Driver(mode="down")
        d.hold(song("A", art=7), 10)
        self.assertEqual(d.keys, ["DOWN"])
        d.hold(song("B", art=7), 10)
        self.assertEqual(d.walk.saved, 2)
        self.assertEqual(d.walk.reason, "count_limit")
        self.assertEqual(d.walk.adjacency_warnings, 1)

    def test_ambiguous_song_change_despite_new_jacket_stops(self):
        d = Driver(mode="down")
        d.hold(song("A", art=7), 10)
        with self.assertRaises(Halt):
            # Same title identity but a different jacket; this cannot count.
            d.hold(song("A", art=9), 10)
        self.assertEqual(d.keys, ["DOWN"])
        self.assertEqual(d.walk.saved, 1)

    def test_adjacency_mismatch_stops(self):
        d = Driver(mode="down")
        d.hold(song("A", adjacent=Sig("B", 0, 0)), 10)
        with self.assertRaisesRegex(Halt, "adjacent"):
            d.hold(song("C"), 10)
        self.assertEqual(d.keys, ["DOWN"])
        self.assertEqual(d.walk.saved, 1)

    def test_wrap_stops_without_repeating_song(self):
        d = Driver(mode="down", count=3)
        with self.assertRaisesRegex(Halt, "earlier song"):
            d.model([2, 3], wrap=True)
        self.assertEqual(d.keys, ["DOWN", "DOWN"])
        self.assertEqual(d.walk.saved, 2)

    def test_all_wrong_slot_level_or_title_stops(self):
        for ob in (song(slot=2), song(slot=1, top=2), song("B", slot=1)):
            with self.subTest(ob=ob):
                d = Driver()
                d.hold(song(), 10)
                with self.assertRaises(Halt):
                    d.hold(ob, 10)
                self.assertEqual(d.keys, ["RIGHT"])
                self.assertEqual(d.walk.saved, 1)

    def test_wrong_return_stops(self):
        d = Driver()
        for slot in (0, 1, 2, 3):
            d.hold(song(slot=slot), 10)
        self.assertEqual(d.keys, ["RIGHT"]*3 + ["LEFT"])
        with self.assertRaisesRegex(Halt, "return"):
            d.hold(song(slot=2, art=99), 10)
        self.assertEqual(d.walk.saved, 4)


class Safety(unittest.TestCase):
    def test_invalid_count_and_all_requires_nov(self):
        for count in (0, -1, 1001, True):
            with self.assertRaises(Halt):
                Route("all", count)
        d = Driver()
        with self.assertRaisesRegex(Halt, "NOV"):
            d.hold(song(slot=1))
        self.assertEqual(d.keys, [])

    def test_initial_folder_and_sideways_folder(self):
        d = Driver()
        with self.assertRaises(Halt):
            d.hold(FOLDER)
        self.assertEqual((d.keys, d.saved), ([], []))
        d = Driver()
        d.hold(song(), 10)
        with self.assertRaises(Halt):
            d.hold(FOLDER)
        self.assertEqual(d.keys, ["RIGHT"])

    def test_pending_recheck_unknown_folder_song_change_slot_change(self):
        for ob in (UNKNOWN, FOLDER, song("B"), song(slot=1)):
            d = Driver(mode="down")
            d.until_saved(song())
            self.assertEqual(d.keys, [])
            with self.assertRaises(Halt):
                d.frame(ob)
            self.assertIsNone(d.walk.pending)
            d.hold(song())
            self.assertEqual(d.keys, [])

    def test_cached_and_pre_arm_frames_not_counted(self):
        d = Driver(mode="down")
        for _ in range(5):
            d.frame(song(), dt=.1, sequence=1, stamp=0.)
        self.assertFalse(d.saved)
        d.frame(song(), dt=.1)
        stamp, seq = d.clock.now, d.sequence
        for _ in range(9):
            d.frame(song(), dt=.1, sequence=seq, stamp=stamp)
        self.assertFalse(d.saved)
        with self.assertRaisesRegex(Halt, "stalled"):
            d.frame(song(), dt=.5, sequence=seq, stamp=stamp)
        self.assertFalse(d.keys)

    def test_regressed_sequence_or_timestamp_stops(self):
        for kind in ("sequence", "time", "generation"):
            d = Driver(mode="down")
            d.frame(song())
            with self.assertRaises(Halt):
                d.frame(song(), sequence=0 if kind == "sequence" else None,
                        stamp=.11 if kind == "time" else None,
                        generation=2 if kind == "generation" else 1)
            self.assertFalse(d.keys)

    def test_generation_or_geometry_change_before_key(self):
        for generation, geometry in ((2, (1080, 1920, 0)), (1, (1920, 1080, 90))):
            d = Driver(mode="down")
            d.until_saved(song())
            with self.assertRaises(Halt):
                d.frame(song(geometry=geometry), generation=generation)
            self.assertEqual(d.keys, [])

    def test_disconnect_does_not_restart(self):
        d = Driver(mode="down")
        d.until_saved(song())
        with self.assertRaises(Halt):
            d.walk.disconnect()
        d.hold(song())
        self.assertEqual(d.keys, [])

    def test_save_failure_or_no_confirmed_outcome(self):
        d = Driver(mode="down")
        d.fail_save = OSError("disk full")
        with self.assertRaises(OSError):
            d.hold(song())
        self.assertEqual((d.walk.songs, d.walk.saved, d.keys), (0, 0, []))
        d = Driver(mode="down")
        d.save = Mock(return_value=None)
        with self.assertRaisesRegex(Halt, "durable"):
            d.hold(song())
        self.assertEqual(d.keys, [])

    def test_saved_requires_fresh_acquisition_strictly_after_callback(self):
        d = Driver(mode="down")
        original = d.save

        def slow_save(ob):
            result = original(ob)
            d.clock.now += .15
            return result

        d.save = slow_save
        d.until_saved(song())
        # This frame is acquired during save; do not send despite new sequence.
        d.frame(song(), stamp=d.clock.now-.05)
        self.assertEqual(d.keys, [])
        d.frame(song())
        self.assertEqual(d.keys, ["DOWN"])

    def test_unknown_after_down_timeout_sends_no_retry(self):
        d = Driver(mode="down")
        d.hold(song(), 10)
        with self.assertRaisesRegex(Halt, "indeterminate"):
            d.hold(UNKNOWN, 60)
        self.assertEqual(d.keys, ["DOWN"])

    def test_ignored_key_single_attempt(self):
        d = Driver(mode="down")
        with self.assertRaisesRegex(Halt, "timeout"):
            d.hold(song(), 70)
        self.assertEqual(d.keys, ["DOWN"])
        self.assertEqual(d.walk.saved, 1)

    def test_stop_before_press_and_interrupt_after_press(self):
        d = Driver(mode="down")
        d.until_saved(song())
        d.walk.stop("F9 stop")
        self.assertIsNone(d.walk.route.waiting)
        with self.assertRaises(Halt):
            d.walk.route.step(song())
        d.hold(song())
        self.assertEqual(d.keys, [])
        d = Driver(mode="down")
        d.taps = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            d.hold(song(), 10)
        self.assertEqual(d.walk.reason, "Ctrl+C")
        d.hold(song())
        self.assertEqual(d.keys, ["DOWN"])


class WindowsKeyContract(unittest.TestCase):
    @staticmethod
    def fake():
        win = object.__new__(Win)
        win.target = (1, 2)
        win._image_path = "C:/game/sv6c.exe"
        win.foreground = Mock(return_value=win.target)
        win.process_path = Mock(return_value=win._image_path)
        win.pressed = lambda _: False
        win.Input = lambda: SimpleNamespace(data=SimpleNamespace(ki=SimpleNamespace()))
        win.c = SimpleNamespace(byref=lambda x: x, sizeof=lambda _: 40)
        win.u = Mock()
        win.u.SendInput.return_value = 1
        return win

    @patch("tools.select_collection_route.time.sleep")
    def test_paired_arrow_events(self, sleep):
        win = self.fake()
        for key, scan in (("DOWN", 80), ("LEFT", 75), ("RIGHT", 77)):
            win.u.reset_mock()
            win.tap(key)
            events = [c.args[1].data.ki for c in win.u.SendInput.call_args_list]
            self.assertEqual([(e.scan, e.flags) for e in events], [(scan, 9), (scan, 11)])
        self.assertEqual(sleep.call_count, 3)

    def test_focus_f9_modifier_and_executable_rechecked(self):
        for kind in ("focus", "f9", "modifier", "exe", "held_f8", "unsupported"):
            win = self.fake()
            if kind == "focus":
                win.foreground.return_value = (3, 4)
            elif kind == "f9":
                win.pressed = lambda k: k == win.F9
            elif kind == "modifier":
                win.pressed = lambda k: k == 0x11
            elif kind == "held_f8":
                win.pressed = lambda k: k == win.F8
            elif kind == "exe":
                win.process_path.return_value = "C:/other/sv6c.exe"
            with self.assertRaises(Halt):
                win.tap("ENTER" if kind == "unsupported" else "DOWN")
            win.u.SendInput.assert_not_called()

    def test_arm_requires_explicit_f8_and_correct_process(self):
        win = self.fake()
        win.disarm()
        with self.assertRaises(Halt):
            win.arm()
        win.pressed = lambda k: k == win.F8
        win.process_path.return_value = "C:/other.exe"
        with self.assertRaises(Halt):
            win.arm()
        win.process_path.return_value = "C:/game/sv6c.exe"
        win.arm()
        with self.assertRaises(Halt):
            win.tap("DOWN")
        win.u.SendInput.assert_not_called()

    def test_press_exception_still_releases(self):
        win = self.fake()
        win.u.SendInput.side_effect = [KeyboardInterrupt(), 1]
        with self.assertRaises(KeyboardInterrupt):
            win.tap("DOWN")
        self.assertEqual(win.u.SendInput.call_args_list[-1].args[1].data.ki.flags, 11)

    @patch("tools.select_collection_route.time.sleep", side_effect=KeyboardInterrupt)
    def test_hold_interrupted_still_releases(self, _sleep):
        win = self.fake()
        with self.assertRaises(KeyboardInterrupt):
            win.tap("LEFT")
        self.assertEqual([c.args[1].data.ki.flags for c in win.u.SendInput.call_args_list],
                         [9, 11])

    @patch("tools.select_collection_route.time.sleep")
    def test_release_failure_retries_release_only(self, _sleep):
        win = self.fake()
        win.u.SendInput.side_effect = [1, 0, 1]
        win.tap("RIGHT")
        self.assertEqual([c.args[1].data.ki.flags for c in win.u.SendInput.call_args_list],
                         [9, 11, 11])


if __name__ == "__main__":
    unittest.main()
