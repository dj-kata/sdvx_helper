"""PR6 end-to-end generated fixtures, using real detector/catalog/route/PR4/5."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo
from tools import select_propose as proposal
from tools import select_register as register
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, Sample, run_auto, run_manual, run_images, main
from tools.select_collection_review import review_round
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame, traversal


def quiet(_):
    pass


class GeneratedBoundary(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.base)
        self.cal = self.base / "calibration.json"
        self.detector = cap.Detector(cap.load_calibration(self.cal))
        self.root = self.base / "collection"

    def test_all_count_two_and_resume_full_boundary(self):
        for pack in (False, True):
            with self.subTest(pack=pack):
                root = self.base / ("pack" if pack else "all")
                with cap.Catalog(root) as c:
                    w, keys = traversal(self.detector, c, "all", 2, pack=pack, log=quiet)
                    self.assertEqual(keys, ["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN"] + ["RIGHT"]*2)
                    self.assertEqual((w.reason, w.songs, w.saved, len(c.paths)),
                                     ("count_limit", 2, 7, 7))
                with cap.Catalog(root) as c:
                    w, keys = traversal(self.detector, c, "all", 3, pack=pack, log=quiet)
                    self.assertEqual(keys, ["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN"] +
                                     ["RIGHT"]*2 + ["LEFT"]*2 + ["DOWN"])
                    self.assertEqual((w.reason, w.songs, w.saved, w.duplicates, len(c.paths)),
                                     ("folder_boundary", 2, 0, 7, 7))

    def test_all_first_run_boundary_reverse(self):
        with cap.Catalog(self.root) as c:
            w, keys = traversal(self.detector, c, "all", 3, True, log=quiet)
            self.assertEqual(keys, ["LEFT"]*3 + ["RIGHT"]*3 + ["DOWN"] +
                             ["LEFT"]*2 + ["RIGHT"]*2 + ["DOWN"])
            self.assertEqual((w.reason, w.saved, len(c.paths)), ("folder_boundary", 7, 7))

    def test_down_bounds_and_fresh_folder(self):
        for count in (1, 2, 3):
            with cap.Catalog(self.base / str(count)) as c:
                w, keys = traversal(self.detector, c, "down", count, log=quiet)
                self.assertEqual(keys, ["DOWN"] * min(count-1, 2))
                self.assertEqual(w.saved, min(count, 2))
                self.assertEqual(w.reason, "folder_boundary" if count == 3 else "count_limit")

    def test_review_round_and_isolated_pr1_roundtrip(self):
        with cap.Catalog(self.root) as c:
            w, _ = traversal(self.detector, c, "down", 1, log=quiet)
            self.assertEqual(w.saved, 1)
        rounds = self.base / "rounds"
        a, first, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        src = next(iter(a.rows))
        master, charts, _ = proposal.load_master()
        key = next(k for k, c in charts.items() if c["slot"] == "nov" and
                   tuple(master["titles"][c["song"]][3:7]) == demo.LEVELS)
        a.decide(src, key, "approved", manual=True, stable_normal=True, reason="generated fixture")
        a.save()
        b, same, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertEqual(same, first)
        self.assertTrue(resumed)
        self.assertEqual(a.decisions, b.decisions)
        dest = self.base / "isolated-pr1"
        exported = b.export(dest)
        with redirect_stdout(io.StringIO()):
            register.run(b.inputs.root, dest)
        ledger = b.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "verified_registration", ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["normal_approved"], 1)
        missing = register.read(dest / "missing.json")
        k = next(iter(missing))
        share = self.base / "assignment"
        self.assertEqual(b.write_assignment(share, export_path=dest/"export.json",
                         registration=dest, selected=[k]), [k])
        self.assertEqual(register.read(share/"assignment.json"), {k: missing[k]})
        # Source meta replacement creates a new unapproved round; old copy
        # retains exact original content and decisions.
        old_meta = first/"captures"/src/"meta.json"
        before = old_meta.read_bytes()
        path = self.root/src/"meta.json"
        meta = json.loads(path.read_text(encoding="utf8"))
        meta["comment"] = "changed fixture"
        path.write_text(json.dumps(meta), encoding="utf8")
        c, newer, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertNotEqual(first, newer)
        self.assertFalse(resumed)
        self.assertEqual(c.decisions, {})
        self.assertEqual(old_meta.read_bytes(), before)

    def test_review_same_name_image_replacement_added_removed_and_snapshot_tamper(self):
        with cap.Catalog(self.root) as c:
            traversal(self.detector, c, "down", 1, log=quiet)
        rounds = self.base/"rounds"
        a, p, _ = review_round(self.root, rounds, self.cal, status=quiet)
        src = next(iter(a.rows))
        orig = self.root/src/"jacket.png"
        demo.jacket(9001).save(orig)
        b, q, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        self.assertNotEqual(q, p)
        with cap.Catalog(self.root) as c:
            traversal(self.detector, c, "down", 2, log=quiet)
        c, r, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        self.assertGreater(len(c.rows), len(b.rows))
        # Delete only this artificial fixture from the original collection.
        import shutil
        shutil.rmtree(self.root/src)
        d, s, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        self.assertNotIn(src, d.rows)
        other = next(iter(d.rows))
        demo.jacket(444).save(s/"captures"/other/"jacket.png")
        with self.assertRaises(ValueError):
            d.inputs.revalidate()
        e, t, resumed = review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        self.assertNotEqual(t, s)
        self.assertEqual(e.decisions, {})

    def test_review_refuses_overlap(self):
        with cap.Catalog(self.root) as c:
            traversal(self.detector, c, "down", 1, log=quiet)
        for destination in (self.root/"reviews", self.root, self.cal.parent):
            with self.assertRaises(ValueError):
                review_round(self.root, destination, self.cal, status=quiet)


class FakeClock:
    now = 0.
    def __call__(self):
        return self.now
    def sleep(self, dt):
        self.now = round(self.now + dt, 6)


class Source:
    def __init__(self, clock, *, folder=False):
        self.clock, self.folder = clock, folder
        self.song = self.slot = 0
        self.generation = 1
        self.cache = {}
    def poll(self):
        index = self.song, self.slot
        if index not in self.cache:
            self.cache[index] = frame(min(self.song, 2), self.slot,
                                      folder=self.folder or self.song >= 2)
        return Sample(self.cache[index], self.generation, round(20*self.clock.now), self.clock.now,
                      sender_new=True)


class Keys:
    F8, F9 = 0x77, 0x78
    def __init__(self, source, clock, *, hold=False, focus_loss=None):
        self.source, self.clock = source, clock
        self.hold, self.focus_loss = hold, focus_loss
        self.armed, self.taps = False, []
    def pressed(self, key):
        if key == self.F9:
            return self.clock.now > (2.5 if self.hold or self.source.folder else 60)
        return 0.9 <= self.clock.now < 1.15 or self.hold
    def arm(self):
        self.armed = True
    def check(self):
        if self.focus_loss and self.clock.now >= self.focus_loss:
            raise Halt("focus lost")
        if not self.armed:
            raise Halt("not armed")
    def tap(self, key):
        self.check()
        self.taps.append(key)
        if key == "DOWN":
            self.source.song += 1
        elif key == "RIGHT":
            self.source.slot += 1
        else:
            self.source.slot -= 1
    def disarm(self):
        self.armed = False


class DriverEntry(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.base)
        self.detector = cap.Detector(cap.load_calibration(self.base/"calibration.json"))

    def test_live_entry_explicit_release_and_count_limit(self):
        clock = FakeClock()
        source = Source(clock)
        win = Keys(source, clock)
        with cap.Catalog(self.base/"captures") as c:
            rec = Recorder(c, "all", "mock", log=quiet)
            result = run_auto(source, self.detector, rec, win, mode="all", count=2,
                              clock=clock, sleep=clock.sleep, log=quiet)
            self.assertEqual(result, 0)
            self.assertEqual(win.taps, ["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN"] + ["RIGHT"]*2)
            self.assertEqual(len(c.paths), 7)
            self.assertEqual(c.progress["stop_reason"], "count_limit")

    def test_held_start_and_initial_folder_never_arm(self):
        for folder, hold in ((True, False), (False, True)):
            clock = FakeClock()
            source = Source(clock, folder=folder)
            win = Keys(source, clock, hold=hold)
            with cap.Catalog(self.base/f"captures-{folder}") as c:
                rec = Recorder(c, "down", "mock", log=quiet)
                with self.assertRaises(Halt):
                    run_auto(source, self.detector, rec, win, mode="down", count=2,
                             clock=clock, sleep=clock.sleep, log=quiet)
                self.assertEqual(win.taps, [])
                self.assertEqual(c.paths, [])

    def test_focus_loss_after_arm_never_sends(self):
        clock = FakeClock()
        source = Source(clock)
        win = Keys(source, clock, focus_loss=1.5)
        with cap.Catalog(self.base/"captures") as c:
            rec = Recorder(c, "down", "mock", log=quiet)
            with self.assertRaises(Halt):
                run_auto(source, self.detector, rec, win, mode="down", count=2,
                         clock=clock, sleep=clock.sleep, log=quiet)
            self.assertEqual(win.taps, [])
            self.assertIn("focus lost", c.progress["stop_reason"])

    def test_disconnect_during_arm_before_first_capture(self):
        clock = FakeClock()
        source = Source(clock)
        win = Keys(source, clock)
        poll = source.poll
        source.poll = lambda: None if clock.now >= 1.0 else poll()
        with cap.Catalog(self.base/"captures") as c:
            rec = Recorder(c, "down", "mock", log=quiet)
            with self.assertRaises(Halt):
                run_auto(source, self.detector, rec, win, mode="down", count=2,
                         clock=clock, sleep=clock.sleep, log=quiet)
            self.assertEqual(win.taps, [])
            self.assertEqual(c.paths, [])

    def test_newer_conflicting_acquisition_between_save_and_send(self):
        clock = FakeClock()
        source = Source(clock)
        win = Keys(source, clock)
        original = source.poll
        with cap.Catalog(self.base/"captures") as c:
            rec = Recorder(c, "down", "mock", log=quiet)
            last = [-1., 0]
            changed = frame(1, 0)
            def poll():
                if last[0] == clock.now:
                    last[1] += 1
                else:
                    last[:] = [clock.now, 1]
                sample = original()
                # Latest-sample race after the ordinary loop observation
                # and before the first arrow. No focus manipulation or input.
                if rec.saved and last[1] >= 2:
                    return Sample(changed, sample.generation, sample.sequence+1, sample.at, sender_new=True)
                return sample
            source.poll = poll
            with self.assertRaises(Halt):
                run_auto(source, self.detector, rec, win, mode="down", count=2,
                         clock=clock, sleep=clock.sleep, log=quiet)
            self.assertEqual(rec.saved, 1)
            self.assertEqual(len(c.paths), 1)
            self.assertEqual(win.taps, [])

    def test_manual_folder_never_saved_then_song_once(self):
        clock = FakeClock()
        source = Source(clock, folder=True)
        original_sleep = clock.sleep
        def sleep(dt):
            original_sleep(dt)
            if clock.now >= 1.1:
                source.folder = False
                source.cache.clear()
        with cap.Catalog(self.base/"captures") as c:
            rec = Recorder(c, "manual", "mock", log=quiet)
            self.assertEqual(run_manual(source, self.detector, rec, once=True,
                clock=clock, sleep=sleep, stop=lambda: clock.now > 4., log=quiet), 0)
            self.assertEqual(len(c.paths), 1)
            self.assertEqual(c.progress["stop_reason"], "manual_once")

    def test_manual_image_has_no_key_sender(self):
        image = self.base/"still.png"
        frame().save(image)
        with patch("tools.select_collection_route.Win", side_effect=AssertionError("real keys")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--input", str(image), "--out", str(self.base/"captures"),
                                  "--calibration", str(self.base/"calibration.json"), "--once"]), 0)
        self.assertEqual(len(list((self.base/"captures").glob("chart_*"))), 1)

    def test_simulation_never_constructs_real_keys(self):
        with patch("tools.select_collection_route.Win", side_effect=AssertionError("real keys")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--mode", "All", "--count", "3", "--simulate"]), 0)
