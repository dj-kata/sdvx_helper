"""Local SDVX selection image collector; no Portal or registration operations.

Default manual mode never creates a keyboard sender. Down and All explicitly
arm a foreground Windows game with F8; F9/Ctrl+C stop without auto-restart.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import sys
import time

from PIL import Image, ImageOps

from tools import select_propose as proposal
from tools.select_collection_capture import (
    Catalog, Detector, Stable, apply_region, load_calibration,
)
from tools.select_collection_route import Halt, Point, Route, Walk, SLOTS, guard
from tools.select_collection_start import InitialSelection


def log(msg):
    print(msg, flush=True)


@dataclass(frozen=True)
class Sample:
    image: Image.Image
    generation: object
    sequence: int
    at: float
    # Explicit proof from the acquisition adapter, never assume a freshly
    # read texture was freshly published by its sender.
    sender_new: bool = False


class SpoutSource:
    """Reuse the project's receiver; no duplicate Spout vendor or app startup."""

    def __init__(self, sender, local_logs, *, allow_fallback=False):
        if os.name != "nt":
            raise ValueError("SpoutはWindows専用です。--input または --simulate を使用してください")
        from PySide6.QtGui import QGuiApplication
        # src.spout_capture initializes the app's file logger at import.
        # Keep the collector's log files out of the application's log directory.
        # Import before starting the receiver thread, then restore CWD.
        local_logs = proposal.safe_path(local_logs, missing=True)
        local_logs.mkdir(exist_ok=True)
        from tools.select_collection_capture import validate_receiver_logs
        validate_receiver_logs(local_logs)
        previous = Path.cwd()
        try:
            os.chdir(local_logs)
            from src.spout_capture import SpoutCapture
        finally:
            os.chdir(previous)
        self.app = QGuiApplication.instance() or QGuiApplication([sys.argv[0]])
        self.rx = SpoutCapture()
        self.sender = sender
        self.cached = None
        self.allow_fallback = bool(allow_fallback)
        self.poll_reason = None
        self.poll_generation = None
        if not self.rx.start(sender):
            raise RuntimeError(str(self.rx.current_status() or "Spout initialization failed"))

    def poll(self):
        self.app.processEvents()
        # Obtain pixels AND new-frame evidence under one receiver lock.  Do not
        # mix the flag of the latest publication into an older cached frame.
        evidence = getattr(self.rx, "latest_sample_evidence", None)
        if evidence is not None:
            frame, token, at, sender_new, connected = evidence()
        else:
            # A receiver using only the old contract is still usable manually.
            # It has no positive sender-new evidence for automatic operation.
            frame, token, at = self.rx.latest_sample()
            sender_new, connected = False, self.rx.is_connected
        self.poll_generation = (self.sender, token[0]) if connected else None
        if frame is None or at is None or not connected:
            self.cached = None
            self.poll_reason = "disconnected" if not connected else "no_frame"
            return None
        confirmed = sender_new is True
        # Strict by default, including callers using poll() directly. Manual
        # display/capture explicitly opts into the legacy readback behavior.
        if not confirmed and not getattr(self, "allow_fallback", False):
            self.cached = None
            self.poll_reason = "sender_new_unconfirmed"
            return None
        if (self.cached is None or self.cached.generation != self.poll_generation
                or self.cached.sequence != token[1]
                or self.cached.sender_new != confirmed):
            self.cached = Sample(Image.fromarray(frame), self.poll_generation,
                                 token[1], at, sender_new=confirmed)
        self.poll_reason = None
        return self.cached

    def close(self):
        if not self.rx.stop():
            log("[WARN] Spout受信停止がタイムアウトしました")


class ScreenSource:
    """Explicit manual-only desktop fallback."""

    def __init__(self):
        if os.name != "nt":
            raise ValueError("--screen is Windows-only")
        import ctypes
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            ctypes.windll.user32.SetProcessDPIAware()
        self.sequence = 0

    def poll(self):
        from PIL import ImageGrab
        frame = ImageGrab.grab()
        self.sequence += 1
        return Sample(frame, "manual-screen", self.sequence, time.monotonic())

    def close(self):
        pass


class Recorder:
    def __init__(self, catalog, mode, method, force=False, log=log, *, capture_region=None):
        self.catalog, self.mode, self.method, self.force = catalog, mode, method, force
        self.capture_region = tuple(capture_region) if capture_region is not None else None
        self.log = log
        self.saved = self.duplicates = 0
        self.last = None
        self.current_slots = {}
        self.song_number = None

    def record(self, ob, *, stable_frames, stable_ms, song_number=None):
        guard(ob.kind == "song" and ob.slot in range(4), "not a verified song")
        # Route's song_number is supplied only by the already-authorized
        # automatic Walk. Manual/still callers never inherit a route identity.
        if song_number is not None:
            guard(self.mode in ("all", "down") and type(song_number) is int and song_number > 0,
                  "invalid confirmed route song number")
        info = {"method": self.method, "collection_mode": self.mode,
                "stable_frames": stable_frames, "stable_ms": stable_ms,
                "geometry": ob.geometry, "observation_reason": ob.reason,
                "collection_slot": SLOTS[ob.slot], "still_input": self.method == "image",
                "capture_region": (list(self.capture_region)
                                   if self.capture_region is not None else None)}
        old = None if self.force else self.catalog.duplicate(
            ob.sig, parts=ob.parts, info=info, slot=SLOTS[ob.slot], levels=ob.levels)
        if old is None:
            path = self.catalog.save(ob.parts, ob.sig, info, force=self.force,
                                     slot=SLOTS[ob.slot], levels=ob.levels)
            status = "saved"
            self.saved += 1
        else:
            path, status = old, "duplicate"
            self.duplicates += 1
        # The route has already established same-song on every horizontal
        # move, including any explicitly approved display variant. Repeating
        # the ordinary text similarity here would erase earlier slots on an
        # authorized variant. Keep the checks for geometry/level/source scope;
        # an absent route identity is the independent manual/still case.
        if (song_number != self.song_number or not self.last
                or self.last[0].geometry != ob.geometry
                or self.last[0].levels != ob.levels
                or (song_number is None and not self.last[0].sig.same_song(ob.sig))):
            self.current_slots = {}
        self.song_number = song_number
        self.current_slots[SLOTS[ob.slot]] = {"capture": path.name, "status": status}
        self.last = (ob, path)
        self.catalog.record_progress(last_confirmed={"capture": path.name, "slot": SLOTS[ob.slot],
            "levels": list(ob.levels), "status": status}, current_slots=self.current_slots,
            observed_empty_fourth=ob.levels[3] is None, stop_reason="collecting",
            saved_this_run=self.saved, duplicates_this_run=self.duplicates,
            next_manual_position="最後の確定曲を確認し、不足枠を手動で選択")
        self.log(f"[{status.upper()}] {path.name} slot={SLOTS[ob.slot]} "
                 f"saved={self.saved} duplicate={self.duplicates}; registry=unassigned")
        return status, path

    def finish(self, reason, *, songs=None, adjacency=0):
        self.catalog.record_progress(stop_reason=reason, songs_this_run=songs,
            saved_this_run=self.saved, duplicates_this_run=self.duplicates,
            adjacency_unverified=adjacency, next_manual_position=
            "最後の確定楽曲・枠を確認し、不足分を選んで明示的に再開。以前のキーは再送しない")


def observe(detector, sample, region):
    return detector.observe(apply_region(sample.image, region))


def _fresh(sample, now, max_age=.35):
    return sample is not None and 0 <= now - sample.at <= max_age


def _sender_fresh(sample, now):
    return _fresh(sample, now) and getattr(sample, "sender_new", False) is True


def _unconfirmed_sender(source, sample):
    return (sample is not None and getattr(sample, "sender_new", False) is not True
            or sample is None and getattr(source, "poll_reason", None) == "sender_new_unconfirmed")


def run_manual(source, detector, recorder, *, once=False, region=None, stop=lambda: False,
               clock=time.monotonic, sleep=time.sleep, log=log):
    stable = Stable(.60)
    last_token = None
    last_reason = None
    reason = "manual_stop"
    try:
        while not stop():
            sample = source.poll()
            now = clock()
            if not _fresh(sample, now):
                stable.reset()
                if last_reason != "waiting for fresh input":
                    log("[WAIT] 新しい選曲映像を待っています")
                    last_reason = "waiting for fresh input"
            elif (sample.generation, sample.sequence) != last_token:
                last_token = (sample.generation, sample.sequence)
                ob = observe(detector, sample, region)
                if ob.reason != last_reason:
                    log("[OBS] " + ob.reason)
                    last_reason = ob.reason
                if stable.push(ob, generation=sample.generation, sequence=sample.sequence, at=sample.at):
                    if ob.kind == "song" and not stop() and _fresh(sample, clock()):
                        recorder.record(ob, stable_frames=stable.count,
                                        stable_ms=round(1000*(sample.at-stable.start)))
                        stable.emitted = True
                        if once:
                            reason = "manual_once"
                            return 0
                    elif ob.kind == "folder":
                        log("[WAIT] フォルダは撮影しません。楽曲を選択してください")
                        stable.emitted = True
            sleep(.05)
        return 0
    except KeyboardInterrupt:
        reason = "Ctrl+C"
        return 0
    except Exception as exc:
        reason = str(exc)
        raise
    finally:
        recorder.finish(reason)


def run_auto(source, detector, recorder, win, *, mode, count, reverse=False, region=None,
             variant_policy=False, clock=time.monotonic, sleep=time.sleep, log=log):
    """Windows entry point with injected source/clock/key sink for regression."""
    ready_stable = Stable(.60)
    last_token = None
    ready = None
    arm_point = None
    initial = None
    arm_generation = None
    walk = None
    started = False
    reason = "manual_stop"
    last_reason = None
    latch = win.pressed(win.F8)  # held at launch cannot arm
    try:
        log("[WAIT] 楽曲を選択し、READY後にゲームを前面にしてF8を押して離す。F9停止")
        while True:
            if win.pressed(win.F9):
                raise Halt("F9 stop")
            if started or arm_point is not None:
                win.check()
            sample = source.poll()
            now = clock()
            unconfirmed = _unconfirmed_sender(source, sample)
            if initial is not None and (walk is None or walk.last_confirmed is None):
                generation = (sample.generation if sample is not None
                              else getattr(source, "poll_generation", None))
                initial.poll(sample, generation, now, unconfirmed=unconfirmed)
            # After a durable first save, Walk owns the original freshness /
            # cached-token stall deadline. Only the pinned image evidence is
            # retained for the first key's fresh checks, not a second timer.
            if walk:
                # Fallback-only updates must never keep the actual-publication
                # deadline alive; explain this stop separately from a broken
                # video connection.
                if unconfirmed and now - walk.last_frame > 1.2:
                    raise Halt("Spout sender new-frame notification unavailable; no retry")
                walk.check(now)
            if unconfirmed:
                # Ignore fallback publications at *every* automatic gate.
                # Retain the genuine-frame window until its normal gap limit
                # expires; a slower sender can still provide positive evidence.
                # A ready indication is revoked immediately until another
                # verified frame arrives, and old F8 presses cannot rearm.
                ready = None
                generation = (sample.generation if sample is not None
                              else getattr(source, "poll_generation", None))
                if arm_generation is not None and generation is not None:
                    guard(generation == arm_generation, "capture generation changed")
                if last_reason != "sender_new_unconfirmed":
                    log("[WAIT] Spoutの新規フレーム通知を確認できません。再取得のみでは自動入力しません")
                    last_reason = "sender_new_unconfirmed"
            elif sample is None:
                if arm_point is not None or walk:
                    raise Halt("capture disconnected; explicit restart required")
                ready_stable.reset()
                ready = None
                if last_reason != "disconnected":
                    log("[WAIT] Spout未接続。送信名を確認してください")
                    last_reason = "disconnected"
            elif not _sender_fresh(sample, now):
                if arm_generation is not None:
                    guard(sample.generation == arm_generation, "capture generation changed")
                if walk is None:
                    ready = None
                    ready_stable.reset()
                    if arm_point is not None:
                        raise Halt("stale capture during arm")
            elif (sample.generation, sample.sequence) != last_token:
                last_token = (sample.generation, sample.sequence)
                ob = observe(detector, sample, region)
                if ob.reason != last_reason:
                    log("[OBS] " + ob.reason)
                    last_reason = ob.reason
                original_position = initial.observe(ob, now, log=log) if initial is not None else True
                if walk is None:
                    if not original_position:
                        ready_stable.reset()
                        ready = None
                    valid = original_position and ready_stable.push(ob, generation=sample.generation,
                                                                     sequence=sample.sequence, at=sample.at)
                    old_ready = ready
                    ready = (ob, sample) if (valid and ob.kind == "song" and
                                            (mode == "down" or ob.slot == 0)) else None
                    if ready and not old_ready:
                        log(f"[READY] {mode} count={count} slot={SLOTS[ob.slot]}; F8押下・解放")
                else:
                    guard(sample.generation == arm_generation, "capture generation changed")
                    def save(current):
                        win.check()
                        if initial is not None:
                            initial.check_deadline(clock())
                        return recorder.record(current, stable_frames=walk.stable_frames,
                            stable_ms=round(1000*(sample.at-walk.stable_since)),
                            song_number=len(walk.route.starts))

                    def tap(key):
                        # Immediately recheck latest acquisition and actual foreground.
                        win.check()
                        current = source.poll()
                        guard(_sender_fresh(current, clock()) and current.generation == sample.generation
                              and current.sequence >= sample.sequence,
                              "latest sender frame unconfirmed/changed/disconnected before arrow")
                        latest = ob
                        if current.sequence != sample.sequence:
                            latest = observe(detector, current, region)
                            if initial is not None:
                                guard(initial.observe(latest, clock(), log=log),
                                      "initial reference moved after save; no arrow")
                            walk.route.last.require_unchanged(latest, walk.route.variant_policy,
                                  "selection changed immediately before arrow")
                            if key == "DOWN":
                                walk.route.require_down_evidence(latest,
                                      "adjacent row changed immediately before arrow")
                            if walk.route.last.variant_anchor:
                                Point.from_observation(ob, True).require_unchanged(
                                    latest, walk.route.variant_policy,
                                    "approved variant evidence changed immediately before arrow")
                        guard(_sender_fresh(current, clock()), "final selection verification too slow")
                        # Also reject a newly disconnected/generation-changed stream.
                        final = source.poll()
                        guard(_sender_fresh(final, clock()) and final.generation == current.generation
                              and final.sequence >= current.sequence
                              and final.image.size == current.image.size,
                              "sender frame unconfirmed/changed during final verification")
                        if final.sequence != current.sequence:
                            last_ob = observe(detector, final, region)
                            if initial is not None:
                                guard(initial.observe(last_ob, clock(), log=log),
                                      "initial reference moved at final verification; no arrow")
                            walk.route.last.require_unchanged(last_ob, walk.route.variant_policy,
                                  "selection changed at final verification")
                            if key == "DOWN":
                                walk.route.require_down_evidence(last_ob,
                                      "adjacent row changed at final verification")
                            if walk.route.last.variant_anchor:
                                Point.from_observation(latest, True).require_unchanged(
                                    last_ob, walk.route.variant_policy,
                                    "approved variant evidence changed during final verification")
                        guard(_sender_fresh(final, clock()), "final capture no longer fresh")
                        walk.check(clock())
                        if initial is not None:
                            initial.check_deadline(clock())
                        win.tap(key)

                    guard(original_position or walk.pending is None,
                          "initial reference moved after save; no arrow")
                    # A corroborated motion frame is not stationary evidence.
                    # Report it as unavailable to the initial stability gate
                    # so Walk counts freshness but resets its capture window.
                    initial_frame = (ob if original_position else replace(
                        ob, kind="unknown", reason="initial title motion; waiting for pinned position"))
                    walk.frame(initial_frame, generation=sample.generation, sequence=sample.sequence,
                               timestamp=sample.at, save=save, tap=tap, now=now)
                    if walk.last_confirmed is not None:
                        # Keep the pinned F8 evidence through the first key,
                        # including both fresh pre-send checks. A movement
                        # after a valid durable save stops without an input.
                        arm_point = None
                    if walk.last_key is not None or walk.done:
                        initial = None
                    if walk.done:
                        reason = walk.reason
                        return 0 if walk.completed else 1
            active = win.pressed(win.F8)
            if not started and arm_point is None and active and not latch and ready is not None:
                ob, s = ready
                if _sender_fresh(s, clock()):
                    win.arm()
                    initial = InitialSelection(ob, s)
                    arm_point = initial.point
                    arm_generation = s.generation
                    log("[ARMED] F8を離してください。フォーカス喪失・F9で停止")
            if not started and arm_point is not None and not active:
                win.check()
                # Do not use a frame from before F8 release.
                started = True
                walk = Walk(Route(mode, count, reverse, variant_policy=variant_policy),
                            clock(), clock=clock, log=log)
                ready = None
            latch = active
            sleep(.05)
    except KeyboardInterrupt:
        reason = "Ctrl+C"
        if walk:
            walk.stop(reason)
        return 1
    except Exception as exc:
        reason = str(exc)
        if walk:
            walk.stop(reason)
        else:
            log(f"[STOP] {reason}; explicit restart required")
        raise
    finally:
        win.disarm()
        recorder.finish(reason, songs=walk.songs if walk else 0,
                        adjacency=walk.adjacency_warnings if walk else 0)


def run_images(path, detector, recorder, *, once=False, region=None):
    path = proposal.safe_path(path)
    files = [path] if path.is_file() else sorted(
        f for f in path.iterdir() if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".webp"))
    saved = False
    reason = "image_complete"
    try:
        for file in files:
            try:
                with Image.open(proposal.safe_path(file)) as src:
                    frame = ImageOps.exif_transpose(src).convert("RGB")
                ob = detector.observe(apply_region(frame, region))
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                log(f"[REJECT] {file.name}: {exc}")
                continue
            log("[OBS] " + ob.reason)
            if ob.kind == "song":
                # Explicit offline still, not a live stability claim. All
                # output remains unassigned and requires human confirmation.
                recorder.record(ob, stable_frames=1, stable_ms=0)
                saved = True
                if once:
                    break
        return 0 if saved else 2
    except BaseException as exc:
        reason = str(exc)
        raise
    finally:
        recorder.finish(reason)


def _default_root(session):
    base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "sdvx-select-collection"
    return base / f"collection-{session:02d}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=str.lower, choices=("manual", "down", "all", "reviewnew"),
                        default="manual")
    parser.add_argument("--count", type=int, default=2)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--session", type=int, default=1)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--variants", type=Path, help="Allのみ：明示承認した表示差のローカルJSON")
    parser.add_argument("--sender", default="Spout_OBS_Filter")
    parser.add_argument("--rotate", choices=("auto", "0", "90", "180", "270"), default="auto")
    parser.add_argument("--flip-y", action="store_true")
    parser.add_argument("--region", type=int, nargs=4)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force-once", action="store_true")
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--input", type=Path)
    src.add_argument("--screen", action="store_true")
    src.add_argument("--simulate", action="store_true", help="送信なしの人工ルート試験")
    parser.add_argument("--review-dir", type=Path)
    parser.add_argument("--addon", type=Path)
    parser.add_argument("--condition")
    parser.add_argument("--prepare-only", action="store_true", help="PR4/5固定集合のみ準備")
    args = parser.parse_args(argv)
    if not (1 <= args.count <= 1000 and 1 <= args.session <= 999):
        parser.error("count 1..1000, session 1..999")
    if args.mode != "manual" and (args.input or args.screen or args.once or args.force_once):
        parser.error("画像・画面・単発撮影はmanualのみ")
    if args.variants and (args.mode != "all" or args.simulate):
        parser.error("--variants requires live All mode")
    if args.simulate:
        if args.mode not in ("down", "all"):
            parser.error("--simulate requires Down or All")
        from tools.select_collection_simulate import simulate
        return simulate(args.mode, args.count, args.reverse)
    if args.calibration is None:
        parser.error("--calibration is required")
    if not args.sender.strip():
        parser.error("Spout sender must not be empty")
    if args.mode != "reviewnew" and (args.prepare_only or args.review_dir or args.addon or args.condition):
        parser.error("review options require ReviewNew")
    root = args.out or _default_root(args.session)
    log(f"[START] mode={args.mode}, count={args.count}, sender={args.sender}, root={root}")
    log(f"[WAIT] 校正セットを読み込み中: {args.calibration}")
    try:
        if args.mode == "reviewnew":
            from tools.select_collection_review import review_round
            rounds = args.review_dir or root.with_name(root.name+"-reviews")
            if not args.prepare_only and os.name != "nt":
                raise ValueError("Windows版uvでGUIを起動するか --prepare-only を指定")
            session, path, resumed = review_round(root, rounds, args.calibration,
                addon=args.addon, condition=args.condition, status=log)
            log(f"[REVIEW] {'RESUME' if resumed else 'NEW'} {path}; 未承認、登録は未実行")
            if not args.prepare_only:
                from tools.select_review_ui import run_ui
                run_ui(session)
            return 0
        cal = load_calibration(args.calibration)
        detector = Detector(cal, args.rotate, args.flip_y)
        refs = tuple(args.calibration.parent / ref["image"] for ref in cal["identity"]["templates"])
        protected = (args.calibration, *refs, *((args.input,) if args.input else ()))
        variant_policy = False
        if args.mode == "all":
            from tools.select_collection_variants import ENV, load_policy
            config = args.variants or os.environ.get(ENV)
            if config:
                variant_policy = load_policy(config)
                if variant_policy.calibration_identity != cal["identity"]:
                    raise ValueError("variant policy calibration disagrees with collector")
                # The authorized references and calibration are read-only.
                # Never let collection create a lock/write in an overlapping
                # policy directory, even with env-based opt in.
                protected = (*protected, variant_policy.root)
                log("[VARIANTS] 明示承認した横移動用の表示差を照合します")
        log("[WAIT] 既存撮影の索引を検証中")
        with Catalog(root, protected=protected, status=log) as catalog:
            if catalog.progress:
                log("[RESUME HINT] " + json.dumps(catalog.progress, ensure_ascii=False))
            method = "image" if args.input else "screen" if args.screen else "spout"
            recorder = Recorder(catalog, args.mode, method, args.force_once,
                                capture_region=args.region)
            if args.input:
                return run_images(args.input, detector, recorder,
                                  once=args.once or args.force_once, region=args.region)
            source = (ScreenSource() if args.screen else
                      SpoutSource(args.sender, catalog.root / "receiver-logs",
                                  allow_fallback=args.mode == "manual"))
            try:
                if args.mode == "manual":
                    # Poll F9 only; manual never instantiates a key sender.
                    import ctypes
                    stop = lambda: bool(ctypes.windll.user32.GetAsyncKeyState(0x78) & 0x8000)
                    return run_manual(source, detector, recorder, once=args.once or args.force_once,
                                      region=args.region, stop=stop)
                from tools.select_collection_route import Win
                return run_auto(source, detector, recorder, Win(), mode=args.mode,
                                count=args.count, reverse=args.reverse, region=args.region,
                                variant_policy=variant_policy)
            finally:
                source.close()
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError, KeyboardInterrupt) as exc:
        log(f"[STOP] {exc}; 原本と確定撮影は保持。手動で位置を確認してください")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
