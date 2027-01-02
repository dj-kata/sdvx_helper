"""Source-only Windows T5/T6 harness. Never imported by the application."""

import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile


class Trace:
    """Every sampled read, including identical frames. No ordinary log filtering."""
    def __init__(self, directory, seconds):
        self.root = directory
        self.start = time.monotonic()
        self.seconds = seconds
        self.count = 0
        self.stopped = False

    def record(self, kind, *, image=None, **fields):
        if self.stopped:
            return
        try:
            now = time.monotonic()
            if now - self.start >= self.seconds:
                self.stopped = True
                print("Recording stopped: time limit", flush=True)
                return
            self.count += 1
            row = dict(event=self.count, elapsed=now - self.start, utc_ns=time.time_ns(),
                       kind=kind, **fields)
            if image is not None:
                from PIL import Image
                from src.screen_layout import SELECT
                rects = (SELECT.jacket, SELECT.edit_title_left, SELECT.edit_title_right,
                         SELECT.novice, SELECT.advanced, SELECT.exhaust, SELECT.append)
                sheet = Image.new("RGB", (max(r.w for r in rects), sum(r.h for r in rects)))
                y = 0
                for rect in rects:
                    sheet.paste(image.crop(rect.box), (0, y))
                    y += rect.h
                row["image"] = f"{self.count:06d}.png"
                sheet.save(self.root / row["image"], compress_level=1)
            row["record_ms"] = (time.monotonic() - now) * 1000
            with (self.root / "trace.jsonl").open("a", encoding="utf8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            self.stopped = True
            print("Recording failed; run is incomplete", flush=True)


def prepare(root, parent, head, sender):
    """Isolate all scores/settings with a fresh, tracked-files-only copy."""
    if len(head) != 40 or head != subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True).strip():
        raise ValueError("HEAD mismatch")
    payload = subprocess.check_output(
        ["git", "archive", "--format=zip", head, "src", "resources", "template", "misc/calibration",
         "version.txt", "sdvx_helper.pyw", "tools/select_transition.py"], cwd=root)
    base = Path(tempfile.mkdtemp(prefix="select-test-", dir=parent))
    app = base / "app"
    trace = base / "trace"
    trace.mkdir()
    with ZipFile(io.BytesIO(payload)) as archive:
        archive.extractall(app)
    if (app / "tools/select_transition.py").read_text(encoding="utf8") != Path(__file__).read_text(encoding="utf8"):
        raise ValueError("Launcher modified")
    with (app / "config.json").open("x", encoding="utf8") as stream:
        json.dump({"capture_method": "spout", "spout_sender_name": sender,
                   "obs_control_enabled": False}, stream)
    return app, trace


def launch(app, trace, args):
    os.chdir(app)
    sys.path.insert(0, str(app))
    sys.argv[:] = ["sdvx_helper.pyw"]
    for name in list(os.environ):
        if name.startswith("SDVXH_"):
            del os.environ[name]
    os.environ.update(SDVXH_SELECT_MODE="hybrid", SDVXH_SELECT_CONDITION="jp",
                      SDVXH_SELECT_ADDON=str(args.addon))
    from src import unknown_jacket_webhook as hooks
    from src.select_hybrid import DEFAULT, Hybrid
    from src.result_database import ResultDatabase
    from src.screen_reader import ScreenReader
    from src.songinfo import SongDatabase

    hooks.post_missing_hash_from_edit = hooks.post_unknown_result_jacket = lambda *a, **kw: None
    original = Hybrid.__init__

    def provisional(self, index, path):
        original(self, index, path)
        if index.condition == "jp":
            self.limits = {slot: DEFAULT for slot in index.totals}

    Hybrid.__init__ = provisional
    index = SongDatabase()._snapshot.shadow
    if not index or not index.hybrid or not index.hybrid.limits or (
            index.header["addon_sha256"] != sha256(args.addon.read_bytes()).hexdigest()):
        raise ValueError("No matching provisional index")
    entry = runpy.run_path("sdvx_helper.pyw", init_globals={"_resume_digest": None})
    window = entry["MainWindow"]
    window._update_musiclist_async = lambda self: None
    output = Trace(trace, args.seconds)
    output.record("begin", head=args.head, index=index.header, limit=args.seconds)
    init, loop = window.__init__, window.main_loop
    read, add = ScreenReader.read_from_select, ResultDatabase.add

    def start(self, *a, **kw):
        init(self, *a, **kw)
        self.select_japanese.setChecked(True)
        self.setWindowTitle("T5/T6 TEST | " + self.windowTitle())
        self.screen_reader._trace_window = self

    def tick(self):
        self.screen_reader._trace_window = self
        before = output.count
        loop(self)
        if before == output.count:
            output.record("tick", mode=self.current_mode.name,
                          selection_sample=self.__dict__.get("_select_frame_source") is not None,
                          chart=self.current_title)

    def observe(self):
        started = time.perf_counter_ns()
        data = read(self)
        duration = time.perf_counter_ns() - started
        owner = self.__dict__.get("_trace_window")
        if owner is not None:
            shadow = self._song_db._snapshot.shadow
            output.record("select", mode=owner.current_mode.name, image=self.current_image, sample=getattr(owner.obs_manager, "capture_sample", None),
                          read_ns=duration, held=self.select_held,
                          title=(data or {}).get("title"),
                          comparison=shadow.last if shadow and (data or self.select_held) else None)
        return data

    def register(self, result, *a, **kw):
        changed = add(self, result, *a, **kw)
        output.record("registration", title=getattr(result, "title", None),
                      difficulty=str(getattr(result, "difficulty", "")), changed=bool(changed))
        return changed

    window.__init__, window.main_loop = start, tick
    ScreenReader.read_from_select, ResultDatabase.add = observe, register
    entry["main"]()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--head", required=True)
    parser.add_argument("--addon", required=True, type=Path)
    parser.add_argument("--parent", required=True, type=Path)
    parser.add_argument("--seconds", default=300, type=int, choices=range(1, 601), metavar="1..600")
    parser.add_argument("--sender", default="Spout_OBS_Filter")
    parser.add_argument("--japanese", required=True, action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or not sys.flags.isolated:
        parser.error("Windows Python -I required")
    args.addon = args.addon.resolve(strict=True)
    app, trace = prepare(Path(__file__).resolve().parents[1],
                         args.parent.resolve(strict=True), args.head, args.sender)
    print(f"TEST ONLY: {trace}", flush=True)
    launch(app, trace, args)


if __name__ == "__main__":
    main()
