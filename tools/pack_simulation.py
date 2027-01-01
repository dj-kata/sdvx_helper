"""Offline acceptance test for the frozen pack collector. No live adapters."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import pack_archive, select_collection as collection, select_propose
from tools.select_collection_route import Halt
from tools.select_collection_simulate import Simulation


def _expect(ok, stage):
    # cx_Freeze may optimize away assert statements.
    if not ok:
        raise RuntimeError(f"pack self-test failed: {stage}")


class _Sender(Simulation):
    def __init__(self, case):
        super().__init__(slot=1, pack=True, shaded=True)
        self.case = case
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

    def poll(self):
        if self.case == "lost" and self.keys:
            return None
        return super().poll()


def _exercise(root, assets, case):
    from tools.pack_collector import GuardedFeed, PackRecorder, ReadyDetector, collect

    root.mkdir()
    calibration = assets / "calibration.json"
    detector = ReadyDetector(collection.load_calibration(calibration), log=lambda _: None)
    game = _Sender(case)
    with collection.Catalog(root / "originals") as catalog:
        recorder = PackRecorder(catalog, log=lambda _: None)
        # Never display the real F8 prompt for simulated input.
        with redirect_stdout(StringIO()):
            result = collect(GuardedFeed(game, detector, game), detector, recorder, game,
                             clock=lambda: game.now, sleep=game.sleep)
        _expect(result == case, "collector stop code")
        _expect(not game.armed, "disarm")
        if case == "boundary":
            _expect(game.keys == ["LEFT", "RIGHT", "RIGHT", "RIGHT", "DOWN", "LEFT", "LEFT", "DOWN"],
                    "reacquire after 4 to 3 slots")
            low = recorder.low_quality_captures
            _expect(len(low) == 1 and low[0]["frame_ms"] == 900 and low[0]["slot"] == 2,
                    "retake at quality limit")
        else:
            _expect(game.keys == ["LEFT"], "no extra input")

    # Include an unrelated local file as a leak sentinel.
    (root / "local-only.txt").write_text("not for submission", encoding="utf-8")
    archive = pack_archive.build(
        root, recorder.paths, case, "1" * 40, detector.calibration["identity"]["json_sha256"],
        simulated=True, songs=recorder.songs, suspects=recorder.suspects)
    manifest = pack_archive.verify(archive)
    full = case == "boundary"
    count = 7 if full else 1
    _expect(manifest["simulated"] is True and manifest["reason"] == case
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
        for case in ("boundary", "f9", "lost"):
            _exercise(base / case, assets, case)
