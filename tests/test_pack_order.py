"""No devices. Exercise the real image gate with a virtual receiver and key sink."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import math
import unittest

from PIL import Image
from tools import pack_archive

from tools import demo_select_propose as demo, pack_collector as pack
from tools.pack_simulation import _Sender, _TiedSender


class Start(_Sender):
    """The first publication after release reuses the arming timestamp."""
    def __init__(self, anomaly="recover"):
        super().__init__("normal")
        self.slot = 0
        self.anomaly = anomaly
        self.index = 0

    def pressed(self, key):
        return key == self.F8 and .1 <= self.now < .15

    def poll(self):
        current = super().poll()
        if not self.armed:
            self.base = current
            return current
        self.index += 1
        n, t = self.base.sequence, self.base.at
        if self.anomaly == "cache":
            return self.base
        if self.index == 1:
            return replace(self.base, sequence=n + (1 if self.anomaly == "recover" else 2))
        if self.anomaly == "recover":
            return current
        tied = replace(self.base, sequence=n + self.index + 1)
        if self.anomaly in ("stop", "focus"):
            self.stop_now = True
            return tied
        if self.anomaly == "disconnect":
            return None
        if self.anomaly == "missing":
            self.poll_reason, self.poll_generation = "sender_new_unconfirmed", 1
            return None
        if self.anomaly == "repeated":
            return tied
        if self.anomaly == "resume":
            return tied if self.index <= 4 else current
        if self.anomaly == "resize":
            return replace(tied, image=Image.new("RGB", (90, 160)))
        return {
            "back": replace(current, sequence=n + 1),
            "back_tied": replace(tied, sequence=n + 1),
            "conflict": replace(current, sequence=n + 2),
            "time": replace(tied, at=t - .001),
            "generation": replace(tied, generation=2),
            "proof": replace(tied, sender_new=False),
        }[self.anomaly]

    def check(self):
        super().check()
        if getattr(self, "stop_now", False):
            raise pack.Halt("F9 stop" if self.anomaly == "stop" else "game lost focus")


class Quantized(_Sender):
    """One clock for acquisition and timing; receiver phase and deterministic jitter."""
    def __init__(self, fps, tick_ms):
        self.fps, self.tick = fps, tick_ms / 1000
        self.previous = None
        self.tied = False
        self.ties = 0
        super().__init__("boundary")

    def quantize(self, t):
        return math.floor(t / self.tick) * self.tick

    def clock(self):
        return self.quantize(self.now)

    def poll(self):
        # Frame k arrives near k/fps. The poll can miss several publications.
        k = int(self.now * self.fps)
        def arrival(index):
            return (index + .37 + .19 * math.sin(1.7 * index)) / self.fps
        if arrival(k) > self.now:
            k -= 1
        k = max(0, k)
        if self.previous is not None and k == self.previous.sequence:
            return self.previous
        t = self.quantize(max(0, arrival(k)) if k else 0)
        image = super().poll().image
        self.tied = self.armed and self.previous is not None and t == self.previous.at
        if self.tied:
            self.ties += 1
        self.previous = pack.all_mode.Sample(image, 1, k, t, True)
        return self.previous

    def tap(self, key):
        if self.tied:
            raise AssertionError("tied input")
        super().tap(key)


class Wide(_TiedSender):
    def __init__(self, size, start, partial):
        self.wide = {}
        self.size, self.partial = size, partial
        super().__init__("normal")
        self.slot = start

    def poll(self):
        sample = super().poll()
        if self.keys and self.partial and len(self.keys) == 2:
            return None
        key = self.song, self.selected, self.last_tied
        if self.keys and len(self.keys) == 1 and sample.at - self.sent_at < .1:
            key = "black"
        if key not in self.wide:
            self.wide[key] = (Image.new("RGB", self.size) if key == "black" else
                              sample.image.transpose(Image.Transpose.ROTATE_90).resize(self.size))
        return replace(sample, image=self.wide[key])


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.root)
        self.cal = pack.cap.load_calibration(self.root / "calibration.json")

    def run_game(self, game):
        monitor = pack.Monitor()
        detector = pack.ReadyDetector(self.cal, lambda _: None)
        folder = Path(self.enterContext(TemporaryDirectory())) / "originals"
        with pack.cap.Catalog(folder) as catalog, redirect_stdout(StringIO()):
            rec = pack.PackRecorder(catalog, log=lambda _: None)
            reason = pack.collect(pack.GuardedFeed(game, detector, game), detector, rec, game,
                                  monitor=monitor, clock=getattr(game, "clock", lambda: game.now), sleep=game.sleep)
        self.assertFalse(game.armed)
        return reason, rec, monitor

    def test_first_publication_same_time(self):
        game = Start()
        reason, rec, monitor = self.run_game(game)
        self.assertEqual((reason, rec.reason, rec.saved, game.keys),
                         ("boundary", "folder_boundary", 7, ["RIGHT"]*3 + ["DOWN", "LEFT", "LEFT", "DOWN"]))
        self.assertEqual(monitor.order.skipped, 1)

    def test_skipped_high_water_and_stop_reasons(self):
        for case, code in {
            "back": "acquisition_sequence_backward",
            "back_tied": "acquisition_sequence_backward",
            "conflict": "acquisition_sequence_time_conflict",
            "time": "acquisition_timestamp_backward",
            "generation": "generation_changed",
            "resize": "frame_size_changed",
            "proof": "sender_new_missing",
            "missing": "sender_new_missing",
            "cache": "frame_stale",
            "repeated": "equal_timestamp_stalled",
            "disconnect": "spout_disconnected",
            "stop": "f9", "focus": "focus_lost",
        }.items():
            with self.subTest(case=case):
                game = Start(case)
                reason, rec, monitor = self.run_game(game)
                self.assertEqual(monitor.detail(), code)
                self.assertEqual((rec.saved, game.keys, monitor.confirmed), (0, [], False))
                self.assertLessEqual(game.now, 1.16)
                if case in ("back", "conflict", "back_tied", "time"):
                    d = monitor.order.diagnostics()
                    self.assertEqual(d["previous_sequence"], game.base.sequence + 2)
                    self.assertEqual(d["sequence_backward_count"], int(case.startswith("back")))
                    self.assertEqual(d["timestamp_backward_count"], int(case == "time"))
                    self.assertEqual(d["sequence_delta"], -1 if case.startswith("back")
                                     else 0 if case == "conflict" else 1)
                    if case == "time":
                        self.assertAlmostEqual(d["timestamp_delta_ms"], -1)

    def test_repeated_ties_and_private_diagnostics(self):
        game = Start("resume")
        reason, rec, m = self.run_game(game)
        self.assertEqual((reason, rec.saved), ("boundary", 7))
        self.assertEqual(m.order.longest, 4)
        self.assertEqual(m.order.skipped, 4)
        m.write(self.root)
        raw = (self.root / "diagnostics.txt").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        data = raw.decode("utf-8-sig")
        for expected in ("equal_timestamp_skipped: 4", "equal_timestamp_max_consecutive: 4",
                         "clock_name: monotonic", "clock_resolution_ms:", "clock_implementation:",
                         "reason_detail: folder_boundary"):
            self.assertIn(expected, data)
        self.assertNotIn(str(self.root), data)

    def test_quantized_collection(self):
        for tick in (1, 10, 15.625, 16, .0001):
            for fps in (30, 60, 120, 144, 240):
                with self.subTest(tick=tick, fps=fps):
                    game = Quantized(fps, tick)
                    reason, rec, m = self.run_game(game)
                    self.assertEqual((reason, rec.saved), ("boundary", 7))
                    self.assertEqual(game.keys, ["LEFT", "RIGHT", "RIGHT", "RIGHT",
                                                  "DOWN", "LEFT", "LEFT", "DOWN"])
                    self.assertEqual(m.order.skipped, game.ties)
                    self.assertEqual(len(rec.low_quality_captures), 1)
                    self.assertGreaterEqual(rec.low_quality_captures[0]["frame_ms"], 900)
                    times = [json.loads((p / "meta.json").read_bytes())["source"]["elapsed_ms"]
                             for p in rec.paths]
                    self.assertTrue(all(400 <= t <= 1000 for t in times))
                    self.assertGreaterEqual(game.clock() - m.key_at, .499999)
                    self.assertLessEqual(game.clock() - m.key_at, 1)
                    print("CLOCK_MATRIX", tick, fps, m.order.skipped, m.order.longest, flush=True)

    def test_sizes_and_partial(self):
        for size in ((1920, 1080), (2560, 1440)):
            for slot in (0, 3):
                for partial in (True, False):
                    with self.subTest(size=size, slot=slot, partial=partial):
                        game = Wide(size, slot, partial)
                        reason, rec, m = self.run_game(game)
                        self.assertEqual(reason, "disconnect" if partial else "boundary")
                        self.assertEqual(m.detector.geometry[3], 90)
                        self.assertGreater(m.recoveries, 0)
                        self.assertGreater(m.order.skipped, 0)
                        path = pack_archive.build(self.root, rec.paths, reason, "1"*40, "a"*64, True)
                        report = pack_archive.verify(path)
                        self.assertEqual(report["complete"], not partial)
                        self.assertEqual(report["charts"], 2 if partial else 7)
                        self.assertEqual(len(game.keys), 2 if partial else 7)

    def test_stalls_during_live_gates_never_commit_or_retry(self):
        for stage in ("pre_input", "boundary", "ui", "quality"):
            with self.subTest(stage=stage):
                game = _Sender("boundary" if stage == "quality" else "normal")
                poll = game.poll
                last = None
                frozen = None
                frozen_at = None

                def freeze():
                    nonlocal last, frozen, frozen_at
                    current = poll()
                    if not game.armed:
                        return current
                    if frozen is None:
                        if stage == "pre_input" and last is not None and last.at >= 1:
                            frozen = last
                        elif stage == "boundary" and game.song == 2 and round(current.at - game.sent_at, 6) >= .4:
                            frozen = current
                        elif stage == "ui" and game.keys:
                            frozen = replace(current, image=Image.new("RGB", current.image.size))
                        elif stage == "quality" and current.at >= 1.05:
                            frozen = current
                        if frozen is not None:
                            frozen_at = game.now
                            if stage != "pre_input":
                                return frozen
                    if frozen is not None:
                        # Real UI returns, but there is no new timestamp to prove it.
                        frozen = replace(frozen, sequence=frozen.sequence + 1, image=current.image)
                        return frozen
                    last = current
                    return current

                game.poll = freeze
                reason, rec, m = self.run_game(game)
                self.assertNotEqual(reason, "boundary")
                self.assertFalse(m.confirmed)
                self.assertEqual(m.detail(), "equal_timestamp_stalled")
                self.assertLessEqual(game.now - frozen_at, .36)
                self.assertEqual((rec.saved, len(game.keys)),
                                 {"pre_input": (1, 0), "boundary": (7, 8),
                                  "quality": (0, 0), "ui": (1, 1)}[stage])
                if stage == "ui":
                    self.assertEqual(m.recoveries, 0)
                if stage == "boundary":
                    self.assertEqual(m.blank_count, 1)

    def test_cached_token_cannot_mask_timestamp_conflict(self):
        from types import SimpleNamespace
        import numpy as np
        source = pack.all_mode.SpoutSource.__new__(pack.all_mode.SpoutSource)
        source.app = SimpleNamespace(processEvents=lambda: None)
        source.sender, source.cached = "test", None
        events = iter((1., 1.01))
        source.rx = SimpleNamespace(latest_sample_evidence=lambda: (
            np.zeros((2, 2, 3), dtype=np.uint8), (3, 9), next(events), True, True))
        order = pack.all_mode.AcquisitionOrder(source.poll())
        with self.assertRaises(pack.Halt):
            order.advance(source.poll(), 1.02)
        self.assertEqual(order.failure, "acquisition_sequence_time_conflict")
