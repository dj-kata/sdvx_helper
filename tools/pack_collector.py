"""Windows pack collector. Only the interactive path can instantiate Win."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time

from tools import select_collection as all_mode
from tools import select_collection_capture as cap
from tools import select_propose as proposal
from tools.select_collection_route import Halt, Win, guard


def check_calibration(home):
    path = home / "calibration" / "right.json"
    if not path.is_file():
        raise ValueError("missing calibration")
    from tools.build_pack_calibration import load_bundle
    return load_bundle(path)


def version(home):
    raw = proposal.read_bytes(home / "commit.txt", 64)
    if not re.fullmatch(rb"[0-9a-f]{40}(?:\r?\n)?", raw):
        raise ValueError("missing build identity")
    return raw.decode("ascii").strip()


class PackRecorder(all_mode.Recorder):
    def __init__(self, catalog, log=print):
        guard(not catalog.paths and not catalog.progress, "new session required")
        super().__init__(catalog, "all", "spout", force=True, log=log)
        self.songs = []
        self.reason = None

    @property
    def paths(self):
        return self.catalog.paths

    def record(self, ob, **kwargs):
        before = len(self.paths)
        try:
            return super().record(ob, **kwargs)
        finally:
            # A progress-write failure need not discard an already committed chart.
            if len(self.paths) > before:
                self.songs.append(kwargs["song_number"])

    def finish(self, reason, **kwargs):
        super().finish(reason, **kwargs)
        self.reason = reason


class ReadyDetector(cap.Detector):
    """Require a decodable selection even before arming the normal All route."""
    def __init__(self, calibration, log):
        super().__init__(calibration)
        self.log = log
        self.size = self.geometry = None

    def normalize(self, image):
        if image.size != self.size:
            self.size = image.size
            self.log(f"映像接続：{image.width} × {image.height}　選曲画面を確認中")
        norm, geometry = super().normalize(image)
        if norm is not None:
            ob = cap.classify(norm, self.calibration, geometry, automatic=True)
            if ob.kind == "song":
                self.geometry = geometry
                return norm, geometry
        return None, None


class GuardedFeed:
    """Once armed, do not silently wait through a black or non-selection frame."""
    def __init__(self, source, detector, win):
        self.source, self.detector, self.win = source, detector, win
        self.last = None

    @property
    def poll_reason(self):
        return getattr(self.source, "poll_reason", None)

    @property
    def poll_generation(self):
        return getattr(self.source, "poll_generation", None)

    def poll(self):
        sample = self.source.poll()
        if sample is not None and self.win.target is not None:
            key = sample.generation, sample.sequence
            if self.last != key:
                geometry = self.detector.geometry
                guard(geometry and sample.image.size == geometry[0], "capture geometry changed")
                norm = cap.normalized_rgb(cap.oriented_pixels(sample.image, geometry[2]), geometry)
                guard(cap._ui_gate(norm), "selection screen lost")
                self.last = key
        return sample


class PackWin(Win):
    """Latch observed F9/focus loss even during image processing and disk I/O."""
    stopped = None

    def watch_once(self):
        if self.stopped:
            return
        if self.pressed(self.F9):
            self.stopped = "F9 stop"
        target = self.target
        if target is not None and self.foreground() != target:
            self.stopped = "game lost focus"

    def watch(self, done):
        try:
            while not done.wait(.01):
                self.watch_once()
        except Exception:
            self.stopped = "monitor failed"

    def pressed(self, vk):
        return (vk == self.F9 and self.stopped is not None) or super().pressed(vk)

    def check(self):
        guard(not self.stopped, self.stopped or "monitor failed")
        super().check()


def progress(line):
    if line.startswith("[READY]"):
        print("READY：選曲を認識。ゲーム前面で F8 を約0.5秒押して離す（停止 F9）", flush=True)
    elif line.startswith("[CAPTURE]"):
        print("撮影済み", *line.split()[1:3], flush=True)


REASONS = {
    "boundary": "フォルダ境界で終了（全曲の網羅は曲数と照合してください）",
    "limit": "安全上限に達しました。フォルダの終端は未確認です",
    "f9": "F9による手動停止",
    "focus": "ゲームが前面にないか、対象ウィンドウが変わりました",
    "screen": "選曲画面を確認できなくなりました",
    "lost": "映像の停止・切断・変化を検出しました",
    "timeout": "時間内に次の選曲状態を確認できませんでした",
    "selection": "入力前に選択状態が変化しました",
    "interrupt": "操作による中断",
    "input": "安全のため入力停止。矢印キーが離れていることを確認してください",
    "error": "保存または収集処理に失敗しました。空き容量もご確認ください",
}


def stop_code(exc):
    if isinstance(exc, KeyboardInterrupt):
        return "interrupt"
    if not isinstance(exc, Halt):
        return "error"
    message = str(exc)
    for key, code in (("selection screen lost", "screen"), ("F9", "f9"), ("focus", "focus"), ("foreground", "focus"),
                      ("sender", "lost"), ("Spout", "lost"), ("frame", "lost"),
                      ("geometry", "lost"), ("acquisition", "lost"),
                      ("timeout", "timeout"), ("selection changed", "selection")):
        if key in message:
            return code
    return "input"


def collect(source, detector, recorder, win, **options):
    done = threading.Event()
    watcher = threading.Thread(target=win.watch, args=(done,), daemon=True)
    watcher.start()
    try:
        all_mode.run_auto(source, detector, recorder, win, mode="all",
                          count=all_mode.MAX_COUNT, log=progress, **options)
        return {"folder_boundary": "boundary", "count_limit": "limit"}[recorder.reason]
    except (Exception, KeyboardInterrupt) as exc:
        return stop_code(exc)
    finally:
        done.set()
        watcher.join()


def new_root(parent):
    base = proposal.safe_path(parent / "SDVX-Pack", missing=True)
    base.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=base))


def live(root, cal, commit):
    from tools import pack_archive
    detector = ReadyDetector(cal, print)
    identity = cal["identity"]["json_sha256"]
    print("保存先：", root)
    print("OBS の Spout_OBS_Filter を確認中。ゲームのパック先頭に戻ってください。F9で停止。")
    win = PackWin()
    with win.exclusive(), cap.Catalog(root / "originals") as catalog:
        recorder = PackRecorder(catalog, log=lambda msg: None)
        source = all_mode.SpoutSource("Spout_OBS_Filter", catalog.root / "receiver-logs")
        try:
            reason = collect(GuardedFeed(source, detector, win), detector, recorder, win)
        finally:
            try:
                source.close()
            except Exception:
                print("映像の切断に失敗しました。終了後に接続を確認してください。")
        print(REASONS[reason])
        if not recorder.paths:
            print("確定した撮影がないため提出ZIPはありません。0曲・0譜面")
            return 1
        try:
            path = pack_archive.build(root, recorder.paths, reason, commit, identity,
                                      songs=recorder.songs, suspects=recorder.suspects)
            report = pack_archive.verify(path)
        except Exception:
            print("ZIPの作成・確認に失敗しました。提出せず、原本を残して依頼者にご相談ください。")
            return 1
        print(f"{report['songs']}曲・{report['charts']}譜面・要確認 {report['review_count']}件")
        for entry in report['low_quality']:
            row = report["captures"][entry - 1]
            print(f"再撮影候補：{row['song']}曲目・{row['slot']}枠目 {row['difficulty']} {row['path']}")
        for song in report["possible_double_moves"]:
            print(f"二重移動の疑い：{song}曲目への移動")
        print("提出ZIP：" if report["complete"] else "部分ZIP：", path.name)
        print("画像に個人情報がないか確認し、ZIPだけを渡してください。")
        return 0 if report["complete"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="SDVX パック収集専用")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--self-test", action="store_true")
    group.add_argument("--check-calibration", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        if getattr(sys, "frozen", False):
            import SpoutGL
            from PySide6.QtGui import QGuiApplication
            version(Path(sys.executable).parent)
        from tools.pack_simulation import run
        run()
        print("SELF-TEST OK")
        return 0
    home = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
    root = None
    try:
        try:
            cal = check_calibration(home)
            commit = version(home)
        except Exception:
            print("校正セットまたは版情報が不足・不正です。入力せず停止しました。依頼者にご連絡ください。")
            return 1
        if args.check_calibration:
            print("校正セット確認済み", commit)
            return 0
        root = new_root(Path(os.environ["LOCALAPPDATA"]))
        return live(root, cal, commit)
    except (Exception, KeyboardInterrupt):
        print("中止しました。多重起動・OBS接続・保存先を確認してください。原本は削除しません。")
        return 1
    finally:
        if not args.check_calibration:
            try:
                if root and input("O + Enter：保存先を開く ／ Enter：閉じる > ").strip().lower() == "o":
                    os.startfile(str(root))
                elif not root:
                    input("Enterで閉じる > ")
            except (OSError, EOFError, KeyboardInterrupt):
                pass


if __name__ == "__main__":
    raise SystemExit(main())
