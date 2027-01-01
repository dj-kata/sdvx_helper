"""Offline acceptance test for the frozen pack collector. No live adapters."""
from contextlib import redirect_stdout
from io import StringIO
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import pack_archive, select_collection as collection, select_propose
from tools.select_collection_route import Halt
from tools.select_collection_simulate import Simulation, frame


def _expect(ok, stage):
    # cx_Freeze may optimize away assert statements.
    if not ok:
        raise RuntimeError(f"pack self-test failed: {stage}")


class _Sender(Simulation):
    def __init__(self, case):
        super().__init__(slot=1, pack=True, shaded=True)
        self.case = case
        self.sent_at = None
        if case == "mismatch":
            image = frame(1, 1, pack=True, shaded=True)
            image.paste(demo.levels_image((3, 8, 17, None), "adv"), (24, 1040))
            self.cache[1, 1] = image
        if case == "boundary":
            # Persistent high-frequency edges in both axes, not mocked scores.
            # Include the matching thumbnail and keep the UI borders intact.
            image = self.poll().image
            y, x = np.indices((286, 320))
            signal = (128 + 25 * np.cos(2 * np.pi * 58 * x / 319)
                      + 25 * np.cos(2 * np.pi * 52 * y / 285))
            image.paste(Image.fromarray(signal.astype("uint8")), (110, 258))
            image.paste(image.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))

    def sleep(self, duration):
        super().sleep(duration)
        _expect(self.now < 15, "virtual clock timeout")

    def pressed(self, key):
        if key == self.F9:
            return self.case == "f9" and bool(self.keys)
        return key == self.F8 and .1 <= self.now < .6

    @property
    def target(self):
        return 1 if self.armed else None

    def watch(self, done):
        # F9 is injected synchronously in check(), not via a real keyboard.
        done.wait()

    def check(self):
        _expect(self.armed, "not armed")
        if self.pressed(self.F9):
            raise Halt("F9 stop")

    def tap(self, key):
        super().tap(key)
        self.sent_at = self.now

    def poll(self):
        if self.case == "lost" and self.keys:
            return None
        sample = super().poll()
        if self.case == "boundary" and self.keys:
            elapsed = round(sample.at - self.sent_at, 6)
            if len(self.keys) == 1 and 0 < elapsed < .08:
                return collection.Sample(Image.new("RGB", sample.image.size), 1,
                                         sample.sequence, sample.at, True)
            if self.song == 1 and self.keys[-1] == "DOWN" and elapsed == .4:
                return collection.Sample(frame(folder=True), 1, sample.sequence, sample.at, True)
        return sample


class _TiedSender(_Sender):
    """200 Hz counter on 10 ms ticks. Tied frames have deliberately invalid pixels."""
    def __init__(self, case):
        self.last_at = self.publication = None
        self.last_tied = False
        self.tied_keys = set()
        self.tie_count = 0
        self.post_arm = 0
        super().__init__(case)

    def pressed(self, key):
        if self.case == "order":
            return key == self.F8 and .1 <= self.now < .15
        return super().pressed(key)

    def poll(self):
        current = super().poll()
        if self.case == "order":
            if not self.armed:
                self.base = current
                return current
            self.post_arm += 1
            if self.post_arm == 1:
                return replace(self.base, sequence=self.base.sequence + 2)
            return replace(current, sequence=self.base.sequence + 1)

        sequence = round(self.now * 200)
        if self.publication is not None and self.publication.sequence == sequence:
            return self.publication
        self.last_tied = self.armed and self.last_at == current.at
        self.last_at = current.at
        if self.last_tied:
            self.tie_count += 1
            self.tied_keys.add(self.keys[-1] if self.keys else "initial")
            if not hasattr(self, "black"):
                self.black = Image.new("RGB", current.image.size)
            current = replace(current, image=self.black)
        self.publication = replace(current, sequence=sequence)
        return self.publication

    def tap(self, key):
        _expect(not self.last_tied, "tap from tied frame")
        super().tap(key)


def _exercise(root, assets, case):
    from tools.pack_collector import GuardedFeed, Monitor, PackRecorder, ReadyDetector, collect

    root.mkdir()
    calibration = assets / "calibration.json"
    detector = ReadyDetector(collection.load_calibration(calibration), log=lambda _: None)
    game = _TiedSender(case) if case in ("boundary", "order") else _Sender(case)
    monitor = Monitor("1"*40)
    with collection.Catalog(root / "originals") as catalog:
        recorder = PackRecorder(catalog, log=lambda _: None)
        # Never display the real F8 prompt for simulated input.
        with redirect_stdout(StringIO()):
            result = collect(GuardedFeed(game, detector, game), detector, recorder, game,
                             clock=lambda: game.now, sleep=game.sleep, monitor=monitor)
        if case == "order":
            _expect(result == "lost" and monitor.detail() == "acquisition_sequence_backward"
                    and monitor.order.skipped == 1 and not recorder.saved and not game.keys
                    and not game.armed, "sequence rollback after tie")
            return
        _expect(result == ("disconnect" if case == "lost" else case), "collector stop code")
        _expect(not game.armed, "disarm")
        if case == "boundary":
            _expect(game.keys == ["LEFT", "RIGHT", "RIGHT", "RIGHT", "DOWN", "LEFT", "LEFT", "DOWN"],
                    "reacquire after 4 to 3 slots")
            _expect(monitor.recoveries and monitor.confirmed, "UI recovery and stable boundary")
            _expect(game.tie_count == monitor.order.skipped > 0
                    and game.tied_keys == {"initial", "LEFT", "RIGHT", "DOWN"}, "ties")
            summary = monitor.trace.report(monitor.stop_at)
            _expect(summary["DOWN"]["requests"] == 2 and summary["DOWN"]["timeout"] == 0
                    and summary["DOWN"]["saved"] == 1 and summary["observed_new"] > 0,
                    "direction statistics")
            low = recorder.low_quality_captures
            _expect(len(low) == 1 and low[0]["frame_ms"] == 900 and low[0]["slot"] == 2,
                    "retake at quality limit")
        elif case == "mismatch":
            _expect(len(recorder.paths) == 6 and recorder.excluded_count == 2
                    and len(game.keys) == 6, "mismatch quarantine")
        else:
            _expect(game.keys == ["LEFT"], "no extra input")

    # Include an unrelated local file as a leak sentinel.
    (root / "local-only.txt").write_text("not for submission", encoding="utf-8")
    monitor.write(root)
    _expect((root / "diagnostics.txt").read_bytes().startswith(b"\xef\xbb\xbf"), "local BOM")
    archive = pack_archive.build(
        root, recorder.submission_paths, result, "1" * 40, detector.calibration["identity"]["json_sha256"],
        simulated=True, songs=recorder.submission_songs, suspects=recorder.submission_suspects)
    manifest = pack_archive.verify(archive)
    from tools import pack_export
    # Never use the running executable's directory or launch Explorer here.
    home = root / "模擬 配布先"
    home.mkdir()
    fingerprint = pack_export.digest(archive)
    copied = pack_export.publish(archive, fingerprint, manifest["complete"], home, monitor)
    expected_dir = "提出用" if manifest["complete"] else "途中停止"
    _expect(copied.parent == home / expected_dir and pack_archive.verify(copied) == manifest,
            "destination verification")
    blocked = root / "blocked"
    blocked.mkdir()
    (blocked / expected_dir).touch()
    fallback = pack_export.publish(archive, fingerprint, manifest["complete"], blocked, Monitor())
    _expect(fallback == archive and pack_export.digest(archive) == fingerprint, "local fallback")
    archive = copied
    full = case == "boundary"
    count = 7 if full else 4 if case == "mismatch" else 1
    _expect(manifest["simulated"] is True and manifest["reason"] == result
            and manifest["complete"] is full and manifest["charts"] == count
            and manifest["songs"] == (2 if full else 1)
            and manifest["low_quality"] == ([1] if full else []), "manifest")
    with ZipFile(archive) as z:
        names = z.namelist()
        folders = {name.split("/")[1] for name in names if name.startswith("captures/chart_")}
        allowed = {"manifest.json"} | {
            f"captures/{chart}/{file}" for chart in folders
            for file in ("jacket.png", "title.png", "title_right.png", "levels.png",
                         "difficulty.png", "meta.json")}
        _expect(len(folders) == count and len(names) == len(allowed) and set(names) == allowed,
                "submission allowlist")

    received = root / "received"
    try:
        pack_archive.extract(archive, received)
    except ValueError:
        _expect(not received.exists(), "rejected simulation left files")
    else:
        raise RuntimeError("simulation accepted as a real submission")
    pack_archive.extract(archive, received, simulated=True)
    report = select_propose.calculate(received / "captures", calibration,
                                      synthetic_master=assets / "master.json")
    expected = {Path(row["path"]).name: row["png_digest"] for row in manifest["captures"]}
    _expect({row["source"]: row["digest"] for row in report["rows"]} == expected,
            "proposal digest")
    _expect(report["counts"]["total"] == count and report["counts"]["invalid"] == 0
            and report["approval"] == "unapproved", "proposal compatibility")


def run() -> None:
    """Exercise the same All traversal, archive and receiver as the live tool."""
    from tools.pack_collector import check_calibration

    with TemporaryDirectory() as tmp:
        base = Path(tmp) / "模擬 収集"
        base.mkdir()
        try:
            check_calibration(base)
        except ValueError:
            pass
        else:
            raise RuntimeError("pack self-test accepted missing calibration")
        assets = base / "synthetic"
        demo.generate(assets)
        for case in ("boundary", "order", "f9", "lost", "mismatch"):
            _exercise(base / case, assets, case)
        exercise_manual(base / "manual", assets)


class ManualSender(_Sender):
    """Human-controlled scripted screens. A key request is a test failure."""
    def __init__(self, steps):
        super().__init__("manual")
        self.steps = steps
        self.index = 0
        self.now = 0
        self.slot = steps[0][1]
        self.song = steps[0][0]
        self.due = .6 + steps[0][2]
        self.attempts = 0
        self.entered = 0
        self.next_f8 = False

    def verify_manual_target(self):
        _expect(self.armed, "manual target")

    def tap(self, key):
        self.attempts += 1
        raise RuntimeError("manual key sent")

    def sleep(self, duration):
        self.now = round(self.now + (max(.21, duration) if self.now >= .6 else duration), 6)
        if self.now >= self.due and self.index+1 < len(self.steps):
            self.index += 1
            previous = self.song
            step = self.steps[self.index]
            self.song, self.slot, delta = step[:3]
            self.entered = self.now
            self.next_f8 = step[3] if len(step) > 3 else self.song != previous
            self.due += delta + (.6 if self.next_f8 else 0)

    def pressed(self, key):
        if key == self.F9:
            return self.now >= self.due
        return (key == self.F8 and
                ((self.index == 0 and .1 <= self.now < .6)
                 or (self.next_f8 and self.now < self.entered + .3)))


def exercise_manual(root, assets):
    from tools.pack_collector import GuardedFeed, Monitor, PackRecorder, ReadyDetector, collect
    from tools.pack_input import Settings

    root.mkdir()
    calibration = assets / "calibration.json"
    detector = ReadyDetector(collection.load_calibration(calibration), log=lambda _: None)
    game = ManualSender([(0, i, 1.1) for i in range(4)] + [(1, i, 1.1) for i in (2, 1, 0)])
    monitor = Monitor("1"*40, Settings(mode="manual", sound_enabled=False))
    with collection.Catalog(root / "originals") as catalog:
        recorder = PackRecorder(catalog, log=lambda _: None)
        with redirect_stdout(StringIO()):
            result = collect(GuardedFeed(game, detector, game), detector, recorder, game,
                             clock=lambda: game.now, sleep=game.sleep, monitor=monitor)
        _expect(game.attempts == monitor.keys == 0 and not game.armed, "passive input")
        _expect(result == "manual_observed" and len(recorder.paths) == 7, "manual observation: "+result)
        archive = pack_archive.build(root, recorder.paths, result, "1"*40,
                                     detector.calibration["identity"]["json_sha256"], True,
                                     songs=recorder.songs, manual=True)
    monitor.write(root)
    dest = root / "received"
    manifest = pack_archive.extract(archive, dest, simulated=True)
    _expect(not manifest["complete"] and manifest["observed_complete"]
            and manifest["songs"] == 2, "manual scope")
    report = select_propose.calculate(dest / "captures", calibration,
                                      synthetic_master=assets / "master.json")
    _expect(report["counts"]["total"] == 7 and not report["counts"]["invalid"]
            and report["approval"] == "unapproved", "manual proposal compatibility")
    return archive
