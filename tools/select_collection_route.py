"""Explicit one-arrow collection routes; no game/network imports in the controller.

The caller supplies observations from distinct monotonic acquisitions, a
durable-save callback, and a key sink.  Only an explicitly armed Windows
adapter can inject real arrows.  Unknown or stale observations never authorize
another key.  No operation retries or automatic restart are performed.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import time

SLOTS = ("nov", "adv", "exh", "APPEND")
ARROWS = {"DOWN": 0x50, "LEFT": 0x4B, "RIGHT": 0x4D}
HOLD_MS = {key: 12 for key in ARROWS}


class Halt(RuntimeError):
    """A stopped traversal; manual inspection/repositioning is required."""


class StartReleased(Halt):
    """F8 was released before arming could begin."""


def guard(condition, reason):
    if not condition:
        raise Halt(reason)



def scan(slot, count):
    """Visit the nearer endpoint first. Yield destinations, including crossings."""
    step = -1 if slot <= count - 1 - slot else 1
    end = 0 if step == -1 else count - 1
    yield from range(slot + step, end + step, step)
    yield from range(end - step, count if step == -1 else -1, -step)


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
        api(self.k.CreateMutexW, w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
        self.target = None
        self._image_path = None
        self.last_tap_receipt = None

    @contextmanager
    def exclusive(self):
        """Reserve the live controller across output directories in this Windows session."""
        self.c.set_last_error(0)
        handle = self.k.CreateMutexW(None, False, r"Local\sdvx_helper.select_collection")
        error = self.c.get_last_error()
        guard(handle, "cannot reserve live controller")
        try:
            guard(error != 183, "another live controller is already running")
            yield
        finally:
            self.k.CloseHandle(handle)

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
        if not self.pressed(self.F8):
            raise StartReleased("explicit F8 press required")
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

    def tap(self, key, *, hold_ms=None):
        """Request one arrow, retaining a local API receipt even on failure.

        The receipt is memory-only. Callers may record it after tap returns
        or raises, never during the key-down interval. A successful API
        return is not proof that the game consumed the event.
        """
        begun = time.monotonic()
        receipt = {"key": key, "status": "stopped", "started_at": begun,
                   "press": {"attempted": False, "status": "not_attempted",
                             "at_ms": None, "completed_ms": None, "error": None},
                   "release_attempts": [], "requested_hold_ms": HOLD_MS.get(key) if hold_ms is None else hold_ms,
                   "hold_ns": None, "hold_ms": None,
                   "error": None, "reason": None}
        self.last_tap_receipt = receipt

        def elapsed_ms():
            return (time.monotonic() - begun) * 1000

        def emit(up):
            if up:
                event = {"attempted": False, "status": "not_attempted",
                         "at_ms": None, "completed_ms": None, "error": None}
                receipt["release_attempts"].append(event)
            else:
                event = receipt["press"]
            try:
                inp = self.Input()
                inp.kind = 1
                inp.data.ki.scan = scan
                inp.data.ki.flags = 0x0008 | 0x0001 | (0x0002 if up else 0)
                # Mark API invocation, rather than claiming an event merely
                # because the caller requested one.
                event["at_ms"] = elapsed_ms()
                event["at"] = begun + event["at_ms"]/1000
                event["attempted"] = True
                event["status"] = "unknown"
                accepted = self.u.SendInput(1, self.c.byref(inp), self.c.sizeof(inp)) == 1
                event["status"] = "accepted" if accepted else "rejected"
                return accepted
            except BaseException as exc:
                event["error"] = type(exc).__name__
                raise
            finally:
                event["completed_ns"] = time.perf_counter_ns()
                event["completed_ms"] = elapsed_ms()
                event["completed_at"] = begun + event["completed_ms"]/1000

        try:
            guard(hold_ms is None or type(hold_ms) is int and 10 <= hold_ms <= 80, "invalid hold")
            guard(key in ARROWS, "only DOWN/LEFT/RIGHT are supported")
            self.check()
            guard(not self.pressed(self.F8), "release F8 before sending arrows")
            guard(self.process_path(self.target) == self._image_path,
                  "foreground process identity changed")
            # Recheck actual focus immediately before emitting a key-down.
            self.check()
            guard(not self.pressed(self.F8), "F8 held")
            scan = ARROWS[key]

            try:
                guard(emit(False), "arrow press rejected")
                time.sleep(receipt["requested_hold_ms"] / 1000)
            finally:
                try:
                    released = emit(True)
                except BaseException:
                    # Even an interrupted release gets one more release
                    # attempt, never another press.
                    emit(True)
                    raise
                if not released:
                    guard(emit(True), "key release failed; release manually and stop")
            self._check_target()
            receipt["status"] = "completed"
        except BaseException as exc:
            receipt["error"] = type(exc).__name__
            if isinstance(exc, Halt):
                receipt["reason"] = str(exc)
            raise
        finally:
            # Elapsed adapter-side interval between acknowledged API
            # events; no claim about hardware/game consumption or motion.
            press = receipt["press"]
            if press["status"] == "accepted" and press.get("completed_ns") is not None:
                for release in receipt["release_attempts"]:
                    if release["status"] == "accepted" and release.get("completed_ns") is not None:
                        receipt["hold_ns"] = max(0, release["completed_ns"] - press["completed_ns"])
                        receipt["hold_ms"] = receipt["hold_ns"] / 1_000_000
                        break
