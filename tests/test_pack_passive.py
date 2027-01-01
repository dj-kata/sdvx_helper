"""Generated-only PackCollector manual sessions. Never use real keyboard APIs."""
from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image
import numpy as np

from tools import pack_archive as arc, pack_collector as pack, pack_input, pack_manual
from tools import select_collection as route, select_collection_capture as cap
from tools.pack_simulation import ManualSender, demo, exercise_manual, frame


class Passive(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.assets = self.root / "assets"
        demo.generate(self.assets)
        self.cal = cap.load_calibration(self.assets / "calibration.json")
        self.enterContext(redirect_stdout(StringIO()))
        self.auto = self.enterContext(patch.object(route, "run_auto", side_effect=AssertionError))
        self.send = self.enterContext(patch.object(pack.Win, "tap", side_effect=AssertionError))
        self.notes = self.enterContext(patch.object(pack_manual.Sound, "play"))

    def tearDown(self):
        self.auto.assert_not_called()
        self.send.assert_not_called()

    def play(self, frames, error=None, sender=ManualSender):
        game = sender(frames)
        detector = pack.ReadyDetector(self.cal, lambda _: None)
        monitor = pack.Monitor("a"*40, pack_input.Settings(mode="manual"))
        poll = game.poll
        if error:
            game.poll = lambda: error(game, poll) if game.index else poll()
        root = Path(self.enterContext(TemporaryDirectory()))
        with pack.PackCatalog(root / "originals") as catalog:
            rec = pack.PackRecorder(catalog)
            result = pack.collect(pack.GuardedFeed(game, detector, game), detector, rec, game,
                                  monitor=monitor, sleep=game.sleep, clock=lambda: game.now)
            self.assertEqual(game.attempts, 0)
            self.assertFalse(game.armed)
            monitor.write(root)
            self.assertIn("keys: 0", (root / "diagnostics.txt").read_text(encoding="utf-8-sig"))
            return result, monitor.manual, rec.songs

    def test_passive_config(self):
        ini = self.root / pack_input.NAME
        ini.write_bytes(pack_input.TEMPLATE)
        self.assertEqual(pack_input.load(self.root).mode, "auto")
        ini.write_text("[Collection]\nMode=manual\nSoundEnabled=false")
        opt = pack_input.load(self.root)
        self.assertEqual((opt.mode, opt.sound_enabled), ("manual", False))
        for bad in ("Mode=Manual", "Mode=manual\nMode=auto", "SoundEnabled=1", "sound=true"):
            ini.write_text("[Collection]\n" + bad)
            with self.assertRaises(ValueError):
                pack_input.load(self.root)
        win = object.__new__(pack.PackWin)
        win.settings = opt
        with self.assertRaises(pack.Halt):
            win.tap("RIGHT")
        win.target, win._image_path = (1, 2), "sv6c.exe"
        win.foreground = lambda: win.target
        win.process_path = lambda _: win._image_path
        win.pressed = lambda key: key in range(0x25, 0x29)
        win.check()

    def test_frozen_scenario_and_tamper(self):
        archive = exercise_manual(self.root / "manual", self.assets)
        with ZipFile(archive) as z:
            files = {n: z.read(n) for n in z.namelist()}
        self.assertEqual(len(files), 43)
        self.assertTrue(all(n == "manifest.json" or Path(n).name in arc._NAMES for n in files))
        key = "captures/chart_00001/meta.json"
        for index, bad in enumerate(({"manual_song": 2}, {"stable_ms": 599}, {"stable_frames": 2},
                                     {"collection_mode": "all"}, {"quality_origin": "DOWN"})):
            dest = self.root / f"bad{index}.zip"
            data = json.loads(files[key])
            data["source"].update(bad)
            with ZipFile(dest, "x") as z:
                for n, value in files.items():
                    z.writestr(n, arc._encode(data) if n == key else value)
            with self.assertRaises(ValueError):
                arc.verify(dest)
        self.assertEqual([call.args[0] for call in self.notes.call_args_list],
                         ["chart", "chart", "chart", "song", "chart", "chart", "song", "end"])

    def test_reverse_and_duplicates(self):
        time = [(0, 3, 5), (0, 2, .4), (0, 1, 1.1), (0, 3, 1.1), (0, 2, 1.1), (0, 0, 1.1)]
        result, session, songs = self.play(time)
        self.assertEqual((result, session.duplicates, songs), ("manual_observed", 1, [1]*4))
        self.assertEqual(list(session.seen), [3, 1, 2, 0])

    def test_missing_and_return(self):
        result, session, songs = self.play([(0, 0, 1.1), (0, 2, 1.1), (1, 0, 1.1)])
        self.assertEqual((result, session.boundary, songs), ("manual_boundary", "incomplete", [1, 1]))
        self.assertIn("ADV", session.missing)
        self.assertEqual(self.notes.call_args.args[0], "warning")
        self.assertEqual(self.play([(0, 1, 1.1)])[0], "manual_partial")
        steps = [(0, i, 1.1) for i in range(4)] + [(1, i, 1.1) for i in range(3)] + [(0, 2, 1.1)]
        self.assertEqual(self.play(steps)[1].boundary, "return")

    def test_loss_and_switching(self):
        def focus(game, poll):
            raise pack.Halt("game lost focus")

        def frozen(game, poll):
            return replace(poll(), at=0)

        def blank(game, poll):
            return replace(poll(), image=Image.new("RGB", cap.SIZE))

        def rollback(game, poll):
            return replace(poll(), sequence=0)

        for inject, reason in ((focus, "focus"), (frozen, "lost"), (blank, "screen"),
                               (rollback, "lost"), (lambda *_: None, "disconnect")):
            with self.subTest(reason=reason):
                result, session, songs = self.play([(0, 2, 1.1), (0, 1, 2)], inject)
                self.assertEqual((result, songs), (reason, [1]))

        def transient(game, poll):
            sample = poll()
            if game.now >= game.due-1:
                return sample
            image = sample.image.copy()
            box = (cap.BOXES["levels"] if game.now < game.due-1.4 else cap.BOXES["jacket"])
            image.paste("black", box)
            return replace(sample, image=image)
        self.assertEqual(self.play([(0, 1, 1.1), (0, 2, 1.8)], transient)[2], [1, 1])

    def test_storage_failure(self):
        with patch.object(pack.PackCatalog, "save", side_effect=OSError):
            self.assertEqual(self.play([(0, 0, 1.2)])[0], "error")
        self.assertEqual([c.args[0] for c in self.notes.call_args_list], ["end"])

    def test_audio_failure(self):
        sound = pack_manual.Sound(True)
        with patch.dict("sys.modules", {"winsound": None}):
            sound._play("chart", 0, 0)
        self.assertEqual(sound.failures, 1)

    def test_same_jacket_and_levels_ambiguous(self):
        detector = cap.Detector(self.cal)
        first = detector.observe(frame(0, 0, pack=True))
        second = detector.observe(frame(1, 0, pack=True))
        session = pack_manual.Session(False)
        session.begin(0)
        session.group(first)
        session.seen = dict.fromkeys(range(4), first.sig)
        session.groups[-1][1].append(first.sig)
        session.state = "WAIT_NEXT"
        session.begin(0)
        other = replace(second, levels=first.levels, sig=replace(second.sig, jacket=first.sig.jacket))
        session.group(other)
        self.assertEqual(len(session.anchors), 2)
        uncertain = replace(first.sig, titles=(first.sig.titles[0], *second.sig.titles[1:]))
        with self.assertRaises(pack.Halt):
            session.group(replace(first, sig=uncertain))
        self.assertEqual(session.uncertain, 1)

    def test_scale(self):
        # Reuse decoded synthetic panels, vary both titles per song. Exercise
        # the actual stability, grouping and notices with an in-memory sink.
        detector = cap.Detector(self.cal)
        states = [[detector.observe(frame(j, i, pack=True)) for i in range(4-j)] for j in (0, 1)]
        for count in (5, 8, 60):
            session = pack_manual.Session(False)
            rec = Mock(saved=0)
            t = 0
            for song in range(count):
                session.begin(t*.25)
                title, right = demo.title_images(423 + song)
                title.paste("black", (175, 0, title.width, title.height))
                right.paste("black", (190, 0, right.width, right.height))
                for state in states[int(count != 5 and song in (1, 3))]:
                    parts = dict(state.parts, title=title, title_right=right)
                    ob = replace(state, parts=parts, sig=cap.Signature.make(parts))
                    for _ in range(5):
                        t += 1
                        sample = route.Sample(None, 1, t, t*.25, True)
                        session.accept(ob, sample, rec, Mock(), lambda: sample.at)
            self.assertEqual((len(session.anchors), session.saved), (count, count*4-(0 if count == 5 else 2)))
            self.assertEqual(rec.catalog.save.call_count, session.saved)

    def test_explicit_scroll_evidence_and_non_evidence(self):
        det = cap.Detector(self.cal)
        a = det.observe(frame(0, 0, pack=True))
        b = det.observe(frame(1, 0, pack=True))
        for panes in ((0,), (2,), (0, 2)):
            signatures = []
            for ob in (a, b):
                masks = [x.copy() for x in ob.sig.titles]
                for i in panes:
                    masks[i][:, -1] = 255  # right overlay or clipped text
                    if i == 0:
                        masks[i][:, 0] = 255
                signatures.append(replace(ob.sig, titles=tuple(masks)))
            first, second = signatures
            self.assertFalse(pack_manual.different(first, second))
            group = [(a.levels, [first])]
            self.assertIn(pack_manual.explicit_boundary(group, second, b.levels),
                          pack_manual.ACCEPTED_BOUNDARIES)
            # Shared jacket is not an identity. Even equal levels and artist
            # can pass with two corroborating title panes, one non-clipped.
            shared = replace(second, jacket=first.jacket,
                             titles=(second.titles[0], first.titles[1], second.titles[2]))
            code = pack_manual.explicit_boundary(group, shared, a.levels)
            self.assertEqual(code, "ambiguous" if len(panes) == 2 else "title_and_corroboration")
            # Same song, same artist, shifted view. A broad retained overlap
            # is not positive evidence of another song.
            shifted = replace(first, exact_key=b"shift", titles=(
                np.roll(first.titles[0], 70, axis=1), first.titles[1],
                np.roll(first.titles[2], 70, axis=1)))
            self.assertNotIn(pack_manual.explicit_boundary(group, shifted, a.levels),
                             pack_manual.ACCEPTED_BOUNDARIES)
        different_slot = det.observe(frame(0, 2, pack=True))
        self.assertEqual(pack_manual.explicit_boundary([(a.levels, [a.sig])],
                         different_slot.sig, a.levels), "same")

    def test_wait_next_only_f8_and_same_again(self):
        first = [(0, i, 1.1) for i in range(4)]
        # Next selection without F8 remains untouched, including the same
        # difficulty selected on the next song.
        result, session, songs = self.play(first + [(1, 3-1, 1.6, False)])
        self.assertEqual((result, songs, session.f9_state), ("manual_partial", [1]*4, "WAIT_NEXT"))
        # Same-song F8 (other slot) cannot begin another group; a subsequent
        # valid explicit start on an ADV succeeds.
        result, session, songs = self.play(first + [(0, 1, 1.3, True)]
                                           + [(1, i, 1.1) for i in (1, 2, 0)])
        self.assertEqual((result, songs), ("manual_observed", [1]*4+[2]*3))
        self.assertEqual((session.requests, session.accepted, session.same_rejected), (3, 2, 1))

    def test_f8_collecting_and_f9_after_pending_start(self):
        first = [(0, i, 1.1, i == 1) for i in range(4)]
        result, session, songs = self.play(first)
        self.assertEqual((result, songs, session.requests, session.accepted),
                         ("manual_observed", [1]*4, 2, 1))
        # F9 before F8's release/stability has produced a capture.
        result, session, songs = self.play(first + [(1, 1, .05, True)])
        self.assertEqual((result, songs), ("manual_partial", [1]*4))
        self.assertEqual(session.f9_state, "STARTING")

    def test_held_f8_through_completion_does_not_start_next(self):
        class Held(ManualSender):
            def pressed(self, key):
                if key == self.F8 and self.index in (3, 4):
                    return True
                return super().pressed(key)
        first = [(0, i, 1.1) for i in range(4)]
        result, session, songs = self.play(first + [(1, 2, 2, False)], sender=Held)
        self.assertEqual((result, songs, session.accepted), ("manual_partial", [1]*4, 1))

    def test_pre_release_frames_and_warning_rate(self):
        detector = cap.Detector(self.cal)
        ob = detector.observe(frame(0, 0, pack=True))
        session = pack_manual.Session(True)
        rec = Mock(saved=0)
        win = Mock()
        session.begin()
        for n in range(1, 6):
            sample = route.Sample(None, 1, n, n*.22, True)
            session.accept(ob, sample, rec, win, lambda: sample.at)
        session.release(1.1)
        rec.catalog.save.assert_not_called()
        for n in range(6, 11):
            sample = route.Sample(None, 1, n, n*.22, True)
            session.accept(ob, sample, rec, win, lambda: sample.at)
        self.assertEqual(session.saved, 1)
        self.notes.reset_mock()
        with patch.object(pack_manual.time, "monotonic", return_value=10):
            for _ in range(10):
                session.begin()
        self.assertEqual(self.notes.call_count, 1)
        self.assertEqual(session.accepted, 1)

    def test_v1_and_v2_boundary_markers(self):
        archive = exercise_manual(self.root / "manual", self.assets)
        manifest = arc.verify(archive)
        self.assertEqual(manifest["schema"], arc.MANUAL_SCHEMA)
        self.assertEqual([row["manual_start"] for row in manifest["captures"]],
                         ["F8"] + ["continuation"]*3 + ["F8"] + ["continuation"]*2)
        source = self.root / "manual" / "originals"
        # Originals are retained and ordered by actual acquisition sequence.
        paths = sorted(source.glob("chart_*"))
        marker = paths[0]/"meta.json"
        data = json.loads(marker.read_bytes())
        data["source"]["manual_start"] = "continuation"
        marker.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            arc.build(self.root, paths, "manual_observed", "f"*40, "c"*64, True, manual=True)
        for path in paths:
            meta = path/"meta.json"
            data = json.loads(meta.read_bytes())
            data["source"].pop("manual_start")
            meta.write_text(json.dumps(data))
        legacy = arc.build(self.root, paths, "manual_observed", "f"*40, "c"*64, True, manual=True)
        self.assertEqual(arc.verify(legacy)["schema"], arc.MANUAL_SCHEMA_V1)

    def test_live_export_and_zip_failure(self):
        for bad in (False, True):
            root = Path(self.enterContext(TemporaryDirectory()))
            game = ManualSender([(1, i, 1.1) for i in (1, 0, 2)])
            game.exclusive = nullcontext
            game.close = Mock()
            monitor = pack.Monitor("1"*40, pack_input.Settings(mode="manual"))
            monitor.destination = root
            run = pack.collect
            with patch.object(pack, "PackWin", return_value=game), patch.object(
                    route, "SpoutSource", return_value=game), patch.object(
                    pack, "collect", side_effect=lambda *a, **kw: run(
                        *a, **kw, sleep=game.sleep, clock=lambda: game.now)), (
                    patch.object(arc, "build", side_effect=OSError) if bad else nullcontext()):
                self.assertEqual(pack.live(root, self.cal, monitor.commit, monitor), int(bad))
            if bad:
                self.assertEqual(monitor.zip_status, "failed")
            else:
                self.assertEqual(monitor.output.parent.name, "提出用")
                self.assertTrue(monitor.output.name.startswith("manual-"))
                self.assertFalse(arc.verify(monitor.output)["complete"])

    def test_f9_with_foreground_loss(self):
        with patch.object(ManualSender, "verify_manual_target", side_effect=pack.Halt("game lost focus")):
            self.assertEqual(self.play([(1, i, 1.1) for i in range(3)])[0], "focus")

    def test_tied_manual_frames(self):
        def tie(game, poll):
            current = poll()
            if not hasattr(game, "prior"):
                game.prior = current
                return current
            if current.at-game.prior.at < .3:
                return replace(current, at=game.prior.at, image=Image.new("RGB", cap.SIZE))
            game.prior = current
            return current
        result, session, songs = self.play([(0, 1, 1.1), (0, 2, 1.1)], tie)
        self.assertEqual((result, songs), ("manual_partial", [1]))
