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

from tools import pack_export, pack_input, pack_manual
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


class PackCatalog(cap.Catalog):
    input_limit_ms = 5000


class PackRecorder(all_mode.Recorder):
    def __init__(self, catalog, log=print):
        guard(not catalog.paths and not catalog.progress, "new session required")
        super().__init__(catalog, "all", "spout", force=True, log=log)
        self.songs = []
        self.reason = None
        self.excluded_song = None
        self._song_start = 0
        self._levels = None

    @property
    def paths(self):
        return self.catalog.paths

    @property
    def excluded_count(self):
        return 0 if self.excluded_song is None else len(self.paths) - self._song_start

    @property
    def submission_paths(self):
        return self.paths[:self._song_start] if self.excluded_song is not None else self.paths

    @property
    def submission_songs(self):
        return self.songs[:self._song_start] if self.excluded_song is not None else self.songs

    @property
    def submission_suspects(self):
        return [s for s in self.suspects
                if self.excluded_song is None or s["song"] < self.excluded_song]

    def record(self, ob, **kwargs):
        guard(self.excluded_song is None, "level mismatch")
        number = kwargs["song_number"]
        before = len(self.paths)
        if number != self.song_number:
            self._song_start = before
            self._levels = tuple(ob.levels)
        elif tuple(ob.levels) != self._levels:
            # Quarantine the entire song before I/O. Save the conflicting
            # original unchanged; never send a retry or relax ZIP validation.
            self.excluded_song = number
        try:
            result = super().record(ob, **kwargs)
        finally:
            # A progress-write failure need not discard an already committed chart.
            if len(self.paths) > before:
                self.songs.append(number)
        guard(self.excluded_song is None, "level mismatch")
        return result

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
    """Check raw geometry even on skipped frames. All owns freshness and UI."""
    def __init__(self, source, detector, win):
        self.source, self.detector, self.win = source, detector, win
        self.monitor = None

    @property
    def poll_reason(self):
        return getattr(self.source, "poll_reason", None)

    @property
    def poll_generation(self):
        return getattr(self.source, "poll_generation", None)

    def poll(self):
        sample = self.source.poll()
        if sample is not None and self.win.target is not None:
            geometry = self.detector.geometry
            if not geometry or sample.image.size != geometry[0]:
                if self.monitor and self.monitor.order:
                    self.monitor.order.note(sample)
                    self.monitor.order.reject("frame_size_changed", "capture geometry changed")
                raise Halt("capture geometry changed")
        return sample


class PackWin(Win):
    """Latch observed F9/focus loss even during image processing and disk I/O."""
    stopped = None
    settings = pack_input.Settings()

    def tap(self, key):
        guard(self.settings.mode == "auto", "manual input forbidden")
        return super().tap(key, hold_ms=self.settings.direction(key)[0])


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

    def verify_manual_target(self):
        guard(self.stopped in (None, "F9 stop") and self.target is not None
              and self.foreground() == self.target
              and self.process_path(self.target) == self._image_path,
              "foreground process changed")

    def check(self):
        guard(not self.stopped, self.stopped or "monitor failed")
        if self.settings.mode == "manual":
            self._check_target()
            self.verify_manual_target()
            return
        super().check()


STAGES = {
    "manual": "手動収集",
    "calibration": "校正の確認", "connect": "映像接続", "ready": "開始待ち",
    "initial": "最初の譜面の確認", "horizontal": "難易度変更後の画面確認",
    "down": "曲移動後の画面確認", "pre_input": "入力前の再確認",
    "send": "キー送信", "save": "譜面保存",
}


def clock_info():
    clock = time.get_clock_info("monotonic")
    return dict(python_version=sys.version.split()[0], clock_name="monotonic",
                clock_implementation=clock.implementation,
                clock_resolution_ms=clock.resolution * 1000)


class Monitor:
    """Pack-only state. Bounded input trace; only verified panels may leave memory."""
    def __init__(self, commit=None, settings=None, folder=None):
        self.settings = settings or pack_input.Settings()
        self.manual = pack_manual.Session(self.settings.sound_enabled) if self.settings.mode == "manual" else None
        self.trace = pack_input.Trace()
        self.folder = folder
        self.commit = commit
        self.order = None
        self.stage = "calibration"
        self.key = self.key_at = self.stop_at = self.last_at = None
        self.keys = self.failures = self.recoveries = self.max_ms = 0
        self.loss = self.first_blank = self.last_blank = None
        self.blank_count = self.candidates = 0
        self.pending = self.confirmed = self.ready_shown = False
        self.field = self.before = self.after = self.distance = None
        self.zip_status = self.verify_status = "not_attempted"
        self.destination = self.output = self.fallback = None
        self.export_kind = self.export_location = None
        self.export_status = self.copy_check = self.explorer = "not_attempted"
        self.reason = "error"
        self.recorder = self.detector = None
        self.sent_songs = self.sent_charts = 0

    def begin(self, key, origin):
        self.stage = "initial" if not key else "down" if key == "DOWN" else "horizontal"
        self.last_at = None
        if key:
            self.keys += 1
            self.key, self.key_at = key, origin
        self.reset_blank()
        self.pending = False

    def reset_blank(self):
        self.first_blank = self.last_blank = None
        self.blank_count = 0

    def observe(self, at, valid):
        self.last_at = at
        self.trace.frames.evaluated += int(valid)
        if not valid:
            self.trace.latest = None
            self.reset_blank()
            self.failures += 1
            if self.loss is None:
                self.loss = at
        if self.loss is not None:
            self.max_ms = max(self.max_ms, round((at - self.loss) * 1000))
            if valid:
                self.recoveries += 1
                self.loss = None

    def boundary(self, at, elapsed_ms, blank):
        if not blank:
            self.pending = False
            self.reset_blank()
            return False
        self.pending = True
        self.candidates += 1
        if elapsed_ms < all_mode.QUALITY_MS:
            return False
        # Wait past the normal 400 ms settling window, then cover at least
        # 100 ms with >=3 distinct frames. A gap >150 ms breaks continuity.
        if self.last_blank is None or at - self.last_blank > .15:
            self.reset_blank()
            self.first_blank = at
        self.last_blank = at
        self.blank_count += 1
        return self.blank_count >= 3 and round(at - self.first_blank, 9) >= .1

    def log(self, line):
        if line.startswith("[READY]"):
            if self.ready_shown and line == "[READY] F8":
                return
            self.ready_shown = True
        if line.startswith("[DIAG]"):
            match = re.fullmatch(
                r"\[DIAG\] slot_base=1 before=([1-4]) after=([1-4]|UNKNOWN) "
                r"field=(none|lamp|level[0-3]|bpm|jacket|best_score|ex_score|clear_rate) "
                r"jacket_distance=([0-9]{1,3})", line)
            if match:
                self.before, self.after, self.field, self.distance = match.groups()
        progress(line)

    def failure(self, exc):
        code = stop_code(exc)
        if code == "timeout" or str(exc) == "no fresh pre-input frame":
            if self.pending:
                return "boundary_uncertain"
            if self.last_at is None or self.stop_at - self.last_at >= .35:
                return "fresh"
            if self.loss is not None:
                return {"down": "down_ui", "horizontal": "slot_ui"}.get(self.stage, "screen")
        return code

    def detail(self):
        order = self.order
        if order and order.failure:
            return order.failure
        if self.reason in ("timeout", "fresh", "boundary_uncertain", "screen", "down_ui", "slot_ui"):
            if order and order.waiting_sender:
                return "sender_new_missing"
            if order and order.streak:
                return "equal_timestamp_stalled"
            if self.loss is not None:
                return "ui_not_recognized"
            if self.reason == "fresh":
                return "fresh_frame_missing"
            if self.reason == "boundary_uncertain":
                return "boundary_unconfirmed"
            return "transition_timeout"
        return {"disconnect": "spout_disconnected", "lost": "acquisition_invalid",
                "selection": "selection_changed", "f9": "f9", "focus": "focus_lost",
                "mismatch": "level_mismatch", "limit": "count_limit", "boundary": "folder_boundary",
                "input": "input", "calibration": "calibration"}.get(self.reason, "other")

    def elapsed(self):
        return None if self.key_at is None else round((self.stop_at - self.key_at) * 1000)

    def last_chart(self):
        rec = self.recorder
        if rec and rec.last:
            ob = rec.last[0]
            return f"{rec.song_number}曲目 {cap.SLOTS[ob.slot].upper()}（Lv{ob.levels[ob.slot]}）"
        return "なし"

    def write(self, root):
        from tools.pack_archive import VERSION
        rec, det = self.recorder, self.detector
        geometry = det.geometry if det else None
        fields = {
            "version": VERSION, "commit": self.commit, "resolution": det.size if det else None,
            "normalized": cap.SIZE if geometry else None, "crop": geometry[1] if geometry else None,
            "rotation": geometry[3] if geometry else None, "flip_y": geometry[2] if geometry else None,
            **self.trace.report(self.stop_at),
            **(self.manual.summary() if self.manual else {}),
            "horizontal_ms": self.settings.direction("LEFT"), "vertical_ms": self.settings.direction("DOWN"),
            **vars(self.settings), **self.trace.fields, "prior_keys": self.trace.history,
            **clock_info(), **(self.order.diagnostics() if self.order else {}),
            "reason_detail": self.detail(),
            "reason": self.reason, "stage": self.stage, "停止箇所": STAGES[self.stage],
            "last_saved": self.last_chart(), "key": self.key, "elapsed_ms": self.elapsed(),
            "keys": self.keys, "saved_songs": len(set(rec.songs)) if rec else 0,
            "saved_charts": len(rec.paths) if rec else 0,
            "ui_failures": self.failures, "ui_max_consecutive_ms": self.max_ms,
            "ui_recoveries": self.recoveries, "boundary_candidates": self.candidates,
            "boundary_confirmed": self.confirmed, "field": self.field, "before": self.before,
            "after": self.after, "jacket_distance": self.distance,
            "low_quality": len(rec.low_quality_captures) if rec else 0,
            "possible_double": len(rec.suspects) if rec else 0,
            "level_mismatch": int(bool(rec and rec.excluded_song)),
            "excluded_song": rec.excluded_song if rec else None,
            "excluded_charts": rec.excluded_count if rec else 0,
            "zip_error": ("zip_failed" if self.zip_status == "failed" else
                          "verify_failed" if self.verify_status == "failed" else None),
            "zip": self.zip_status, "verification": self.verify_status,
            "export": self.export_status, "export_kind": self.export_kind,
            "export_location": self.export_location, "export_verification": self.copy_check,
            "export_fallback": bool(self.fallback), "fallback_reason": self.fallback,
            "explorer_open": self.explorer,
            "included_songs": self.sent_songs, "included_charts": self.sent_charts,
        }
        with (root / "diagnostics.txt").open("x", encoding="utf-8-sig") as out:
            for name, value in fields.items():
                print(f"{name}: {value}", file=out)


def progress(line):
    if line.startswith("[READY]"):
        print("READY：選曲を認識。ゲーム前面で F8 を約0.5秒押して離す（停止 F9）", flush=True)
    elif line.startswith("[CAPTURE]"):
        print("撮影済み", *line.split()[1:3], flush=True)


REASONS = {
    "manual_observed": "手動収集終了：観測曲の全枠を撮影。パック全体の網羅は未確認です",
    "manual_partial": "手動収集終了：未撮影または画面未確定のため部分保存",
    "manual_boundary": "曲の境界・順序または未撮影枠について確認が必要です",
    "slot_ui": "難易度変更後に選曲画面が復帰しませんでした",
    "down_ui": "曲移動後に選曲画面が復帰しませんでした",
    "boundary_uncertain": "フォルダ境界を確認できませんでした",
    "disconnect": "Spout接続が切れました",
    "fresh": "新しい映像を取得できませんでした",
    "mismatch": "同じ曲のレベルまたは枠数が一致しませんでした",
    "boundary": "フォルダ境界で終了（全曲の網羅は曲数と照合してください）",
    "limit": "安全上限に達しました。フォルダの終端は未確認です",
    "f9": "F9による手動停止",
    "focus": "ゲームが前面にないか、対象ウィンドウが変わりました",
    "screen": "選曲画面を確認できなくなりました",
    "lost": "映像の停止・切断・変化を検出しました",
    "timeout": "時間内に次の選曲状態を確認できませんでした",
    "selection": "想定外の選択状態の変化を検出しました",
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
    if message in ("manual boundary", "manual screen lost", "manual limit"):
        return {"manual boundary": "manual_boundary", "manual screen lost": "screen",
                "manual limit": "limit"}[message]
    for key, code in (("level mismatch", "mismatch"), ("Spout disconnected", "disconnect"),
                      ("no fresh", "fresh"), ("unconfirmed, stale", "fresh"), ("F9", "f9"), ("focus", "focus"), ("foreground", "focus"),
                      ("sender", "lost"), ("Spout", "lost"), ("frame", "lost"),
                      ("geometry", "lost"), ("acquisition", "lost"),
                      ("timeout", "timeout"), ("selection changed", "selection")):
        if key in message:
            return code
    return "input"


def collect(source, detector, recorder, win, *, monitor=None, **options):
    monitor = monitor or Monitor()
    if isinstance(source, GuardedFeed):
        source.monitor = monitor
    monitor.stage = "ready"
    monitor.recorder, monitor.detector = recorder, detector
    clock = options.get("clock", time.monotonic)
    done = threading.Event()
    watcher = threading.Thread(target=win.watch, args=(done,), daemon=True)
    watcher.start()
    try:
        if monitor.manual:
            monitor.reason = pack_manual.run(source, detector, recorder, win, monitor, **options)
        else:
            all_mode.run_auto(source, detector, recorder, win, mode="all",
                              count=all_mode.MAX_COUNT, log=monitor.log, monitor=monitor, **options)
            monitor.reason = {"folder_boundary": "boundary", "count_limit": "limit"}[recorder.reason]
    except (Exception, KeyboardInterrupt) as exc:
        monitor.stop_at = clock()
        # The OS may have accepted key-down before F9/focus loss interrupted
        # key-up. Count that press but never infer the actual game movement.
        receipt = getattr(win, "last_tap_receipt", None)
        if monitor.stage == "send" and receipt and receipt["press"]["status"] == "accepted":
            monitor.keys += 1
            monitor.key, monitor.key_at = receipt["key"], receipt["press"]["at"]
        monitor.reason = monitor.failure(exc)
    finally:
        monitor.stop_at = clock()
        done.set()
        watcher.join()
        monitor.trace.close(monitor.reason)
        monitor.trace.before = monitor.trace.latest = None
    return monitor.reason


def new_root(parent):
    base = proposal.safe_path(parent / "SDVX-Pack", missing=True)
    base.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=base))


def live(root, cal, commit, monitor):
    from tools import pack_archive
    detector = ReadyDetector(cal, print)
    identity = cal["identity"]["json_sha256"]
    print("OBS の Spout_OBS_Filter を確認中。ゲームのパック先頭に戻ってください。F9で停止。")
    monitor.detector, monitor.stage = detector, "connect"
    win = PackWin()
    win.settings = monitor.settings
    with win.exclusive(), PackCatalog(root / "originals") as catalog:
        recorder = PackRecorder(catalog, log=lambda msg: None)
        source = all_mode.SpoutSource("Spout_OBS_Filter", catalog.root / "receiver-logs")
        try:
            reason = collect(GuardedFeed(source, detector, win), detector, recorder, win, monitor=monitor)
        finally:
            try:
                source.close()
            except Exception:
                print("映像の切断に失敗しました。終了後に接続を確認してください。")
        print(REASONS[reason])
        if monitor.manual:
            print("未撮影：0件（観測曲のみ）" if reason == "manual_observed" else
                  "最終観測曲の未撮影枠：" + ("、".join(monitor.manual.missing) or "未確定"))
        if reason not in ("boundary", "manual_observed"):
            print(f"停止箇所：{STAGES[monitor.stage]}　最終入力：{monitor.key or 'なし'}")
            print(f"最終保存：{monitor.last_chart()}")
            if monitor.field:
                print("変化箇所：", monitor.field)
        if recorder.excluded_song:
            print(f"{recorder.excluded_song}曲目の{recorder.excluded_count}譜面を提出から除外。原本は保存済みです。")
        if not recorder.submission_paths:
            print("提出できる譜面がないためZIPはありません。提出対象 0曲・0譜面")
            return 1
        try:
            monitor.zip_status = "failed"
            path = pack_archive.build(root, recorder.submission_paths, reason, commit, identity,
                                      songs=recorder.submission_songs, suspects=recorder.submission_suspects,
                                      manual=bool(monitor.manual))
            monitor.zip_status, monitor.verify_status = "ok", "failed"
            expected = pack_export.digest(path)
            report = pack_archive.verify(path)
            monitor.verify_status = "ok"
            monitor.sent_songs, monitor.sent_charts = report["songs"], report["charts"]
            submit = report["complete"] or report.get("observed_complete", False)
            monitor.output = pack_export.publish(path, expected, submit,
                                                 monitor.destination, monitor, manual=bool(monitor.manual))
        except Exception:
            print("ZIPの作成・確認に失敗しました。提出せず、原本を残して依頼者にご相談ください。")
            return 1
        print("提出候補を保存しました" if submit else "収集が途中で停止しました")
        if monitor.fallback:
            print("exeと同じ場所に保存できなかったため、検証済みZIPを別の場所に保存しました。")
        print(f"{report['songs']}曲・{report['charts']}譜面・要確認 {report['review_count']}件")
        for entry in report['low_quality']:
            row = report["captures"][entry - 1]
            print(f"再撮影候補：{row['song']}曲目・{row['slot']}枠目 {row['difficulty']} {row['path']}")
        for song in report["possible_double_moves"]:
            print(f"二重移動の疑い：{song}曲目への移動")
        print("提出ZIP：" if submit else "部分ZIP：", monitor.output.name)
        print("保存先：", monitor.output.parent)
        if report.get("observed_complete"):
            print("収録曲数と一致し、画像に問題がない場合だけ manual- で始まるZIPを渡してください。")
        elif report["complete"]:
            print("曲数と画像の映り込みを確認し、pack- で始まるZIPだけを渡してください。")
            print("次のパックは先頭曲を選び、PackCollector.exeをもう一度起動してください。")
        else:
            print("部分ZIPは収集が完了していないため、通常の提出には使用しないでください。")
        return 0 if submit else 1


def open_folder(folder):
    try:
        os.startfile(str(proposal.safe_path(folder)))
    except (OSError, ValueError, AttributeError):
        print("フォルダを開けません。エクスプローラーのアドレス欄に次の場所を入力してください：", folder)
        return "failed"
    print("フォルダを開きました：", folder)
    return "ok"


def finish(root, monitor):
    # live() and its input lock, receiver and key monitor have all exited.
    output = monitor.output
    if output and monitor.export_kind in ("complete", "manual"):
        monitor.explorer = open_folder(output.parent)
    if root:
        try:
            monitor.write(root)
            print("診断情報：diagnostics.txt（提出不要）")
        except Exception:
            print("診断情報を保存できませんでした。")
    choices = ["Enter：閉じる"]
    if root:
        choices.insert(0, "D＋Enter：診断の保存先")
    if output:
        choices.insert(0, "O＋Enter：ZIPの保存先")
    try:
        choice = input(" ／ ".join(choices) + " > ").strip().lower()
        if choice == "o" and output:
            open_folder(output.parent)
        elif choice == "d" and root:
            open_folder(root)
    except (OSError, EOFError, KeyboardInterrupt):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="SDVX パック収集専用")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--self-test", action="store_true")
    group.add_argument("--check-calibration", action="store_true")
    args = parser.parse_args(argv)
    home = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
    try:
        settings = pack_input.load(home)
    except (OSError, ValueError) as exc:
        line = f"{exc.args[0]}行目" if type(exc) is ValueError and exc.args else ""
        print(f"PackCollector.ini {line} を確認してください。入力せず停止。UTF-8、重複不可。"
              "[Collection] Mode auto/manual、SoundEnabled true/false。[Input] KeyHoldMs 10～80、PreInputDelayMs 0～500、"
              "[Capture] TransitionTimeoutMs 1000～5000（整数ms）")
        if not args.self_test and not args.check_calibration:
            finish(None, Monitor())
        return 1
    settings.show()
    if args.self_test:
        if getattr(sys, "frozen", False):
            import SpoutGL
            from PySide6.QtGui import QGuiApplication
            version(Path(sys.executable).parent)
        print("CLOCK", clock_info(), "perf_counter", time.get_clock_info("perf_counter"),
              "monotonic_ns shares monotonic clock")
        from tools.pack_simulation import run
        run()
        print("SELF-TEST OK")
        return 0
    root = None
    monitor = Monitor(settings=settings)
    try:
        if not args.check_calibration:
            root = new_root(Path(os.environ["LOCALAPPDATA"]))
            monitor.folder = root
            monitor.destination = home if getattr(sys, "frozen", False) else None
            print("原本・診断の保存先：", root)
        try:
            monitor.commit = version(home)
            cal = check_calibration(home)
        except Exception:
            monitor.reason = "calibration"
            print("校正セットまたは版情報が不足・不正です。入力せず停止しました。依頼者にご連絡ください。")
            return 1
        if args.check_calibration:
            print("校正セット確認済み", monitor.commit)
            return 0
        return live(root, cal, monitor.commit, monitor)
    except (Exception, KeyboardInterrupt):
        print("中止しました。多重起動・OBS接続・保存先を確認してください。原本は削除しません。")
        return 1
    finally:
        if not args.check_calibration:
            finish(root, monitor)


if __name__ == "__main__":
    raise SystemExit(main())
