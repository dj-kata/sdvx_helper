"""Local SDVX selection image collector; no Portal or registration operations.

Default manual mode never creates a keyboard sender. Down and All explicitly
arm a foreground Windows game with F8; F9/Ctrl+C stop without auto-restart.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import time

from PIL import Image, ImageOps

from tools import select_propose as proposal
from tools import select_collection_capture as cap
from tools.select_collection_capture import (
    Catalog, Detector, Stable, TIMEOUT_MS, apply_region, load_calibration,
)
from tools.select_collection_route import Halt, SLOTS, StartReleased, guard, scan
from tools.select_collection_transition import View, movement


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
                or self.cached.sequence != token[1] or self.cached.at != at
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
        self.suspects = list(catalog.progress.get("possible_double_moves", []))
        if mode in ("down", "all"):
            self.low_quality_captures = catalog.progress.setdefault("low_quality_captures", [])
            guard(isinstance(self.low_quality_captures, list), "invalid low_quality_captures in progress")

    def record(self, ob, *, stable_frames=None, stable_ms=None, song_number=None, timing=None):
        guard(ob.kind == "song" and ob.slot in range(4), "not a verified song")
        if song_number is not None:
            guard(self.mode in ("all", "down") and type(song_number) is int and song_number > 0,
                  "invalid confirmed route song number")
        info = {"method": self.method, "collection_mode": self.mode,
                "stable_frames": stable_frames, "stable_ms": stable_ms,
                "geometry": ob.geometry, "observation_reason": ob.reason,
                "collection_slot": SLOTS[ob.slot], "still_input": self.method == "image",
                "capture_region": (list(self.capture_region)
                                   if self.capture_region is not None else None)}
        if timing is not None:
            info.pop("stable_frames")
            info.pop("stable_ms")
            info.update(timing)
        old = None if self.force else self.catalog.duplicate(
            ob.sig, parts=ob.parts, info=info, slot=SLOTS[ob.slot], levels=ob.levels)
        if old is None:
            path = self.catalog.save(ob.parts, ob.sig, info, force=self.force,
                                     slot=SLOTS[ob.slot], levels=ob.levels)
            status = "saved"
            self.saved += 1
            if timing is not None and ob.quality is not None and ob.quality.low:
                # Append only after commit, before the existing atomic progress write.
                self.low_quality_captures.append(dict(
                    song=song_number, slot=ob.slot + 1, difficulty=SLOTS[ob.slot],
                    level=ob.levels[ob.slot], observed_levels=list(ob.levels),
                    path=path.name, frame_ms=timing["elapsed_ms"],
                    sx=ob.quality.sx, sy=ob.quality.sy, quality_skipped=ob.quality.skipped,
                ))
        else:
            path, status = old, "duplicate"
            self.duplicates += 1
        if (song_number != self.song_number or not self.last
                or self.last[0].geometry != ob.geometry
                or self.last[0].levels != ob.levels
                or (song_number is None and not self.last[0].sig.same_song(ob.sig))):
            self.current_slots = {}
        self.song_number = song_number
        self.current_slots[SLOTS[ob.slot]] = {"capture": path.name, "status": status}
        self.last = (ob, path)
        if self.suspects and "capture" not in self.suspects[-1]:
            self.suspects[-1]["capture"] = path.name
        self.catalog.record_progress(possible_double_moves=self.suspects, last_confirmed={"capture": path.name, "slot": SLOTS[ob.slot],
            "levels": list(ob.levels), "status": status}, current_slots=self.current_slots,
            observed_empty_fourth=ob.levels[3] is None, stop_reason="collecting",
            saved_this_run=self.saved, duplicates_this_run=self.duplicates,
            next_manual_position="最後の確定曲を確認し、不足枠を手動で選択")
        self.log(f"[{status.upper()}] {path.name} slot={SLOTS[ob.slot]} "
                 f"saved={self.saved} duplicate={self.duplicates}; registry=unassigned")
        return status, path

    def finish(self, reason, *, songs=None, metrics=None):
        self.catalog.record_progress(stop_reason=reason, songs_this_run=songs,
            saved_this_run=self.saved, duplicates_this_run=self.duplicates,
            metrics=metrics, next_manual_position=
            "最後の確定楽曲・枠を確認し、不足分を選んで明示的に再開。以前のキーは再送しない")


def observe(detector, sample, region):
    return detector.observe(apply_region(sample.image, region))


def _fresh(sample, now, max_age=.35):
    return sample is not None and 0 <= now - sample.at <= max_age


def _sender_fresh(sample, now):
    return _fresh(sample, now) and getattr(sample, "sender_new", False) is True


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


QUALITY_MS = 400
QUALITY_LIMIT_MS = 900
MAX_COUNT = 10_000


class AcquisitionOrder:
    """High-water mark for *observations*, separate from the route's last image."""

    def __init__(self, first):
        self.generation = first.generation
        self.sequence, self.at = first.sequence, first.at
        self.previous = self.delta_ms = self.failure = None
        self.skipped = self.streak = self.longest = self.cached = 0
        self.seq_back = self.time_back = 0
        self.waiting_sender = False

    def reject(self, code, message):
        self.failure = code
        raise Halt(message)

    def note(self, sample):
        guard(type(sample.sequence) is int and sample.sequence >= 0, "invalid acquisition sequence")
        self.waiting_sender = False
        self.previous, self.sequence = self.sequence, sample.sequence
        previous_at, self.at = self.at, sample.at
        self.delta_ms = round((self.at - previous_at) * 1000, 9)
        return previous_at

    def advance(self, sample, now):
        previous_at = self.note(sample)
        if self.generation != sample.generation:
            self.reject("generation_changed", "sender changed")
        if getattr(sample, "sender_new", False) is not True:
            self.reject("sender_new_missing", "unconfirmed, stale or changed sender")
        self.seq_back += int(self.sequence < self.previous)
        self.time_back += int(self.at < previous_at)
        if self.seq_back:
            self.reject("acquisition_sequence_backward", "acquisition order lost")
        if self.time_back:
            self.reject("acquisition_timestamp_backward", "acquisition order lost")
        if self.sequence == self.previous and self.at != previous_at:
            self.reject("acquisition_sequence_time_conflict", "acquisition order lost")
        # A cached or tied publication never gets a fresh lease.
        if not _fresh(sample, now):
            code = "frame_stale"
            if self.at > now:
                code = "frame_future"
            elif self.streak and self.at == previous_at and self.sequence > self.previous:
                code = "equal_timestamp_stalled"
            self.reject(code, "unconfirmed, stale or changed sender")
        if self.sequence == self.previous:
            self.cached += 1
            return False
        if self.at == previous_at:
            self.skipped += 1
            self.streak += 1
            self.longest = max(self.longest, self.streak)
            return False
        self.streak = 0
        return True

    def diagnostics(self):
        return dict(previous_sequence=self.previous, current_sequence=self.sequence,
                    sequence_delta=None if self.previous is None else self.sequence - self.previous,
                    timestamp_delta_ms=self.delta_ms, equal_timestamp_skipped=self.skipped,
                    equal_timestamp_max_consecutive=self.longest, cached_frames=self.cached,
                    sequence_backward_count=self.seq_back, timestamp_backward_count=self.time_back)


def run_auto(source, detector, recorder, win, *, mode, count, reverse=False, region=None,
             clock=time.monotonic, sleep=time.sleep, log=log, monitor=None):
    """One input in flight. Times are receiver acquisition times, never poll counts."""
    guard(mode in ("down", "all") and 1 <= count <= MAX_COUNT, "invalid route")
    guard(type(QUALITY_MS) is int and 0 < QUALITY_MS <= QUALITY_LIMIT_MS <= TIMEOUT_MS, "invalid quality wait")
    guard(set(detector.calibration["digits"]) == set(range(10)), "incomplete digit calibration")
    history = recorder.low_quality_captures
    first_new = len(history)
    stats = dict(songs=0, crossings=0, keys=0, timeouts=0, possible_double=0,
                 quality_retries=0, quality_skipped_frames=0)
    reason = "interrupted"
    started = clock()
    last = geometry = None

    def read(*, skip_before=None):
        nonlocal last, geometry
        win.check()
        sample = source.poll()
        now = clock()
        win.check()
        if sample is None:
            if getattr(source, "poll_reason", None) != "sender_new_unconfirmed":
                order.reject("spout_disconnected", "Spout disconnected or unavailable")
            if getattr(source, "poll_generation", None) != order.generation:
                order.reject("generation_changed", "sender changed")
            order.waiting_sender = True
            return None
        # Check geometry even for ties and publications before the quality window.
        if sample.image.size != last.image.size:
            order.note(sample)
            order.reject("frame_size_changed", "capture geometry changed")
        if not order.advance(sample, now):
            return None
        last = sample
        if monitor is not None:
            monitor.trace.frames.fresh(now)
        if skip_before is not None and round(sample.at - skip_before, 9) < 0:
            # Only count a real skipped publication before the first target
            # observation. Neither cached polls nor initial F8 are samples.
            if monitor is not None:
                monitor.trace.skipped_decode()
            return None
        image = apply_region(sample.image, region)
        guard(image.size == geometry[0], "capture geometry changed")
        norm = cap.normalized_rgb(cap.oriented_pixels(image, geometry[2]), geometry)
        view = View(norm) if cap._ui_gate(norm) else None
        if monitor is not None:
            monitor.observe(last.at, view is not None)
        return view

    def acquire(origin, key=None, before=None, target=None, crossing=False):
        if monitor is not None:
            monitor.begin(key, origin)
        detected = key is None
        down = key == "DOWN"
        trace = monitor.trace if monitor is not None and key else None
        timeout = monitor.settings.direction(key)[2] if trace else TIMEOUT_MS
        deadline = origin + timeout / 1000
        earliest = origin + QUALITY_MS / 1000
        skipped = 0
        while clock() < deadline:
            sleep(.005)
            # After a horizontal change only the save frame needs decoding.
            view = read(skip_before=earliest if detected and not down and not crossing else None)
            if trace and monitor.loss is not None and clock() - origin >= TIMEOUT_MS / 1000:
                break  # No extended grace period for loss of selection UI.
            if view is None or not origin < last.at <= deadline:
                continue
            elapsed_ms = round((last.at - origin) * 1000, 6)
            if trace:
                trace.frame(view, target, last.at)
                guard(down or view.slot in (None, before.slot, target),
                      "selection changed to unexpected slot")
            if down:
                blank = view.slot is None and cap.blank_panel(view.panel)
                if monitor is not None:
                    # Pack-only evidence. No cached, out-of-window or invalid UI
                    # sample reaches this point. Never restart the DOWN clock.
                    if monitor.boundary(last.at, elapsed_ms, blank):
                        win.check()
                        guard(clock() <= deadline, "timeout: DOWN boundary")
                        monitor.confirmed = True
                        return None, None
                    if blank:
                        continue
                elif blank:
                    return None, None
            if not detected:
                field = before.change(view, down)
                if not field:
                    continue
                detected = True
                if trace:
                    trace.fields.update(first_change_field=field, first_change_ms=elapsed_ms)
                log(f"[CHANGE] key={key} field={field} ms={(last.at-origin)*1000:.1f}")
            elif down and elapsed_ms >= QUALITY_MS and not before.change(view, True):
                # An earlier change may have disappeared. Keep the original deadline.
                continue
            if view.slot is None or target is not None and view.slot != target:
                continue
            if trace and not down:
                trace.horizontal_observation(elapsed_ms)
            if crossing:
                if trace:
                    trace.close("crossing")
                stats["crossings"] += 1
                return view, None
            if elapsed_ms < QUALITY_MS:
                continue
            ob = cap.classify(view.image, detector.calibration, geometry, automatic=True)
            if ob.kind != "song":
                if trace:
                    trace.fields["classification_failures"] += 1
                continue
            if trace and down:
                trace.fields.setdefault("expected_ms", elapsed_ms)
            quality = cap.JacketQuality(*cap.quality_scores(ob.parts["jacket"]), skipped)
            win.check()
            if quality.low and elapsed_ms < QUALITY_LIMIT_MS:
                if not skipped:
                    target = ob.slot
                    stats["quality_retries"] += 1
                if trace:
                    trace.fields["quality_rejected_frames"] += 1
                skipped += 1
                stats["quality_skipped_frames"] += 1
                continue
            ob.quality = quality
            if trace:
                trace.fields["capture_ms"] = elapsed_ms
            return view, ob
        if trace:
            trace.fields["deadline_expired"] = clock() >= deadline
            trace.fields["last_fresh_age_ms"] = round(1000 * (clock()-last.at), 2)
        if trace and not down:
            trace.timeout(monitor.folder, win, detector, clock())
        stats["timeouts"] += 1
        raise Halt(f"timeout: {key or 'start'} {'selection' if detected else 'transition'}")

    def after_write(view, *, newer_than=None):
        # Refresh the baseline after disk I/O. A cached publication alone
        # cannot authorize another input.
        if monitor is not None:
            monitor.stage = "pre_input"
        deadline = clock() + .35
        while True:
            previous = last
            current = read()
            if newer_than is not None:
                guard(clock() < deadline, "no fresh pre-input frame")
                if last is not previous:
                    guard(current is not None, "selection changed before input")
                    unchanged(view, current)
                    if last.at > newer_than:
                        return current
            elif current is not None:
                break
            guard(clock() < deadline, "no fresh pre-input frame")
            sleep(.005)
        return unchanged(view, current)

    def unchanged(view, current):
        distance = view.jacket - current.jacket
        field = view.change(current, True, jacket_distance=distance)
        if current.slot != view.slot or field:
            log(f"[DIAG] slot_base=1 before={view.slot + 1} "
                f"after={current.slot + 1 if current.slot is not None else 'UNKNOWN'} "
                f"field={field or 'none'} jacket_distance={distance}")
            raise Halt("selection changed before input")
        return current

    def move(current, key, target=None, crossing=False):
        if monitor is not None and monitor.settings.direction(key)[1]:
            monitor.stage = "pre_input"
            until = clock() + monitor.settings.direction(key)[1] / 1000
            while clock() < until:
                sleep(.005)
                previous = last
                observed = read()
                if last is not previous:
                    guard(observed is not None, "selection changed during delay")
                    unchanged(current, observed)
            current = after_write(current, newer_than=clock())
            guard(_fresh(last, clock()), "no fresh pre-input frame")
        win.check()
        origin = clock()
        if monitor is not None:
            monitor.stage = "send"
            monitor.trace.start(key, current, target)
        try:
            win.tap(key)
        finally:
            if monitor is not None:
                monitor.trace.receipt(getattr(win, "last_tap_receipt", None))
        stats["keys"] += 1
        receipt = getattr(win, "last_tap_receipt", None)
        if receipt:
            origin = receipt["press"]["at"]
        after, ob = acquire(origin, key, current, target, crossing)
        if after is not None and key == "DOWN":
            result = movement(current.image, after.image)
            log(f"[MOVE] song={stats['songs']+1} {result}")
            if result == "possible_double":
                stats["possible_double"] += 1
                recorder.suspects.append(dict(song=stats["songs"]+1, previous=recorder.last[1].name))
        return after, ob, origin

    def save(ob, origin, event, *, new_song=False):
        elapsed = round((last.at-origin)*1000, 3)
        begin = clock()
        win.check()
        if monitor is not None:
            monitor.stage = "save"
        status, path = recorder.record(ob, song_number=stats["songs"] + int(new_song), timing={
            "quality_origin": event, "elapsed_ms": elapsed, "quality_ms": QUALITY_MS})
        if monitor is not None and event != "F8_release":
            monitor.trace.close(status)
        if new_song:
            stats["songs"] += 1
        save_ms = (clock() - begin) * 1000
        quality = ob.quality
        details = (f"song={stats['songs']} slot={ob.slot+1} difficulty={SLOTS[ob.slot]} "
                   f"frame_ms={elapsed} sx={quality.sx:.6f} sy={quality.sy:.6f} path={path.name}")
        accepted = quality.low and status == "saved"
        if accepted:
            log(f"[WARN] low quality at wait limit {details}")
        log(f"[CAPTURE] {details} origin={event} save_ms={save_ms:.1f} "
            f"quality_skipped={quality.skipped} low_quality_accepted={int(accepted)}")

    try:
        log("[WAIT] 楽曲を選択し、READY後にゲーム前面でF8を押して離す。F9停止")
        held = win.pressed(win.F8)
        ready = False
        while True:
            guard(not win.pressed(win.F9), "F9 stop")
            sample = source.poll()
            valid = False
            if _sender_fresh(sample, clock()) and sample.generation is not None:
                norm, geometry = detector.normalize(apply_region(sample.image, region))
                valid = norm is not None and View(norm).slot is not None
            # Sample after decoding so a short press need not span normalization.
            pressed = win.pressed(win.F8)
            if valid and ready and pressed and not held:
                try:
                    win.arm()
                except StartReleased:
                    log("[READY] F8 released before arming; press again")
                else:
                    last = sample
                    order = AcquisitionOrder(sample)
                    if monitor is not None:
                        monitor.order = order
                    break
            if valid and not ready:
                log("[READY] F8")
            ready, held = valid, pressed
            sleep(.005 if ready else .05)
        while win.pressed(win.F8):
            win.check()
            sleep(.01)
        started = origin = clock()
        if monitor is not None:
            monitor.trace.frames.start = started
        event = "F8_release"
        view, ob = acquire(origin)
        while view is not None:
            save(ob, origin, event, new_song=True)
            if mode == "all":
                seen = {view.slot}
                for target in scan(view.slot, 3 if ob.levels[3] is None else 4):
                    key = "RIGHT" if (target > view.slot) != reverse else "LEFT"
                    # Crossing a collected slot already provided a fresh
                    # pre-input frame. Only disk writes require a refresh.
                    current = after_write(view) if ob is not None else view
                    view, ob, origin = move(current, key, target, target in seen)
                    if target not in seen:
                        save(ob, origin, key)
                        seen.add(target)
            if stats["songs"] == count:
                break
            event = "DOWN"
            view, ob, origin = move(after_write(view), event)
        reason = "folder_boundary" if view is None else "count_limit"
        return 0
    except BaseException as exc:
        reason = str(exc) or type(exc).__name__
        raise
    finally:
        win.disarm()
        charts = recorder.saved + recorder.duplicates
        total = round((clock()-started)*1000, 2)
        stats.update(charts=charts, elapsed_ms=total, mean_ms=round(total/charts, 2) if charts else None,
                     saved=recorder.saved, duplicates=recorder.duplicates, reason=reason)
        captures = history[first_new:]
        stats["low_quality_accepted"] = len(captures)
        if captures:
            log(f"[LOW_QUALITY] {len(captures)} captures require review")
            for item in captures:
                log("song={song} slot={slot} difficulty={difficulty} level={level} "
                    "frame_ms={frame_ms} sx={sx:.6f} sy={sy:.6f} "
                    "quality_skipped={quality_skipped} path={path}".format(**item))
        log("[SUMMARY] " + json.dumps(stats, ensure_ascii=False))
        recorder.finish(reason, songs=stats["songs"], metrics=stats)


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
    parser.add_argument("--sender", default="Spout_OBS_Filter")
    parser.add_argument("--rotate", choices=("auto", "0", "90", "180", "270"), default="auto")
    parser.add_argument("--flip-y", action="store_true")
    parser.add_argument("--region", type=int, nargs=4)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--capture-only", action="store_true",
                        help="explicit Manual Once, F8 foreground capture only; no keyboard sender")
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
    if not (1 <= args.count <= MAX_COUNT and 1 <= args.session <= 999):
        parser.error(f"count 1..{MAX_COUNT}, session 1..999")
    if args.mode != "manual" and (args.input or args.screen or args.once or args.force_once):
        parser.error("画像・画面・単発撮影はmanualのみ")
    if args.capture_only and (args.mode != "manual" or not args.once or args.force_once
                              or args.input or args.screen or args.simulate or args.reverse):
        parser.error("--capture-only requires live Spout Manual --once; no other capture modes")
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
        log("[WAIT] 既存撮影の索引を検証中")
        with Catalog(root, protected=protected, status=log) as catalog:
            if catalog.progress:
                log("[RESUME HINT] " + json.dumps(catalog.progress, ensure_ascii=False))
            if args.capture_only:
                from tools.select_collection_manual import ManualCaptureStore, ManualForeground, run_capture_only
                # Never instantiate the keyboard sender or allow cached
                # Spout readback fallback for this evidence path.
                gate = ManualForeground()
                with gate.exclusive():
                    store = ManualCaptureStore(catalog, log=log)
                    source = SpoutSource(args.sender, catalog.root / "receiver-logs", allow_fallback=False)
                    try:
                        return run_capture_only(source, detector, store, gate, region=args.region, log=log)
                    finally:
                        source.close()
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
                win = Win()
                with win.exclusive():
                    return run_auto(source, detector, recorder, win, mode=args.mode,
                                    count=args.count, reverse=args.reverse, region=args.region)
            finally:
                source.close()
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError, KeyboardInterrupt) as exc:
        log(f"[STOP] {exc}; 原本と確定撮影は保持。手動で位置を確認してください")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
