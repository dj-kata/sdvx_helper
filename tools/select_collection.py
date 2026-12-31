"""Local SDVX selection image collector; no Portal or registration operations.

Default manual mode never creates a keyboard sender. Down and All explicitly
arm a foreground Windows game with F8; F9/Ctrl+C stop without auto-restart.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import sys
import time

from PIL import Image, ImageOps

from tools import select_propose as proposal
from tools import select_collection_capture as cap
from tools.select_collection_capture import (
    Catalog, Detector, Stable, apply_region, load_calibration,
)
from tools.select_collection_route import Halt, Point, Route, Walk, SLOTS, guard
from tools.select_collection_start import InitialSelection, SelectionRejected
from tools.select_collection_movement import MovementTrace
from tools.select_collection_timing import StartTiming, mark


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
        mark("duplicate_start")
        old = None if self.force else self.catalog.duplicate(
            ob.sig, parts=ob.parts, info=info, slot=SLOTS[ob.slot], levels=ob.levels)
        mark("duplicate_end")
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
        mark("progress_start")
        self.catalog.record_progress(last_confirmed={"capture": path.name, "slot": SLOTS[ob.slot],
            "levels": list(ob.levels), "status": status}, current_slots=self.current_slots,
            observed_empty_fourth=ob.levels[3] is None, stop_reason="collecting",
            saved_this_run=self.saved, duplicates_this_run=self.duplicates,
            next_manual_position="最後の確定曲を確認し、不足枠を手動で選択")
        mark("progress_end")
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


@dataclass(frozen=True, eq=False)
class _SourceEcho:
    """One fully classified Down source echo, scoped to its operation.

    Share recognition results only on exact normalized equality of every
    Detector input region. This is not a sample cache: each actual new
    acquisition still passes the route's full per-frame checks. A fully
    recognized pre-key frame is an eligible seed, but not a source-echo
    classification until the first post-key publication is checked.
    """

    witness: object
    generation: object
    sequence: int
    at: float
    size: tuple
    pixels: bytes
    full_pixels: bytes
    observation: object
    detector: object
    config: tuple
    classified: bool = True

    @staticmethod
    def configuration(detector):
        return (id(detector.calibration), detector.rotate, detector.flip_y, detector.last)

    @staticmethod
    def pending(witness, now):
        return (witness is not None and witness.key == "DOWN"
                and not witness.arrived and witness.skip is None
                and witness.conflict is None and 0 <= now-witness.at < .4)

    def evidence(self, image):
        if (self.configuration(self.detector) != self.config
                or image.size != self.size):
            return None
        return self.detector.echo_pixels(image, self.observation.geometry)

    def matches(self, witness, sample, image, pixels):
        return (witness is self.witness and sample.generation == self.generation
                and sample.sequence > self.sequence and sample.at > self.at
                and pixels is not None and pixels == self.pixels)

    @classmethod
    def from_observation(cls, witness, sample, image, ob, *, classified):
        origin = getattr(ob, "_source_echo_detector", None)
        if (type(origin) is not Detector or origin._echo_observation is not ob
                or origin._echo_configuration != cls.configuration(origin)
                or image.mode != "RGB"):
            return None
        pixels = origin.echo_pixels(image, ob.geometry)
        if pixels is None or pixels != origin._echo_pixels:
            return None
        return cls(witness, sample.generation, sample.sequence, sample.at,
                   image.size, pixels, image.tobytes(), ob, origin,
                   cls.configuration(origin), classified)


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


class OperationTrace:
    """Run-local operation IDs, actual API receipts and observed transitions.

    No images, path, foreground identity or inferred hardware event counts.
    A receipt is evidence of an API call, not evidence of game consumption.
    """
    def __init__(self, log, run_id=None):
        self.log = log
        self.run_id = run_id
        self.movement = None
        self.number = 0
        self.active = None

    @staticmethod
    def frame(sample):
        return {"sequence": sample.sequence, "at": sample.at}

    def emit(self, event, **fields):
        self.log("[OP] " + json.dumps({"event": event, "run_id": self.run_id, **fields},
                                     ensure_ascii=False, allow_nan=False))

    def begin(self, key, sample):
        self.number += 1
        self.active = {"id": self.number, "key": key, "request_frame": self.frame(sample),
                       "pre_send_frame": None, "adapter_called": False, "first_new_frame": None}
        return self.active

    def receipt(self, entry, win, error):
        actual = getattr(win, "last_tap_receipt", None) if entry["adapter_called"] else None
        entry["api_receipt"] = actual
        if error and not entry["adapter_called"] and not entry.get("verification_rejection"):
            entry["verification_rejection"] = {"stage":entry.get("verification_stage"),
                                                  "reason":error}
        self.emit("request_result", id=entry["id"], key=entry["key"],
                  request_frame=entry["request_frame"], pre_send_frame=entry["pre_send_frame"],
                  adapter_called=entry["adapter_called"], api_receipt=actual,
                  stop_reason=error, verification_rejection=entry.get("verification_rejection"),
                  **({"pre_send_timing_ms":entry["pre_send_timing_ms"],
                      "current_recognition_reused":entry.get("current_recognition_reused"),
                      "final_recognition_reused":entry.get("final_recognition_reused")}
                     if "pre_send_timing_ms" in entry else {}))

    def observe(self, sample):
        op = self.active
        if not op or op["first_new_frame"] is not None or op["pre_send_frame"] is None:
            return
        pre = op["pre_send_frame"]
        if sample.sequence > pre["sequence"] and sample.at > pre["at"]:
            op["first_new_frame"] = self.frame(sample)
            self.emit("first_new_frame", id=op["id"], frame=op["first_new_frame"])

    def end(self, walk, reason, sample=None):
        op = self.active
        if not op:
            return
        route = walk.route
        receipt = op.get("api_receipt") or {}
        press = receipt.get("press") or {}
        sent = op["adapter_called"] and press.get("status") not in ("not_attempted", "rejected")
        outcome = ("not_sent" if not sent else "not_applicable" if op["key"] != "DOWN"
                   else "unverified")
        details = {}
        if sent and op["key"] == "DOWN" and press.get("status") != "unknown":
            # A tap can raise before Walk resets the previous DOWN's result.
            # Only consult route diagnostics after this operation saw a new frame.
            if op["first_new_frame"] is not None:
                outcome = getattr(route, "adjacency_outcome", "unverified")
                details = getattr(route, "adjacency_detail", {})
            # F9, disconnect or track loss may end this operation before
            # Route.step assesses the destination. Preserve the first pair
            # without waiting for stability or changing the stop reason.
            witness = op.get("witness")
            if witness and witness.skip and "skip_frame" not in details:
                outcome, details = "suspected_skip", witness.skip
                fields = " ".join(f"{k}={v}" for k, v in details.items())
                self.log(f"[ROW] id={op['id']} outcome={outcome} {fields}")
        if self.movement:
            self.movement.finish(decision_sample=sample,
                                 failed=bool(reason and not walk.completed
                                             and reason not in ("single_operation_complete",
                                                                "passive_observation_complete",
                                                                "diagnostic_before_input")))
            self.movement = None
        self.emit("transition", id=op["id"], key=op["key"], first_new_frame=op["first_new_frame"],
                  decision_frame=self.frame(sample) if sample else None,
                  row_outcome=outcome,row_detail=details,stop_reason=reason)
        self.active = None


class _DiagnosticComplete(Halt):
    """An explicitly limited diagnostic reached its stop point."""


def _record_passive_tail(source, win, trace, clock, sleep, archive, comparison,
                         seq, at, deadline):
    """Strictly record after A has stopped; never call Detector/Route or send.

    The original observation deadline is retained. This phase is available
    only with an explicit local archive and a row conflict/skip stop.
    """
    while clock() < deadline:
        guard(not win.pressed(win.F9), "F9 stop")
        win._check_target()
        sample = source.poll()
        now = clock()
        guard(not win.pressed(win.F9), "F9 stop")
        win._check_target()
        guard(_sender_fresh(sample, now), "passive capture disconnected or stale")
        guard(sample.generation == trace.w.generation, "passive generation changed")
        if (sample.sequence, sample.at) != (seq, at):
            guard(sample.sequence > seq and sample.at > at, "passive publication regressed")
            seq, at = sample.sequence, sample.at
            # An in-window publication returned late must still veto E.
            # A new publication acquired after the deadline is out of scope.
            if at <= deadline:
                completed = now
                if comparison is not None:
                    # Record-only E failure must never mark the frozen A-D
                    # timeline incomplete. Record the E-specific gap only.
                    try:
                        comparison.observe_passive_record_only(sample, None, now)
                        completed = clock()
                        comparison.complete_passive(sample, completed, post=True)
                    except Exception:
                        comparison.post_gap = True
                if now <= deadline:
                    archive.note(sample, now, processed_at=completed, phase="post_a_stop", status="record_only")
        wait = min(.05, deadline-clock())
        if wait > 0:
            sleep(wait)
    return "passive_recording_deadline"


def _passive_down(source, detector, region, win, route, trace, clock, sleep, log, comparison=None,
                  archive=None, source_sample=None):
    """Compare publications only. The manual key time and count are unknown."""
    from tools.select_collection_passive_archive import PollTiming
    trace.start()
    if archive is not None:
        try:
            archive.start(source_sample, trace.w.source.geometry, region, trace.tags.get("run_id"), clock())
        except Exception:
            log("[WARN] Passive diagnostic source archive incomplete")
    log("[PASSIVE] 自動入力なし。画面を見ながら、できるだけ早く手動で↓を1回だけ押してください。5秒間観測、F9停止")
    start = clock()
    deadline = start + 5
    if comparison is not None:
        comparison.passive_start = start
    seq, at = trace.w.sequence, trace.w.at
    first_new = last_new = None
    status_counts = {}
    max_gap = None
    move_candidate_seen = destination_seen = False
    failure = None
    a_end = None
    record_reason = None
    pane_tracker = pane_state = None
    try:
        while clock() < deadline:
            guard(not win.pressed(win.F9), "F9 stop")
            win._check_target()  # Allow a manual arrow without sampling it.
            timing = PollTiming(archive) if archive is not None else None
            sample = source.poll()
            now = clock()
            if timing:
                timing.acquired(sample)
            with cap.passive_normalization(sample.image if sample is not None else None, region):
                # Keep safety checks below even if this poll crossed the
                # deadline. A publication outside the window is not evidence.
                if comparison is not None and (sample is None or sample.at <= deadline):
                    comparison_safe(comparison, "poll", sample, now)
                if timing:
                    timing.mark("comparison_ms")
                win._check_target()
                guard(_sender_fresh(sample, now), "passive capture disconnected or stale")
                guard(sample.generation == trace.w.generation, "passive generation changed")
                if (sample.sequence, sample.at) != (seq, at):
                    guard(sample.sequence > seq and sample.at > at, "passive publication regressed")
                    seq, at = sample.sequence, sample.at
                    if start < at <= deadline:
                        publication = dict(sequence=seq, at=at)
                        if first_new is None:
                            first_new = publication
                        if last_new is not None:
                            gap = at - last_new["at"]
                            max_gap = gap if max_gap is None else max(max_gap, gap)
                        last_new = publication
                        # Account for every publication, including one whose
                        # observation raises before it can be classified.
                        status = "processing_failed"
                        completed = None
                        try:
                            if timing:
                                timing.mark("validation_ms")
                            ob = observe(detector, sample, region)
                            if timing:
                                timing.mark("recognition_ms")
                            if comparison is not None:
                                comparison_safe(comparison, "observe", sample, ob, clock())
                            if timing:
                                timing.mark("metadata_ms")
                            route.observe_passive_down(ob, generation=sample.generation, sequence=seq,
                                                       at=at, after=start)
                            if timing:
                                timing.mark("rows_ms")
                            status = (trace.w.passive_state or "unverified"
                                      if ob.kind == "song" and ob.sig is not None else "unreadable")
                            # Passive diagnostic only: independent source/destination
                            # epochs, never replay a cached or unknown frame. Head
                            # candidates are deliberately excluded from auto input.
                            if getattr(ob,"parts",None) and status in ("source_echo","destination"):
                                from tools.select_collection_panes import PaneEvidence, compare_panes
                                if status != pane_state:
                                    pane_tracker = PaneEvidence(measure_candidates=True)
                                    pane_state = status
                                trace.w.passive_panes = pane_tracker.observe(
                                    cap._collection_text_masks(ob.parts,clipped_status=False),
                                    generation=sample.generation,sequence=seq,at=at)
                                if status == "destination":
                                    trace.w.pane_comparison = compare_panes(
                                        getattr(trace.w,"source_panes",None),trace.w.passive_panes)
                            else:
                                pane_tracker = pane_state = None
                                trace.w.passive_panes = None
                            if timing:
                                timing.mark("panes_ms")
                            destination_seen |= status == "destination"
                            move_candidate_seen |= bool(trace.w.arrived or
                                                        status in ("destination", "candidate", "skip", "contradiction"))
                            completed = clock()
                            if comparison is not None:
                                comparison_safe(comparison, "complete_passive", sample, completed)
                            trace.observe(sample, ob, None, False, completed-now)
                            if timing:
                                timing.mark("trace_ms")
                        finally:
                            status_counts[status] = status_counts.get(status, 0) + 1
                            if archive is not None:
                                try:
                                    j = getattr(trace.w, "jackets", None)
                                    archive.note(sample, now, processed_at=completed if completed is not None else clock(),
                                                 phase="a_active", status=status,
                                                 conflict=bool(trace.w.skip or trace.w.conflict is not None),
                                                 old_pairs=None if j is None else j.as_dict())
                                except Exception:
                                    archive.missing += 1
                                if timing:
                                    timing.mark("archive_ms")
                        guard(not trace.w.skip, "passive suspected skip")
                        guard(trace.w.conflict is None, "passive row contradiction")
            if timing:
                timing.mark("checks_ms")
            sleep(.05)
            if timing:
                timing.mark("wait_ms")
    except BaseException as exc:
        failure = "Ctrl+C" if isinstance(exc, KeyboardInterrupt) else str(exc)
        a_end = clock()
        if archive is not None and isinstance(exc, Halt) and failure in (
                "passive suspected skip", "passive row contradiction"):
            try:
                log("[PASSIVE_RECORD] A停止確定。元の5秒枠内で記録のみ継続、自動入力・保存なし")
                record_reason = _record_passive_tail(source, win, trace, clock, sleep, archive,
                                                     comparison, seq, at, deadline)
            except BaseException as record_exc:
                record_reason = ("Ctrl+C" if isinstance(record_exc, KeyboardInterrupt) else
                                 str(record_exc) if isinstance(record_exc, Halt) else "passive_recording_failed")
                # The original actual decision is authoritative; recording
                # exceptions are separate and must not overwrite it.
        raise
    finally:
        recording_end = clock()
        ended_at = recording_end if a_end is None else a_end
        if comparison is not None:
            comparison_safe(comparison, "trace_result", trace)
        trace.finish()
        skip_seen = trace.w.skip is not None
        conflict_seen = trace.w.conflict is not None
        confirmed = destination_seen and not skip_seen and not conflict_seen
        if failure is not None:
            outcome, message = "interrupted", "観測中断。自動試験へ進まず再確認してください"
        elif confirmed:
            outcome, message = "completed_move_confirmed", "観測完了・移動確認。目視結果と照合してください"
        else:
            outcome, message = "completed_unconfirmed", "観測完了・移動未確認。自動試験へ進まず再試験してください"
        # Keep the existing diagnostic completion/exit semantics. This
        # summary is independent of input authorization and key receipts.
        result = dict(trace.tags, outcome=outcome, message=message,
                      stop_reason=failure if failure is not None else "passive_observation_complete",
                      source=dict(sequence=trace.w.sequence, at=trace.w.at),
                      started_at=start, ended_at=ended_at,
                      first_new=first_new, last_new=last_new,
                      new_publications=sum(status_counts.values()), status_counts=status_counts,
                      first_new_wait_ms=round((first_new["at"]-start)*1000) if first_new else None,
                      max_gap_ms=round(max_gap*1000) if max_gap is not None else None,
                      move_candidate_seen=move_candidate_seen, skip_seen=skip_seen,
                      conflict_seen=conflict_seen)
        log("[PASSIVE_RESULT] " + json.dumps(result, ensure_ascii=False, allow_nan=False))
        if comparison is not None:
            comparison.actual["passive_outcome"] = outcome
            comparison.actual["passive_observed_until"] = ended_at
        if archive is not None:
            record_end = recording_end
            actual_reason = failure if failure is not None else "passive_observation_complete"
            archive.conclusion(start=start, deadline=deadline, old_end=ended_at,
                               old_reason=actual_reason, record_end=record_end,
                               record_reason=record_reason or actual_reason)
            if comparison is not None:
                comparison.passive_recorded_until = record_end
                comparison.passive_record_stop_reason = record_reason or actual_reason
            log("[PASSIVE_RECORD_RESULT] " + json.dumps(dict(trace.tags, a_ended_at=ended_at,
                a_stop_reason=actual_reason, record_ended_at=record_end,
                record_stop_reason=record_reason or actual_reason, deadline=deadline,
                retained_stages=len(archive.frames), missing=archive.missing, automatic_inputs=0),
                ensure_ascii=False, allow_nan=False))
    raise _DiagnosticComplete("passive_observation_complete")


class _WriteCheck:
    """One CPU task. The polling thread retains the UI, catalog and all keys."""

    def __init__(self, frame, start, end):
        self.frame, self.start, self.end = frame, start, end
        self.admitted = Event()
        self.messages = []
        self.ob = None

    def inspect(self, detector, region, track, walk, clock):
        # Complete admission before the writer continues. Only this task
        # owns the detector and pinned tracker until result() joins it.
        frame = self.frame
        try:
            self.started = clock()
            guard(_sender_fresh(frame, self.started), "stale save checkpoint; no arrow")
            track.poll(frame, frame.generation, self.started, unconfirmed=False)
            walk.begin_checkpoint(frame.generation, frame.sequence, frame.at, self.started)
        finally:
            self.admitted.set()
        self.ob = observe(detector, frame, region)
        self.recognized = clock()
        try:
            track.observe(self.ob, self.started, log=self.messages.append)
        finally:
            self.finished = clock()

    def confirm(self, timing, track, walk, log):
        # The only result crossing the write barrier is verification of
        # historical continuity. Never use it as a fresh send publication.
        error = self.job.exception()
        status = "new" if _sender_fresh(self.frame, self.started) else "stale"
        timing.poll(self.frame, self.end, self.start, status, "save_checkpoint",
                    processing_at=self.started)
        if self.ob is not None and not timing.closed:
            timing.observed(self.ob)
            if error is not None:
                timing.failure(track, error)
            timing.evaluated(track, self.ob)
            timing.current["times"].update(recognition_start=self.started,
                                           recognition_end=self.recognized, selection_end=self.finished)
        for message in self.messages:
            log(message)
        self.job.result()
        walk.require_pending(self.ob, track.tracking, checkpoint=True)


def comparison_safe(comparison, method, *args):
    """Instrumentation failures never replace a real route outcome."""
    try:
        return getattr(comparison,method)(*args)
    except Exception:
        comparison.mark_gap("comparison_instrumentation_failed",None)
        comparison.archive_reason = "comparison_instrumentation_failed"
        return None


def run_auto(source, detector, recorder, win, *, mode, count, reverse=False, region=None,
             diagnostic_archive=None, observe_down=False, diagnose_one=False,
             movement_archive=None, passive_archive=None, capture_passive_jackets=False,
             variant_policy=False, compare_movement=False, clock=time.monotonic, sleep=time.sleep, log=log):
    """Windows entry point with injected source/clock/key sink for regression."""
    if observe_down or diagnose_one:
        guard(observe_down != diagnose_one and diagnostic_archive is None and count == 2
              and (mode == "down" or diagnose_one and mode == "all"), "invalid movement diagnostic")
    guard(movement_archive is None or diagnose_one,
          "movement crops require a single-operation diagnostic")
    guard(passive_archive is None or observe_down,
          "passive crops require explicit passive observation")
    guard(not capture_passive_jackets or (passive_archive is not None and compare_movement),
          "passive jackets require passive frames and movement comparison")
    passive_record = None
    if passive_archive is not None:
        from tools.select_collection_passive_archive import PassiveArchive
        passive_record = PassiveArchive(passive_archive)
    guard(not compare_movement or (observe_down or diagnose_one),
          "movement comparison requires explicit passive or single operation diagnostic")
    comparison = None
    if compare_movement:
        from tools.select_collection_shadow_replay import ComparisonSession
        comparison = ComparisonSession(detector,region)
    field_archive = field_polls = None
    if diagnose_one:
        from tools.select_collection_field_archive import FieldArchive, FieldPollingTrace
        field_polls = FieldPollingTrace()
        if movement_archive is not None:
            field_archive = FieldArchive(movement_archive)
    # READY means a fresh, corroborated selection can be pinned by F8.
    # It does not mean the title is stationary or a capture is authorized.
    last_token = None
    ready = None
    previous_candidate = None
    ready_announced = False
    rejection = "新規フレームで対象曲と譜面枠を確認中"
    rejection_code = "candidate_missing"
    rejected_digits = None
    arm_point = None
    initial = None
    selection_track = None
    arm_generation = None
    walk = None
    started = False
    reason = "manual_stop"
    last_reason = None
    latch = win.pressed(win.F8)  # held at launch cannot arm
    timing = StartTiming(clock)
    operations = OperationTrace(log, timing.trial)
    if comparison is not None:
        comparison.run_id = timing.trial
    last_observed_sample = None
    # Keep save checkpoints on the polling thread in acquisition order.
    # Each pending arrow retains its own pinned selection until the tap.
    checkpoints = []
    worker = None
    in_flight = None
    caught_up = False
    poll_pending = False
    source_echo = None

    def checkpoint(*, phase="boundary"):
        # One publication in processing and at most one waiting behind it.
        guard(len(checkpoints) < 2, "save checkpoint backlog")
        start = clock()
        frame = source.poll()
        checkpoints.append((frame, start, clock(), phase))

    try:
        log("[WAIT] 楽曲を選択し、READY後にゲームを前面にしてF8を押して離す。F9停止")
        if latch:
            log("[WAIT] 起動時のF8長押しは受付しません。一度離してください")
        while True:
            switching = False
            exact_echo = False
            if win.pressed(win.F9):
                raise Halt("F9 stop")
            if started or arm_point is not None:
                win.check()
            intermediate = bool(checkpoints)
            measure_poll = (field_polls is not None and operations.movement is not None
                            and operations.active is not None and not intermediate)
            poll_op = operations.active["id"] if measure_poll else None
            poll_origin = operations.movement.w.at if measure_poll else None
            if intermediate:
                sample, poll_start, poll_end, phase = checkpoints.pop(0)
            else:
                poll_start = None if timing.closed and not measure_poll else clock()
                sample = source.poll()
                poll_end = clock()
            now = clock() if intermediate else poll_end
            if comparison is not None and comparison.active:
                comparison_safe(comparison, "poll", sample, now)
            unconfirmed = _unconfirmed_sender(source, sample)
            pending_witness = walk.route._arrow_witness if walk is not None else None
            echo_wait = (not intermediate and not unconfirmed and _sender_fresh(sample, now)
                         and isinstance(sample.image, Image.Image)
                         and _SourceEcho.pending(pending_witness, now))
            if (source_echo is not None and sample is not None and not unconfirmed
                    and source_echo.witness is pending_witness
                    and sample.generation == source_echo.generation
                    and sample.sequence == source_echo.sequence):
                cached = apply_region(sample.image, region)
                # A declared immutable sender acquisition cannot change
                # under its token. Ignoring changed pixels here could hide
                # a skip or contradictory frame before the next fresh one.
                unchanged = (sample.at == source_echo.at and cached.mode == "RGB"
                             and cached.size == source_echo.size
                             and cached.tobytes() == source_echo.full_pixels)
                if not unchanged:
                    # A pre-key seed is NOT a post-key publication. It may
                    # still be returned at the key boundary; discard it and
                    # wait for the genuinely newer acquisition as before.
                    # Once an actual post-key echo was classified under this
                    # token, mutation instead means broken acquisition
                    # identity and must stop (never skip contradictory data).
                    guard(not source_echo.classified,
                          "cached source acquisition changed")
                    source_echo = None
            if (source_echo is not None and
                    (not echo_wait or source_echo.witness is not pending_witness
                     or sample.generation != source_echo.generation)):
                source_echo = None
            if not timing.closed or measure_poll:
                status = ("unconfirmed" if unconfirmed else "disconnected" if sample is None
                          else "cached" if (sample.generation, sample.sequence) == last_token
                          else "new" if _sender_fresh(sample, now) else "stale")
            poll_pending = measure_poll
            recognition_ms = arrival_ms = None
            panel_ocr_reused = False
            exact_echo = False
            if not timing.closed:
                stage = ("post_save" if timing.saved else "settling" if started else
                         "armed" if arm_point is not None else "candidate")
                timing.poll(sample, poll_end, poll_start, status,
                            "save_checkpoint" if intermediate else stage, processing_at=now)
            if intermediate:
                guard(not unconfirmed, "sender notification unavailable at save checkpoint; no arrow")
                guard(sample is not None, "disconnected at save checkpoint; no arrow")
                guard(_sender_fresh(sample, poll_end) and _sender_fresh(sample, now),
                      "stale save checkpoint; no arrow")
                guard(sample.generation == arm_generation
                      and (phase in ("lookahead", "drain") or sample.at <= walk._after),
                      "save checkpoint generation/time changed")
                guard((sample.generation, sample.sequence) != last_token,
                      "cached save checkpoint; no arrow")
                # Poll between costly checks. Finish with one incremental
                # comparison to drain the queue even under sustained load.
                # Never chain another poll behind the drain publication.
                if not checkpoints and now - poll_end >= .05:
                    if phase == "boundary":
                        checkpoint(phase="lookahead")
                    elif phase == "lookahead":
                        checkpoint(phase="drain")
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
                if (walk is not None and (sample is None
                        or (sample.generation, sample.sequence) != last_token)):
                    walk.route.break_horizontal_echo_history()
                # Ignore fallback publications at *every* automatic gate.
                # Retain the genuine-frame window until its normal gap limit
                # expires; a slower sender can still provide positive evidence.
                # A ready indication is revoked immediately until another
                # verified frame arrives, and old F8 presses cannot rearm.
                ready = None
                rejection = "送信元の新規フレーム未確認"
                rejection_code, rejected_digits = "sender_unconfirmed", None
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
                previous_candidate = None
                ready = None
                rejection = "送信元未接続"
                rejection_code, rejected_digits = "disconnected", None
                if last_reason != "disconnected":
                    log("[WAIT] Spout未接続。送信名を確認してください")
                    last_reason = "disconnected"
            elif not _sender_fresh(sample, now):
                if walk is not None and (sample.generation, sample.sequence) != last_token:
                    walk.route.break_horizontal_echo_history()
                if arm_generation is not None:
                    guard(sample.generation == arm_generation, "capture generation changed")
                if walk is None:
                    ready = None
                    previous_candidate = None
                    rejection = "映像の鮮度未確認"
                    rejection_code, rejected_digits = "stale_frame", None
                    if arm_point is not None:
                        raise Halt("stale capture during arm")
            elif (sample.generation, sample.sequence) != last_token:
                last_token = (sample.generation, sample.sequence)
                if (walk is not None and walk.route._arrow_witness is not None
                        and not walk.route.arrival_fresh(generation=sample.generation,
                                                         sequence=sample.sequence,at=sample.at,
                                                         after=walk._after)):
                    # A cached final probe or publication during the key hold
                    # is not a post-key acquisition. Do not spend stability
                    # credit, or let it mint a destination tracking identity.
                    source_echo = None
                    prior_wait = clock() if measure_poll else None
                    sleep(.05)
                    if measure_poll:
                        field_polls.note(operation=poll_op, sample=sample,
                                         pre_send_at=poll_origin, status=status,
                                         poll_start=poll_start, poll_end=poll_end,
                                         wait_start=prior_wait, requested=.05,
                                         wait_end=clock(), switching=False,
                                         recognition_ms=recognition_ms, arrival_ms=arrival_ms,
                                         recognition_reused=exact_echo, panel_ocr_reused=panel_ocr_reused)
                        poll_pending = False
                    continue
                timing.mark("recognition_start")
                recognition_start = clock() if measure_poll else None
                # Exact equality of the complete normalized Detector
                # input envelope is sufficient; a changed relevant pixel
                # still takes the ordinary recognition path. Keep full
                # raw pixels separately to detect mutable cached tokens.
                echo_image = apply_region(sample.image, region) if echo_wait else None
                echo_pixels = (source_echo.evidence(echo_image)
                               if echo_image is not None and source_echo is not None
                               else None)
                exact_echo = (echo_pixels is not None and source_echo is not None
                              and source_echo.matches(pending_witness, sample,
                                                      echo_image, echo_pixels))
                echo_reference = source_echo
                source_echo = None
                if intermediate and phase == "drain" and type(detector) is Detector:
                    caught_up = True
                    pinned = initial or selection_track
                    guard(pinned is not None, "missing checkpoint reference")
                    ob = detector.observe_checkpoint(apply_region(sample.image, region), pinned.reference)
                elif exact_echo:
                    # All facts (including neighboring rows and vetoes)
                    # came from exactly equal pixels. The new token is
                    # still passed to prepare_down_arrival and Walk.
                    ob = replace(echo_reference.observation)
                elif (diagnose_one and echo_image is not None and echo_reference is not None
                        and type(detector) is Detector
                        and echo_reference.detector is detector
                        and sample.generation == echo_reference.generation
                        and sample.sequence > echo_reference.sequence
                        and sample.at > echo_reference.at):
                    ob = detector.observe_continuation(echo_image, echo_reference.observation)
                elif echo_image is not None:
                    ob = detector.observe(echo_image)
                else:
                    ob = observe(detector, sample, region)
                if measure_poll:
                    panel_ocr_reused = not exact_echo and bool(getattr(ob,"_panel_ocr_reused",False))
                    recognition_ms = (clock()-recognition_start)*1000
                    arrival_start = clock()
                timing.observed(ob)
                if comparison is not None and comparison.active:
                    comparison_safe(comparison, "observe", sample, ob, clock())
                last_observed_sample = sample
                if walk:
                    operations.observe(sample)
                if ob.reason != last_reason:
                    log("[OBS] " + ob.reason)
                    last_reason = ob.reason
                down_status = None
                if walk is not None and walk.route.waiting == "DOWN" and walk.route._arrow_witness is not None:
                    down_status = walk.route.prepare_down_arrival(
                        ob, generation=sample.generation, sequence=sample.sequence,
                        at=sample.at, after=walk._after)
                if exact_echo and echo_reference.classified:
                    guard(down_status == "source_echo", "exact source echo no longer matches route")
                if (echo_image is not None and down_status == "source_echo"
                        and _SourceEcho.pending(pending_witness, clock())):
                    if exact_echo:
                        source_echo = replace(echo_reference, sequence=sample.sequence,
                                              at=sample.at, observation=ob,
                                              full_pixels=echo_image.tobytes(), classified=True)
                    else:
                        source_echo = _SourceEcho.from_observation(
                            pending_witness, sample, echo_image, ob, classified=True)
                if measure_poll:
                    arrival_ms = (clock()-arrival_start)*1000
                # Each accepted key consumes its old tracking identity. A
                # subsequent ordinary slot/row gets a new candidate from
                # genuine observations; Route still validates the transition
                # from the previous saved selection independently.
                if (walk is not None and initial is None and selection_track is None
                        and walk.route.waiting is not None
                        and walk.route.arrival_fresh(generation=sample.generation,
                                                     sequence=sample.sequence,at=sample.at,
                                                     after=walk._after)
                        and ob.kind == "song" and ob.parts is not None and walk.route.last is not None):
                    old = walk.route.last
                    waiting = walk.route.waiting
                    if waiting == "DOWN":
                        candidate = down_status == "destination"
                    else:
                        candidate = ob.slot == old.slot + (1 if waiting==walk.route.up else -1)
                    if candidate and walk.route.variant_policy and waiting != "DOWN":
                        # Local approval is not a global tracking disable.
                        # Only the established EXH/fourth-slot exception
                        # crossing retains its own pinned-reference gate;
                        # ordinary movements need new continuous evidence
                        # even when a different chart has local approval.
                        candidate = not walk.route._crossing_anchors(
                            Point.from_observation(ob), waiting)
                    if candidate:
                        # Pin every ordinary destination, not only titles
                        # touching an edge. Near-margin one-pixel motion can
                        # satisfy the coarse match with both edges blank.
                        # InitialSelection itself starts the expensive
                        # marquee tracker only for clipping-risk masks.
                        selection_track = InitialSelection(ob,sample)
                active_track = initial or selection_track
                rejected = False
                movement_rejection_code = None
                try:
                    if walk is not None:
                        # The first frame used by a new destination tracker binds
                        # to that tracker only, not a previously consumed ID.
                        arrival_identity = selection_track.identity if selection_track is not None else None
                        quality_change = walk.route.observe_arrival(ob,generation=sample.generation,
                                                   sequence=sample.sequence,at=sample.at,
                                                   after=walk._after,identity=arrival_identity,
                                                   origin=selection_track is not None
                                                          and selection_track.reference is ob,
                                                   diagnose_departed_glow=diagnose_one)
                        witness = walk.route._arrow_witness
                        if quality_change == "quality_refined":
                            # Only the operation's separately proved artwork
                            # refinement opens a fresh quality stability window.
                            guard(selection_track is not None and initial is None
                                  and selection_track.identity == witness.identity,
                                  "refined destination lost original arrival identity")
                            selection_track = InitialSelection(ob,sample)
                            selection_track.identity = witness.identity
                            active_track = selection_track
                            walk.restart_stationary_window(selection_track.identity)
                        switching = (witness is not None and not witness.arrived
                                     and (witness.key == "DOWN" or ob.kind != "song"
                                          or ob.slot == witness.source.slot))
                    if active_track is None:
                        original_position = True
                    elif active_track is selection_track or active_track.tracked_authorized:
                        original_position = active_track.observe_fresh(
                            ob,sample,now,log=log,
                            fading_slot=(witness.quality_fading_slot
                                         if active_track is selection_track and witness is not None
                                         and witness.quality_state == "pending" else None))
                    else:
                        original_position = active_track.observe(ob, now, log=log)
                    if (walk is not None and selection_track is not None
                            and walk.route._arrow_witness is not None
                            and walk.route._arrow_witness.arrived):
                        w = walk.route._arrow_witness
                        from tools.select_collection_panes import compare_panes
                        w.pane_comparison = compare_panes(w.source_panes,selection_track.pane_snapshot)
                        # Advisory only for DOWN, where artwork/row evidence is
                        # primary. Complete independent fixed-glyph conflicts
                        # veto horizontal same-song movement.
                        if (w.key != "DOWN" and not w.source.variant_anchor
                                and w.pane_comparison.contradiction):
                            raise Halt("fixed pane contradiction during difficulty movement")
                except Halt as exc:
                    rejected = True
                    movement_rejection_code = (exc.code if isinstance(exc, SelectionRejected)
                                               else "route_or_tracking_rejected")
                    if active_track is not None:
                        timing.failure(active_track, exc)
                    if active_track is not None and ob.parts is not None and active_track.reference.parts is not None:
                        # Separate raw differences, digit continuity and actual tracking.
                        from tools.select_collection_variants import _region_stats
                        from tools.select_collection_start import digit_failures
                        try:
                            trace = active_track.evaluated_trace
                            report = {"stage": "arrival" if active_track is selection_track else "initial",
                                      "operation_id": operations.active["id"] if operations.active else None,
                                      "reference": {"sequence": active_track.reference_token[0],
                                                    "at": active_track.reference_token[1]},
                                      "observed": operations.frame(sample),
                                      "reason_code": movement_rejection_code,
                                      "tracking": trace.status if trace else "not evaluated",
                                      "digit_failures": digit_failures(active_track.reference, ob),
                                      "reference_levels": active_track.reference.levels,
                                      "observed_levels": ob.levels,
                                      "reference_geometry": active_track.reference.geometry,
                                      "observed_geometry": ob.geometry,
                                      "regions": _region_stats(ob.parts, active_track.reference.parts)}
                            log("[START_EVIDENCE] " + json.dumps(report, ensure_ascii=False, allow_nan=False))
                        except (ValueError, TypeError, KeyError, AttributeError):
                            log("[START_EVIDENCE] comparison unavailable")
                    raise
                finally:
                    if active_track is not None:
                        timing.evaluated(active_track, ob)
                    if operations.movement:
                        operations.movement.observe(sample, ob, active_track, rejected, clock()-poll_end,
                                                    rejection_code=movement_rejection_code)
                if walk is None:
                    ready = None
                    if arm_point is None:
                        # A previous independently established same-selection
                        # publication plus the current valid slot is enough
                        # to accept a gesture. This does not grant a single
                        # frame of the post-release .60 s stability window.
                        valid = (ob.kind == "song" and ob.sig is not None
                                 and type(ob.slot) is int and 0 <= ob.slot < 4
                                 and ob.levels is not None and len(ob.levels) == 4
                                 and ob.levels[ob.slot] is not None
                                 and (mode == "down" or ob.slot == 0))
                        if valid and previous_candidate is not None:
                            prior, prior_sample = previous_candidate
                            if (sample.generation == prior_sample.generation
                                    and sample.sequence > prior_sample.sequence
                                    and 0 < sample.at-prior_sample.at <= .40
                                    and sample.image.size == prior_sample.image.size):
                                timing.compared(prior_sample.at, prior.slot, ob.slot)
                                try:
                                    InitialSelection(prior, prior_sample, track_temporal=False).observe(ob, now, log=lambda _: None)
                                    ready = (ob, sample)
                                except Halt as exc:
                                    rejection = str(exc)
                                    rejection_code, rejected_digits = "selection_unverified", None
                                    if isinstance(exc, SelectionRejected):
                                        rejection_code, rejected_digits = exc.code, exc.digits
                            else:
                                rejection = "連続した新規フレームを確認中"
                                rejection_code, rejected_digits = "candidate_discontinuous", None
                        else:
                            rejection = "対象曲・譜面枠が未確定または連続観測不足"
                            rejected_digits = None
                            if valid:
                                rejection_code = "candidate_missing"
                            elif mode == "all" and ob.kind == "song" and ob.slot in (1, 2, 3):
                                rejection_code = "nov_required"
                                timing.current["slot"] = ob.slot
                            else:
                                rejection_code = "song_unavailable"
                        previous_candidate = (ob, sample) if valid else None
                        if ready is not None and not ready_announced:
                            log(f"[READY] {mode} count={count}; F8受付可能（撮影は解放後の安定確認から）")
                            ready_announced = True
                else:
                    guard(sample.generation == arm_generation, "capture generation changed")
                    def retain_static_arrival():
                        point = walk.route.last
                        if point is not None and point.static_arrival_identity is not None:
                            guard(active_track is not None and active_track.identity == point.static_arrival_identity,
                                  "stationary arrival candidate lost")
                            active_track.static_arrival_rows = point.static_arrival_rows

                    def save(current):
                        nonlocal worker, in_flight
                        retain_static_arrival()
                        if comparison is not None and comparison.active:
                            comparison_safe(comparison, "ready", sample, clock(), True)
                            comparison_safe(comparison, "record_stability", walk.stable_since,
                                            walk.stable_frames, sample.at)
                        win.check()
                        if active_track is not None:
                            active_track.check_deadline(clock())
                        diagnose = getattr(walk.route.variant_policy, "diagnose", None)
                        if diagnose is not None:
                            log("[VARIANT_SAVE] " + json.dumps(diagnose(current),
                                                             ensure_ascii=False, allow_nan=False))
                        # A receiver publication may already have consumed
                        # part of its freshness budget on delivery. Admit it
                        # before storage, then overlap recognition with I/O.
                        bridge = (walk.route.waiting is not None and active_track is not None
                                  and active_track.tracked_authorized and clock() - sample.at >= .05)
                        if bridge:
                            checkpoint()
                            frame, start, end, _ = checkpoints[-1]
                            # If either panel has changed since the pinned
                            # reference, budget for full recognition even on
                            # immediate delivery. This only schedules work.
                            changed = any(current.parts[k] != active_track.reference.parts[k]
                                          for k in ("levels", "difficulty"))
                            if (_sender_fresh(frame, end) and (frame.at < end or changed)
                                    and frame.generation == arm_generation and type(frame.sequence) is int
                                    and frame.sequence > sample.sequence
                                    and frame.at > sample.at):
                                if worker is None:
                                    worker = ThreadPoolExecutor(max_workers=1)
                                in_flight = _WriteCheck(frame, start, end)
                                checkpoints.pop()
                                in_flight.job = worker.submit(in_flight.inspect, detector, region,
                                                              active_track, walk, clock)
                                in_flight.admitted.wait()
                        with timing.recording():
                            result = recorder.record(current, stable_frames=walk.stable_frames,
                                stable_ms=round(1000*(sample.at-walk.stable_since)),
                                song_number=len(walk.route.starts))
                            if not timing.closed:
                                status = result[0] if isinstance(result, tuple) else result
                                timing.current["record"] = status if status in ("saved", "duplicate") else "invalid"
                        if bridge and clock() - end >= .05:
                            # After the parallel check joins, only this frame
                            # remains. Process it and poll immediately. Time
                            # spent joining is not a second queued analysis.
                            checkpoint(phase="parallel" if in_flight is not None else "boundary")
                        return result

                    def pre_send_poll(previous):
                        # When draining a backlog ends in a burst of fast
                        # checks, return to the normal publication cadence.
                        # Count analysis time toward that interval. Neither
                        # the acquisition timestamps nor deadlines move.
                        if caught_up:
                            remaining = .05 - (clock() - previous.at)
                            if remaining > 0:
                                sleep(remaining)
                                guard(not win.pressed(win.F9), "F9 stop")
                                win.check()
                                walk.check(clock())
                        return source.poll()

                    def verify_selection(track, observation, acquisition, stage, entry, prior, prior_sample, key):
                        previous = track.last_observation if track else prior
                        previous_token = track.last_observation_token if track else (prior_sample.sequence,prior_sample.at)
                        reference = track.reference if track else ob
                        reference_token = track.reference_token if track else (sample.sequence,sample.at)
                        try:
                            if track is not None:
                                stable = (track.observe_fresh(observation,acquisition,clock(),log=log)
                                          if track.tracked_authorized or track.static_arrival_rows is not None
                                          else track.observe(observation,clock(),log=log))
                                guard(stable,("initial reference moved after save; no arrow" if stage=="current"
                                              else "initial reference moved at final verification; no arrow"))
                            evidence = track.tracking if track else None
                            walk.route.last.require_unchanged(observation,walk.route.variant_policy,
                                  ("selection changed immediately before arrow" if stage=="current" else "selection changed at final verification"),tracking=evidence)
                            if key == "DOWN":
                                walk.route.require_down_evidence(observation,
                                      ("adjacent row changed immediately before arrow" if stage=="current" else "adjacent row changed at final verification"),tracking=evidence)
                            if walk.route.last.variant_anchor:
                                Point.from_observation(prior,True).require_unchanged(
                                    observation,walk.route.variant_policy,
                                    ("approved variant evidence changed immediately before arrow" if stage=="current" else "approved variant evidence changed during final verification"))
                            if track is not None:
                                track.observe_pane_sample(observation, acquisition)
                                track.last_observation_token = (acquisition.sequence,acquisition.at)
                        except Halt as exc:
                            from tools.select_collection_movement import _row
                            from tools.select_collection_jackets import observation_rows
                            current_rows = observation_rows(observation)
                            def comparison(original):
                                return {k:_row(v,current_rows.get(k),tracked=k=="selected")
                                        for k,v in observation_rows(original).items()}
                            trace = track.evaluated_trace if track else None
                            entry["verification_rejection"] = {
                                "stage":stage, "reason":str(exc),
                                "observed":operations.frame(acquisition),
                                "generation_matches":acquisition.generation==sample.generation,
                                "reference":{"sequence":reference_token[0],"at":reference_token[1],
                                             "rows":comparison(reference)},
                                "previous":{"sequence":previous_token[0],"at":previous_token[1],
                                            "rows":comparison(previous)},
                                "panes":[dict(status=x.status,dx=x.motion,positive=x.latest_positive)
                                         for x in trace.panes] if trace else None}
                            raise

                    def pre_send_observe(acquisition, prior, previous):
                        # Reuse only a full, exact normalized input from
                        # the immediately prior verified publication.
                        # The caller still validates every new acquisition
                        # with verify_selection and all final guards.
                        origin = getattr(prior, "_source_echo_detector", None)
                        if (type(origin) is Detector and origin._echo_observation is prior
                                and origin._echo_configuration == _SourceEcho.configuration(origin)
                                and acquisition.at > previous.at):
                            image = apply_region(acquisition.image, region)
                            pixels = origin.echo_pixels(image, prior.geometry)
                            if pixels is not None and pixels == origin._echo_pixels:
                                equivalent = replace(prior)
                                equivalent._source_echo_detector = origin
                                origin._echo_observation = equivalent
                                return equivalent, True
                            if diagnose_one and origin is detector:
                                # First validate the byte-exact panel
                                # provenance only on the isolated field
                                # diagnostic path. Keep ordinary traversal
                                # and queued-save verification unchanged.
                                return detector.observe_continuation(image, prior), False
                        return observe(detector, acquisition, region), False

                    def send(key, entry):
                        nonlocal source_echo
                        timestamps = {} if field_polls is not None else None
                        def stamp(name):
                            if timestamps is not None:
                                timestamps[name] = clock()

                        # Immediately recheck latest acquisition and actual foreground.
                        entry["verification_stage"] = "current"
                        stamp("start")
                        win.check()
                        stamp("current_poll_start")
                        current = pre_send_poll(sample)
                        stamp("current_poll_end")
                        guard(_sender_fresh(current, clock()) and current.generation == sample.generation
                              and current.sequence >= sample.sequence,
                              "latest sender frame unconfirmed/changed/disconnected before arrow")
                        latest = ob
                        if current.sequence != sample.sequence:
                            latest, reused = pre_send_observe(current, ob, sample)
                            if timestamps is not None:
                                entry["current_recognition_reused"] = reused
                                entry["current_panel_ocr_reused"] = not reused and bool(getattr(latest,"_panel_ocr_reused",False))
                            stamp("current_recognition_end")
                            verify_selection(active_track,latest,current,"current",entry,ob,sample,key)
                        stamp("current_verification_end")
                        guard(_sender_fresh(current, clock()), "final selection verification too slow")
                        # Also reject a newly disconnected/generation-changed stream.
                        entry["verification_stage"] = "final"
                        stamp("final_poll_start")
                        final = pre_send_poll(current)
                        stamp("final_poll_end")
                        guard(_sender_fresh(final, clock()) and final.generation == current.generation
                              and final.sequence >= current.sequence
                              and final.image.size == current.image.size,
                              "sender frame unconfirmed/changed during final verification")
                        last_ob = latest
                        if final.sequence != current.sequence:
                            last_ob, reused = pre_send_observe(final, latest, current)
                            if timestamps is not None:
                                entry["final_recognition_reused"] = reused
                                entry["final_panel_ocr_reused"] = not reused and bool(getattr(last_ob,"_panel_ocr_reused",False))
                            stamp("final_recognition_end")
                            verify_selection(active_track,last_ob,final,"final",entry,latest,current,key)
                        stamp("final_verification_end")
                        # Preserve old stationary/approved paths for an
                        # equal-time distinct probe, but a sender timestamp
                        # regression or a changed cached-token time is invalid.
                        # Equal time cannot justify a positive R46 bridge.
                        guard((current.at == sample.at if current.sequence==sample.sequence
                               else current.at >= sample.at),
                              "latest sender acquisition identity/time changed before arrow")
                        guard((final.at == current.at if final.sequence==current.sequence
                               else final.at >= current.at),
                              "sender acquisition identity/time changed during final verification")
                        temporal = ((current.sequence==sample.sequence or current.at>sample.at)
                                    and (final.sequence==current.sequence or final.at>current.at))
                        guard(_sender_fresh(final, clock()), "final capture no longer fresh")
                        walk.check(clock())
                        if active_track is not None:
                            active_track.check_deadline(clock())
                        walk.route.before_arrow(key,last_ob,generation=final.generation,
                                                sequence=final.sequence,at=final.at,temporal=temporal)
                        if walk.last_confirmed is not None:
                            walk.route._arrow_witness.confirmed_time = (
                                walk.last_confirmed.sequence,walk.last_confirmed.at)
                        if active_track is not None:
                            snapshot = active_track.pane_snapshot
                            if (snapshot is not None and snapshot.sequence == final.sequence
                                    and snapshot.at == final.at and snapshot.generation == final.generation):
                                walk.route._arrow_witness.source_panes = snapshot
                        entry["pre_send_frame"] = operations.frame(final)
                        if key == "DOWN":
                            entry["witness"] = walk.route._arrow_witness
                            if temporal and not observe_down:
                                source_echo = _SourceEcho.from_observation(
                                    entry["witness"], final, apply_region(final.image, region),
                                    last_ob, classified=False)
                        trace = MovementTrace(log, timing.trial, entry.get("id"),
                                              walk.route._arrow_witness, walk.route.up,
                                              archive=field_archive)
                        stamp("witness_ready")
                        if timestamps is not None:
                            entry["pre_send_timing_ms"] = {
                                name: round(1000*(at-final.at), 3)
                                for name, at in timestamps.items()}
                        if observe_down:
                            guard(key == "DOWN", "passive mode requires Down")
                            if comparison is not None:
                                comparison_safe(comparison, "start_passive", trace.w, walk.route.up, last_ob)
                                try:
                                    comparison.set_source_pixels(final.image)
                                except Exception:
                                    comparison.e_source_gap = True
                                comparison.actual["saved_before"] = recorder.saved
                                comparison.actual["duplicates_before"] = recorder.duplicates
                            return _passive_down(source, detector, region, win, walk.route,
                                                 trace, clock, sleep, log, comparison,
                                                 archive=passive_record, source_sample=final)
                        operations.movement = trace
                        entry["adapter_called"] = True
                        if hasattr(win, "last_tap_receipt"):
                            win.last_tap_receipt = None
                        try:
                            win.tap(key)
                        finally:
                            # Only retain the pre-send crops AFTER the input
                            # adapter has attempted release. No extra work
                            # or disk I/O in the requested key hold.
                            if field_archive is not None:
                                field_archive.note("source", final, last_ob)
                            if comparison is not None:
                                entry["_comparison_source"] = last_ob
                                try:
                                    comparison.set_source_pixels(final.image, last_ob.geometry)
                                except Exception:
                                    comparison.e_source_gap = True

                    def tap(key):
                        # Walk consumed pending before invoking this callback.
                        # No key retries, including when pre-send checks fail.
                        timing.mark("post_save_check")
                        timing.closed = True
                        if diagnostic_archive is not None:
                            raise _DiagnosticComplete("diagnostic_before_input")
                        if observe_down:
                            send(key, {})
                            raise _DiagnosticComplete("passive_observation_complete")
                        guard(not diagnose_one or operations.number == 0, "single operation limit")
                        entry = operations.begin(key, sample)
                        failure = None
                        try:
                            send(key, entry)
                        except BaseException as exc:
                            failure = "Ctrl+C" if isinstance(exc, KeyboardInterrupt) else str(exc)
                            raise
                        finally:
                            # Only after the adapter has attempted release.
                            operations.receipt(entry, win, failure)
                            if operations.movement:
                                operations.movement.start()

                    evidence = active_track.tracking if active_track is not None else None
                    if active_track is not None and active_track.restored_static:
                        walk.restart_stationary_window(active_track.identity)
                    guard(original_position or walk.pending is None or intermediate,
                          "initial reference moved after save; no arrow")
                    # Unverified moving frames do not accumulate stability.
                    # Positively continuous frames can accumulate a fresh
                    # selection window; only ready per-pane proof permits saving.
                    suppress_echo = (down_status in ("source_echo", "unverified", "mixed_titles",
                                                       "candidate", "arrival_expired")
                                     and selection_track is None and ob.kind == "song")
                    quality_wait = bool(walk.route._arrow_witness is not None
                                        and walk.route._arrow_witness.quality_state == "pending")
                    initial_frame = (ob if not quality_wait and not suppress_echo and (original_position or (evidence and evidence.continuous))
                                     else replace(ob, kind="unknown",
                                                  reason="unconfirmed destination image quality" if quality_wait else
                                                  "waiting for verified destination" if suppress_echo else
                                                  "initial title motion; waiting for verified position"))
                    op_before = operations.number
                    timing.mark("walk_start")
                    if comparison is not None and comparison.active:
                        comparison_safe(comparison, "ready", sample, clock())
                    try:
                        walk.frame(initial_frame, generation=sample.generation, sequence=sample.sequence,
                                   timestamp=sample.at, save=save, tap=tap, now=now,
                                   tracking=evidence, checkpoint=intermediate,
                                   candidate_identity=selection_track.identity if selection_track is not None else None)
                    except Halt:
                        # The route/settling gate can reject after an ordinary
                        # observation looked valid. Keep that decision token,
                        # but never attribute a newly started arrow's failure
                        # to this completed observation.
                        if (operations.number == op_before and operations.movement
                                and operations.movement.w.settled_at == sample.at):
                            operations.movement.reject_decision(sample)
                        raise
                    if comparison is not None and comparison.active:
                        comparison_safe(comparison, "ready", sample, clock())
                    if (comparison is not None and not comparison.active and operations.active is not None
                            and operations.number != op_before):
                        comparison_safe(comparison, "start", walk, operations.active, recorder,
                                        operations.active.get("_comparison_source"))
                    if (operations.number == op_before and not walk.done and active_track is not None
                            and walk.route.last is not None
                            and active_track.identity == walk.route.last.static_arrival_identity):
                        retain_static_arrival()
                    timing.mark("walk_end")
                    if in_flight is not None:
                        in_flight.confirm(timing, active_track, walk, log)
                        last_observed_sample = in_flight.frame
                        last_token = (in_flight.frame.generation, in_flight.frame.sequence)
                        in_flight = None
                    if operations.active is not None and (walk.pending is not None or walk.done):
                        if comparison is not None and operations.movement:
                            comparison_safe(comparison, "trace_result", operations.movement)
                        operations.end(walk, walk.reason if walk.done else None, sample)
                        if diagnose_one and not walk.done:
                            raise _DiagnosticComplete("single_operation_complete")
                    if walk.last_confirmed is not None:
                        # Keep the pinned F8 evidence through the first key,
                        # including both fresh pre-send checks. A movement
                        # after a valid durable save stops without an input.
                        arm_point = None
                    if operations.number != op_before or walk.done:
                        caught_up = False
                        initial = None
                        selection_track = None
                        if (walk.done or source_echo is None
                                or source_echo.witness is not walk.route._arrow_witness):
                            source_echo = None
                    if walk.done:
                        reason = walk.reason
                        return 0 if walk.completed else 1
            active = win.pressed(win.F8)
            if not started and arm_point is None and active and not latch:
                if ready is None or not _sender_fresh(ready[1], clock()):
                    if ready is None:
                        timing.reject(rejection_code, rejected_digits)
                    else:
                        timing.reject("stale_frame")
                    log("[REJECT] F8不受理（予約なし）: " + rejection)
                else:
                    ob, s = ready
                    try:
                        win.arm()
                    except Halt as exc:
                        # A foreground rejection is not deferred to a later
                        # selection or focus gain. Require another fresh press.
                        win.disarm()
                        timing.reject("focus_rejected")
                        log("[REJECT] F8不受理（予約なし）: " + str(exc))
                    else:
                        timing.arm(ob)
                        initial = InitialSelection(ob, s)
                        arm_point = initial.point
                        arm_generation = s.generation
                        ready = None
                        log("[ARMED] F8受付済み。離してください。フォーカス喪失・F9で停止")
            if not started and arm_point is not None and not active:
                win.check()
                # Do not use a frame from before F8 release.
                started = True
                walk = Walk(Route(mode, count, reverse, variant_policy=variant_policy),
                            clock(), clock=clock, log=log)
                ready = None
                log("[WAIT] F8解放済み。固定位置と新規フレームの安定を確認中")
            latch = active
            if checkpoints or intermediate:
                if poll_pending:
                    field_polls.note(operation=poll_op, sample=sample,
                                     pre_send_at=poll_origin, status=status,
                                     poll_start=poll_start, poll_end=poll_end,
                                     processing_end=clock(), wait_start=None,
                                     requested=None, wait_end=None, switching=switching,
                                     recognition_ms=recognition_ms, arrival_ms=arrival_ms,
                                     recognition_reused=exact_echo, panel_ocr_reused=panel_ocr_reused)
                    poll_pending = False
                continue
            timing.mark("wait_start")
            # Count recognition of transition frames towards the polling
            # period. Down can still be awaiting a destination while a
            # readable source echo is shown. Do not add a full extra wait
            # after costly recognition, or shift the acquisition deadline.
            before_wait = clock() if measure_poll else None
            delay = .05 - ((before_wait if measure_poll else clock())-poll_end) if switching else .05
            if source_echo is not None and _SourceEcho.pending(source_echo.witness, clock()):
                if exact_echo:
                    # We already checked a genuine new publication, so
                    # retry acquisition without another recognition wait.
                    # If the next poll is cached, use a bounded backoff
                    # rather than busy-waiting for the producer.
                    # A zero-cost comparison must not immediately repoll
                    # at the same acquisition clock tick; yield minimally
                    # when processing has not consumed a millisecond.
                    delay = max(0., .001-(clock()-poll_end))
                elif sample.sequence == source_echo.sequence and not switching:
                    delay = min(delay, .016, .4-(clock()-source_echo.witness.at))
            if delay > 0:
                sleep(delay)
            if measure_poll:
                field_polls.note(operation=poll_op, sample=sample,
                                 pre_send_at=poll_origin, status=status,
                                 poll_start=poll_start, poll_end=poll_end,
                                 wait_start=before_wait, requested=delay,
                                 wait_end=clock(), switching=switching,
                                 recognition_ms=recognition_ms, arrival_ms=arrival_ms,
                                 recognition_reused=exact_echo, panel_ocr_reused=panel_ocr_reused)
                poll_pending = False
            timing.mark("wait_end")
    except _DiagnosticComplete as exc:
        reason = str(exc)
        return 0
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
        # Capture processing end before shutdown/disarm bookkeeping. A stop
        # or completion inside processing can bypass the wait sites entirely.
        terminal_end = clock() if poll_pending else None
        if worker is not None:
            worker.shutdown(wait=True)
        win.disarm()
        if capture_passive_jackets:
            # Pin only the requested crops before comparison.finish releases its buffer.
            try:
                passive_record.select_jackets(comparison)
            except Exception:
                log("[WARN] Passive jacket diagnostics incomplete")
        if comparison is not None:
            # No comparison analysis or I/O until real input is disarmed.
            # Also report invalid/failed taps even when no replay began.
            try:
                if not comparison.active and operations.active is not None and walk is not None:
                    comparison_safe(comparison, "start", walk, operations.active, recorder,
                                    operations.active.get("_comparison_source"))
                if comparison.active and walk is not None:
                    if operations.movement:
                        comparison_safe(comparison, "trace_result", operations.movement)
                    comparison_safe(comparison, "end_actual", walk, recorder, reason)
                    old_end = (comparison.actual.get("passive_observed_until")
                               if passive_record is not None else None)
                    comparison_safe(comparison, "finish", log, reason,
                                    old_end if old_end is not None else terminal_end or clock())
                    if comparison.archive_reason == "comparison_instrumentation_failed":
                        log("[WARN] Movement comparison incomplete")
                elif compare_movement:
                    log("[MOVE_COMPARE] " + json.dumps(dict(comparison_only=True,
                        actual_policy="unchanged",status="operation_not_observed",stop_reason=reason)))
            except Exception:
                log("[WARN] Movement comparison incomplete")
        if poll_pending:
            try:
                field_polls.note(operation=poll_op, sample=sample,
                                 pre_send_at=poll_origin, status=status,
                                 poll_start=poll_start, poll_end=poll_end,
                                 processing_end=terminal_end, wait_start=None,
                                 requested=None, wait_end=None, switching=switching,
                                 terminal=True, recognition_ms=recognition_ms,
                                 arrival_ms=arrival_ms, recognition_reused=exact_echo, panel_ocr_reused=panel_ocr_reused)
            except Exception:
                log("[WARN] Terminal movement polling diagnostics incomplete")
        try:
            if walk:
                operations.end(walk, reason, last_observed_sample)
        finally:
            try:
                recorder.finish(reason, songs=walk.songs if walk else 0,
                                adjacency=walk.adjacency_warnings if walk else 0)
            finally:
                try:
                    timing.finish(log, reason, diagnostic_archive)
                except Exception:
                    # Do not replace an existing stop or prevent disarm/finish.
                    log("[WARN] Start diagnostics incomplete")
                    if diagnostic_archive is not None and reason == "diagnostic_before_input":
                        raise
                finally:
                    # Diagnostic output is emitted only after disarm.
                    if field_polls is not None:
                        try:
                            field_polls.finish(log)
                        except Exception:
                            log("[WARN] Movement polling diagnostics incomplete")
                    # No archive I/O on the live acquisition path.
                    if field_archive is not None:
                        try:
                            recorder.catalog._check()
                            if field_archive.finish():
                                log("[MOVE_ARCHIVE] local diagnostic crops saved")
                        except Exception:
                            log("[WARN] Movement diagnostic archive incomplete")
                    if passive_record is not None:
                        try:
                            recorder.catalog._check()
                            if passive_record.finish():
                                log("[PASSIVE_ARCHIVE] local right-list diagnostic saved")
                        except Exception:
                            log("[WARN] Passive diagnostic archive incomplete")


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
    diagnostics = parser.add_mutually_exclusive_group()
    diagnostics.add_argument("--observe-down", action="store_true", help="manual Down observation, zero taps")
    diagnostics.add_argument("--diagnose-one", action="store_true", help="at most one automatic arrow")
    diagnostics.add_argument("--diagnose-start", action="store_true",
                        help="Spout: first save and post-save checks only, no arrow; write timing ZIP")
    parser.add_argument("--compare-movement", action="store_true",
                        help="diagnostic-only A/B/C/D replay; actual policy unchanged")
    parser.add_argument("--capture-movement-frames", action="store_true",
                        help="--diagnose-one only: local bounded raw crop archive")
    parser.add_argument("--capture-passive-frames", action="store_true",
                        help="--observe-down only: bounded right-list recording, including post-A-stop evidence")
    parser.add_argument("--capture-passive-jackets", action="store_true",
                        help="opt-in private source/stable/last jacket crops from passive comparison")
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
    if not (1 <= args.count <= 1000 and 1 <= args.session <= 999):
        parser.error("count 1..1000, session 1..999")
    if args.mode != "manual" and (args.input or args.screen or args.once or args.force_once):
        parser.error("画像・画面・単発撮影はmanualのみ")
    if args.capture_only and (args.mode != "manual" or not args.once or args.force_once
                              or args.input or args.screen or args.simulate or args.reverse
                              or args.variants or args.observe_down or args.diagnose_one
                              or args.diagnose_start or args.compare_movement or args.capture_movement_frames):
        parser.error("--capture-only requires live Spout Manual --once; no other capture modes")
    if args.variants and (args.mode != "all" or args.simulate):
        parser.error("--variants requires live All mode")
    if args.observe_down and args.mode != "down":
        parser.error("--observe-down requires Down")
    if (args.diagnose_start or args.observe_down or args.diagnose_one) and (args.mode not in ("down", "all") or args.simulate
                                or args.count != 2 or not args.out or args.out.exists()):
        parser.error("diagnostics require live Down/All, count 2 and a new --out")
    if args.compare_movement and not (args.observe_down or args.diagnose_one):
        parser.error("--compare-movement requires --observe-down or --diagnose-one")
    if args.capture_movement_frames and not args.diagnose_one:
        parser.error("--capture-movement-frames requires --diagnose-one")
    if args.capture_passive_frames and not args.observe_down:
        parser.error("--capture-passive-frames requires --observe-down")
    if args.capture_passive_jackets and not (args.capture_passive_frames and args.compare_movement):
        parser.error("--capture-passive-jackets requires --capture-passive-frames and --compare-movement")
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
                                    count=args.count, reverse=args.reverse, region=args.region,
                                    variant_policy=variant_policy, observe_down=args.observe_down,
                                    diagnose_one=args.diagnose_one, compare_movement=args.compare_movement,
                                    movement_archive=catalog.root/"movement-frames.zip"
                                    if args.capture_movement_frames else None,
                                    capture_passive_jackets=args.capture_passive_jackets,
                                    passive_archive=catalog.root/"passive-frames.zip"
                                    if args.capture_passive_frames else None,
                                    diagnostic_archive=root/"start-trace.zip" if args.diagnose_start else None)
            finally:
                source.close()
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError, KeyboardInterrupt) as exc:
        log(f"[STOP] {exc}; 原本と確定撮影は保持。手動で位置を確認してください")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
