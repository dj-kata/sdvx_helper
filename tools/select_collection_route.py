"""Explicit one-arrow collection routes; no game/network imports in the controller.

The caller supplies observations from distinct monotonic acquisitions, a
durable-save callback, and a key sink.  Only an explicitly armed Windows
adapter can inject real arrows.  Unknown or stale observations never authorize
another key.  No operation retries or automatic restart are performed.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import os
from pathlib import Path
import time

SLOTS = ("nov", "adv", "exh", "APPEND")
ARROWS = {"DOWN": 0x50, "LEFT": 0x4B, "RIGHT": 0x4D}


class Halt(RuntimeError):
    """A stopped traversal; manual inspection/repositioning is required."""


def guard(condition, reason):
    if not condition:
        raise Halt(reason)


@dataclass(frozen=True)
class Point:
    """Lightweight retained selection; no full-resolution PNGs in route history."""

    geometry: tuple
    sig: object
    slot: int
    levels: tuple
    adjacent_below: object | None = None
    variant_anchor: bool = False

    @classmethod
    def from_observation(cls, ob, variant_anchor=False):
        return cls(ob.geometry, ob.sig, ob.slot, tuple(ob.levels),
                   getattr(ob, "adjacent_below", None), variant_anchor)

    @property
    def name(self):
        return SLOTS[self.slot]

    def unchanged(self, ob, variant_policy=None):
        same = (ob.kind == "song" and self.geometry == ob.geometry
                and self.slot == ob.slot and self.levels == tuple(ob.levels)
                and self.sig.same(ob.sig, settling=True))
        if not same or not self.variant_anchor:
            return same
        # Settling similarity alone allows marquee motion and small changes
        # of the artwork. An approved anchor must remain independently
        # recognizable at every gate where it is used to permit input.
        return (bool(variant_policy and variant_policy.establishes(ob))
                and not _text_motion(self.sig, ob.sig))


def _text_motion(a, b):
    motion = getattr(a, "text_motion", None)
    return set(motion(b)) if motion is not None else set()


@dataclass(frozen=True)
class Confirmed:
    """Last *durably* saved or confirmed duplicate chart (never a folder)."""

    song_number: int
    slot: int
    levels: tuple
    status: str
    path: Path | None = None

    @property
    def name(self):
        return SLOTS[self.slot]


class Route:
    """Pure route decisions from already-stabilized observations.

    A caller must save each indicated chart before actuating the returned key.
    Backtracking visits are checked against the earlier observations but are
    never saved. The next selection cannot authorize a second key until its
    expected transition has been observed. Count includes the starting song.
    """

    def __init__(self, mode, count=2, reverse=False, *, variant_policy=None):
        guard(mode in ("down", "all") and type(count) is int and 1 <= count <= 1000,
              "unsupported mode/count (1–1000)")
        self.mode, self.limit = mode, count
        self.variant_policy = variant_policy if mode == "all" else None
        if mode == "all" and self.variant_policy is None:
            # Opt-in path for offline callers/untouched private fixture tests.
            # UI passes its once-loaded, protected policy explicitly.
            private_config = os.environ.get("SDVX_COLLECTION_VARIANTS")
            if private_config:
                from tools.select_collection_variants import load_policy
                self.variant_policy = load_policy(private_config)
        self.variant_authorized = False
        self.up, self.back = ("LEFT", "RIGHT") if reverse else ("RIGHT", "LEFT")
        self.starts = []
        self.visited = {}
        self.waiting = None
        self.last = None
        self.finished_reason = None
        self.adjacency_unverified = False

    def _point(self, ob):
        guard(ob.kind == "song" and ob.geometry is not None and ob.sig is not None
              and type(ob.slot) is int and 0 <= ob.slot < 4
              and ob.levels is not None and len(ob.levels) == 4,
              "selection not established")
        levels = tuple(ob.levels)
        guard(all(type(v) is int and 1 <= v <= 20 for v in levels[:3])
              and (levels[3] is None or type(levels[3]) is int and 1 <= levels[3] <= 20)
              and levels[ob.slot] is not None,
              "available charts/selected difficulty not established")
        return Point.from_observation(
            ob, bool(self.variant_policy and self.variant_policy.establishes(ob)))

    def _authorize_crossing(self, point, action):
        if self.variant_policy is None or not self.last.variant_anchor or not point.variant_anchor:
            return False
        if (self.last.slot, point.slot, action) not in (
            (2, 3, self.up), (3, 2, self.back),
        ):
            return False
        nov, exh = self.visited.get(0), self.visited.get(2)
        return (nov is not None and exh is not None and nov.variant_anchor and exh.variant_anchor
                and nov.geometry == exh.geometry == point.geometry
                and nov.levels == exh.levels == point.levels)

    def step(self, ob):
        guard(self.finished_reason is None, "route already finished")
        self.variant_authorized = False
        self.adjacency_unverified = False
        action = self.waiting
        title_motion = getattr(self, "_next_title_motion", set())
        self._next_title_motion = set()
        earlier_motion = getattr(self, "_last_title_motion", set())
        if ob.kind == "folder":
            guard(self.last is not None and action == "DOWN",
                  "non-song selection before start or after horizontal move")
            guard(ob.geometry == self.last.geometry, "input geometry changed")
            self.waiting, self.finished_reason = None, "folder_boundary"
            return False, None
        point = self._point(ob)
        if self.last is not None:
            guard(point.geometry == self.last.geometry, "input geometry changed")
        if action is not None and self.last.unchanged(ob, self.variant_policy):
            self._last_title_motion = earlier_motion | title_motion
            return None  # Wait for change; do not repeat the previous arrow.
        if action in (None, "DOWN"):
            if self.mode == "all":
                guard(point.slot == 0, "All mode requires NOV at every song start")
            if action == "DOWN":
                # A different jacket is never sufficient evidence. Both title
                # panes must clearly change; a scroll or ambiguous title halts.
                detail = []
                for when, moving in (("before", earlier_motion), ("after", title_motion)):
                    if moving:
                        detail.append(when + ": matching horizontal shift in " + ", ".join(sorted(moving)))
                different = self.last.sig.different_song(point.sig)
                diagnostic = getattr(self.last.sig, "different_song_reason", None)
                if not different and diagnostic is not None:
                    detail.append(diagnostic(point.sig))
                guard(different and not detail,
                      "song change uncertain (both titles not independently different)"
                      + ("; " + "; ".join(detail) if detail else ""))
                guard(not any(p.sig.same_song(point.sig) for p in self.starts),
                      "returned to an earlier song")
                adjacent = self.last.adjacent_below
                if adjacent is not None:
                    # Only a reliable signature provided by the detector can
                    # make this check. Missing evidence is explicitly reported.
                    guard(adjacent.same_song(point.sig),
                          "next song does not match the previous adjacent row")
                else:
                    self.adjacency_unverified = True
            self.starts.append(point)
            self.visited = {}
            self._last_title_motion = title_motion
        else:
            expected = self.last.slot + (1 if action == self.up else -1)
            guard(point.slot == expected,
                  f"unexpected difficulty after {action}: expected {expected}, got {point.slot}")
            guard(self.last.levels == point.levels,
                  "song or level list changed during difficulty movement")
            if not self.last.sig.same_song(point.sig):
                self.variant_authorized = (not title_motion and
                                           self._authorize_crossing(point, action))
                guard(self.variant_authorized,
                      "song or level list changed during difficulty movement")
            if action == self.back:
                previous = self.visited.get(point.slot)
                guard(previous is not None and previous.unchanged(ob, self.variant_policy),
                      "return did not match an earlier checked chart")
            self._last_title_motion = earlier_motion | title_motion
        saving = action != self.back
        if saving:
            self.visited[point.slot] = point
        top = 2 if point.levels[3] is None else 3
        if self.mode == "all" and saving and point.slot < top:
            key = self.up
        elif len(self.starts) >= self.limit:
            key = None
        elif self.mode == "all" and point.slot > 0:
            key = self.back
        else:
            key = "DOWN"
        self.waiting, self.last = key, point
        if key is None:
            self.finished_reason = "count_limit"
        return saving, key


class _Stability:
    """Consecutive observations; compare against both first and previous."""

    def __init__(self, settle, variant_policy=None):
        self.seconds = settle
        self.variant_policy = variant_policy
        self.reset()

    def reset(self):
        self.first = self.previous = None
        self.start = self.last = None
        self.count = 0
        self.title_motion = set()
        self.anchor = False

    def push(self, ob, at):
        anchor = bool(self.variant_policy and self.variant_policy.establishes(ob))
        # Every fresh frame in an approved window must independently match.
        # A similar but unapproved sample cannot contribute to an approved
        # window; nor can two approved samples at different text positions.
        compatible = (self.first is not None and 0 < at - self.last <= .40
                      and self.previous.stable_with(ob) and self.first.stable_with(ob))
        moving = set()
        if compatible and ob.kind == "song":
            for earlier in (self.first, self.previous):
                moving.update(_text_motion(earlier.sig, ob.sig))
        if not compatible or anchor != self.anchor or (anchor and moving):
            self.reset()
            self.first, self.start, self.anchor = ob, at, anchor
        elif ob.kind == "song":
            # Only matching shifts across distinct fresh acquisitions in the
            # same stability window are observed motion. A static edge-heavy
            # title remains mere clipping risk, never proof of movement.
            self.title_motion.update(moving)
        self.previous, self.last = ob, at
        self.count += 1
        return self.count >= 3 and at - self.start >= self.seconds


class Walk:
    """Drive a Route from fresh samples using injected callbacks.

    save(ob) -> 'saved' or 'duplicate' (or (status, path)); no callback
    return other than an explicit durable outcome permits a key.  After
    save/return, a later acquisition strictly newer than operation completion
    must corroborate the last selection before tap(key) is invoked once.
    """

    def __init__(self, route, now, *, log=lambda msg: None,
                 clock=time.monotonic, settle=.60):
        guard(isfinite(now) and settle >= .60, "invalid start time/stability window")
        self.route, self.clock, self.log = route, clock, log
        self.started_at = now
        self.last_frame = now
        self.deadline = now + 8.0
        self.pending = None
        self._after = now
        self._identity = None
        self._geometry = None
        self._stable = _Stability(settle, route.variant_policy)
        self._last_unknown = ""
        self.done = False
        self.reason = None
        self.completed = False
        self.saved = self.duplicates = 0
        self.last_confirmed = None
        self.adjacency_warnings = 0
        self.last_key = None

    @property
    def songs(self):
        # A route's starts can temporarily include a failed save; only count
        # songs that have a durable result, never a folder/failed first save.
        return self.last_confirmed.song_number if self.last_confirmed else 0

    @property
    def stable_frames(self):
        return self._stable.count

    @property
    def stable_since(self):
        return self._stable.start

    def stop(self, reason):
        if not self.done:
            self.pending = None
            self.route.waiting = None
            self.route.finished_reason = "stopped"
            self._stable.reset()
            self.reason, self.done = str(reason), True
            self.log(f"[STOP] {self.reason}; songs={self.songs}, saved={self.saved}, "
                     f"duplicates={self.duplicates}; 手動で位置を確認して再開してください")
        return self.reason

    def _halt(self, reason):
        self.stop(reason)
        raise Halt(reason)

    def _finish(self, reason):
        self.pending = None
        self._stable.reset()
        self.reason, self.done, self.completed = reason, True, True
        message = "フォルダ境界を検出" if reason == "folder_boundary" else "指定曲数に到達"
        self.log(f"[DONE] {message}; songs={self.songs}, saved={self.saved}, "
                 f"duplicates={self.duplicates}")

    def check(self, now=None):
        if self.done:
            return False
        now = self.clock() if now is None else now
        if now - self.last_frame > 1.2:
            self._halt("video stalled; no retry")
        if now > self.deadline:
            if self._last_unknown:
                self._halt("selection indeterminate; " + self._last_unknown)
            self._halt("timeout waiting for verified selection/change; no retry")
        return True

    def disconnect(self, now=None):
        if not self.done:
            self._halt("capture disconnected; explicit restart required")

    def _fresh(self, generation, sequence, timestamp, now):
        guard(generation is not None and type(sequence) is int and sequence >= 0
              and type(timestamp) in (int, float) and isfinite(timestamp)
              and timestamp <= now + .000001,
              "invalid acquisition identity/time")
        previous = self._identity
        if previous is not None:
            old_gen, old_seq, old_at = previous
            guard(generation == old_gen, "capture generation changed")
            if sequence == old_seq:
                guard(timestamp == old_at, "cached acquisition identity changed")
                return False
            guard(sequence > old_seq and timestamp > old_at,
                  "capture sequence/time regressed")
        # Never count a frame cached before the explicit start gesture.
        if timestamp <= self.started_at:
            return False
        self._identity = generation, sequence, timestamp
        if now - timestamp > .35:
            self._stable.reset()
            return False
        self.last_frame = timestamp
        return True

    def frame(self, ob, *, generation, sequence, timestamp, save, tap, now=None):
        now = self.clock() if now is None else now
        if not self.check(now):
            return
        try:
            # Source/geometry change must halt even when classification fails.
            # Acquisition-token duplicates are ignored, not stability samples.
            if not self._fresh(generation, sequence, timestamp, now):
                return
            if ob.geometry is not None:
                guard(self._geometry is None or self._geometry == ob.geometry,
                      "input geometry changed")
                self._geometry = ob.geometry
            if ob.kind not in ("song", "folder"):
                self._stable.reset()
                self._last_unknown = ob.reason or "unknown screen"
                guard(self.pending is None, "selection lost before arrow")
                return
            self._last_unknown = ""
            if self.pending is not None:
                guard(self.route.last.unchanged(ob, self.route.variant_policy),
                      "selection or approved variant evidence changed after save/before arrow")
                # Timestamp, not merely a distinct token, must be later than
                # the completion of the save/check that caused this key.
                if timestamp <= self._after:
                    return
                current = self.clock()
                if current - timestamp > .35:
                    return
                self.check(current)
                key = self.pending
                self.pending = None
                tap(key)  # one attempt; exceptions never schedule a retry
                self.last_key = key
                self.log(f"[KEY] {key}")
                self._stable.reset()
                self._after = self.clock()
                self.deadline = self._after + 5.0
                return
            # After a horizontal key, do not retain an anchor that is still
            # visible but has lost its evidence while awaiting the next slot.
            last = self.route.last
            if (last is not None and last.variant_anchor and ob.kind == "song"
                    and ob.slot == last.slot
                    and self.route.waiting in (self.route.up, self.route.back)):
                guard(last.unchanged(ob, self.route.variant_policy),
                      "approved variant evidence lost while awaiting movement")
            if timestamp <= self._after or not self._stable.push(ob, timestamp):
                return
            current = self.clock()
            if current - timestamp > .35:
                self._stable.reset()
                return
            self.route._next_title_motion = self._stable.title_motion.copy()
            result = self.route.step(ob)
            if result is None:
                return
            saving, key = result
            if self.route.adjacency_unverified:
                self.adjacency_warnings += 1
                self.log("[REVIEW] 隣接行の同一性は未照合。飛ばし/網羅の有無は要確認")
            if saving:
                outcome = save(ob)
                if isinstance(outcome, tuple) and len(outcome) == 2:
                    status, path = outcome
                else:
                    status, path = outcome, None
                guard(status in ("saved", "duplicate"),
                      "save did not confirm a durable capture/duplicate")
                self.saved += int(status == "saved")
                self.duplicates += int(status == "duplicate")
                self.last_confirmed = Confirmed(len(self.route.starts), ob.slot,
                                                tuple(ob.levels), status, path)
                self.log(f"[{status.upper()}] song={self.songs}, slot={SLOTS[ob.slot]}")
            if self.done:  # Callback may explicitly request a stop.
                return
            self._stable.reset()
            self._after = self.clock()
            if key is None:
                self._finish(self.route.finished_reason)
                return
            self.pending = key
            self.deadline = self._after + 2.0
            self.log(f"[WAIT] 次の新しい選曲フレームで {key} の前提を再確認")
        except (Exception, KeyboardInterrupt) as exc:
            self.stop("Ctrl+C" if isinstance(exc, KeyboardInterrupt) else str(exc))
            raise


class Win:
    """Opt-in x64 Windows foreground adapter, exclusively extended arrows.

    No focus manipulation, selection/decision/purchase keys, or retries of
    key-down. Always attempt key-up even if key-down/hold was interrupted.
    Windows SendInput is system-global; checking the foreground reduces but
    cannot atomically eliminate the race with a separate app stealing focus.
    """

    F8, F9 = 0x77, 0x78

    def __init__(self):
        guard(os.name == "nt", "Windows input adapter is Windows-only")
        import ctypes as c
        from ctypes import wintypes as w

        self.c = c
        self.dword = w.DWORD
        self.u = c.WinDLL("user32", use_last_error=True)
        self.k = c.WinDLL("kernel32", use_last_error=True)

        class Key(c.Structure):
            _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                        ("stamp", w.DWORD), ("extra", c.c_size_t)]

        class Mouse(c.Structure):
            _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD),
                        ("flags", w.DWORD), ("stamp", w.DWORD), ("extra", c.c_size_t)]

        class Payload(c.Union):
            _fields_ = [("ki", Key), ("mi", Mouse)]

        class Input(c.Structure):
            _fields_ = [("kind", w.DWORD), ("data", Payload)]

        self.Input = Input
        guard(c.sizeof(Input) == 40, "x64 Windows required")

        def api(f, result, *types):
            f.restype, f.argtypes = result, types

        api(self.u.GetForegroundWindow, w.HWND)
        api(self.u.GetWindowThreadProcessId, w.DWORD, w.HWND, c.POINTER(w.DWORD))
        api(self.u.GetAsyncKeyState, c.c_short, c.c_int)
        api(self.u.SendInput, w.UINT, w.UINT, c.POINTER(Input), c.c_int)
        api(self.k.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        api(self.k.QueryFullProcessImageNameW, w.BOOL, w.HANDLE, w.DWORD,
            w.LPWSTR, c.POINTER(w.DWORD))
        api(self.k.CloseHandle, w.BOOL, w.HANDLE)
        self.target = None
        self._image_path = None

    def pressed(self, vk):
        return bool(self.u.GetAsyncKeyState(vk) & 0x8000)

    def foreground(self):
        hwnd = self.u.GetForegroundWindow()
        pid = self.dword()
        if not hwnd or not self.u.GetWindowThreadProcessId(hwnd, self.c.byref(pid)):
            return None
        return hwnd, pid.value

    def process_path(self, pair):
        h = self.k.OpenProcess(0x1000, False, pair[1])
        guard(h, "cannot verify foreground process")
        try:
            buf = self.c.create_unicode_buffer(32768)
            n = self.dword(len(buf))
            guard(self.k.QueryFullProcessImageNameW(h, 0, buf, self.c.byref(n)),
                  "cannot verify foreground process executable")
            return buf.value
        finally:
            self.k.CloseHandle(h)

    def arm(self):
        guard(self.target is None, "already armed; restart explicitly")
        guard(self.pressed(self.F8), "explicit F8 press required")
        pair = self.foreground()
        guard(pair is not None, "no foreground game window")
        image_path = self.process_path(pair)
        guard(Path(image_path).name.casefold() == "sv6c.exe",
              "expected foreground sv6c.exe; no input sent")
        self.target = pair
        self._image_path = image_path
        try:
            self.check()
        except BaseException:
            self.disarm()
            raise

    def disarm(self):
        self.target = self._image_path = None

    def _check_target(self):
        guard(not self.pressed(self.F9), "F9 stop")
        guard(self.target is not None and self.foreground() == self.target,
              "game lost focus")

    def check(self):
        self._check_target()
        guard(not any(self.pressed(v) for v in (0x10, 0x11, 0x12, 0x5B, 0x5C,
                                                 0x25, 0x26, 0x27, 0x28)),
              "arrow or modifier held; stop and restart")

    def tap(self, key):
        guard(key in ARROWS, "only DOWN/LEFT/RIGHT are supported")
        self.check()
        guard(not self.pressed(self.F8), "release F8 before sending arrows")
        guard(self.process_path(self.target) == self._image_path,
              "foreground process identity changed")
        # Recheck the actual focus immediately before emitting a key-down.
        self.check()
        guard(not self.pressed(self.F8), "F8 held")
        scan = ARROWS[key]

        def emit(up):
            inp = self.Input()
            inp.kind = 1
            inp.data.ki.scan = scan
            inp.data.ki.flags = 0x0008 | 0x0001 | (0x0002 if up else 0)
            return self.u.SendInput(1, self.c.byref(inp), self.c.sizeof(inp)) == 1

        try:
            guard(emit(False), "arrow press rejected")
            time.sleep(.048)
        finally:
            try:
                released = emit(True)
            except BaseException:
                # Even an interrupted release gets one more release attempt.
                emit(True)
                raise
            if not released:
                guard(emit(True), "key release failed; release manually and stop")
        self._check_target()
