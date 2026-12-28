"""One-shot Windows account handoff. No UI, configuration or DB imports here.

Only the app entry point dispatches these internal modes. No pathname or
command is ever accepted from a request. Events live only as long as their
handles, and auto-reset on the first successful wait.
"""
from contextlib import ExitStack
import ctypes
from ctypes import wintypes as wt
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

WAIT = "--sdvx-account-wait"
RESUME = "--sdvx-account-resume"
LOCK = ".sdvx-account-session.lock"
START = time.monotonic()
PREPARE_SECONDS = 120
EXIT_SECONDS = 35


def trace(stage):
    """Fixed stage labels only. Never include argv, account data or exceptions."""
    try:
        path = Path("log/startup.log")
        path.parent.mkdir(exist_ok=True)
        if path.exists() and path.stat().st_size > 1024 * 1024:
            path.replace(path.with_suffix(".old"))
        with path.open("a", encoding="ascii") as log:
            now = time.monotonic()
            log.write(f"{now:.3f} {os.getpid()} {now - START:.3f} {stage}\n")
    except OSError:
        pass


def command():
    # Resolving a venv's interpreter symlink can escape that environment.
    exe = Path(sys.executable)
    paths = [exe]
    if not getattr(sys, "frozen", False):
        paths.append(Path(__file__).absolute().parents[1] / "sdvx_helper.pyw")
    if not all(p.is_absolute() and p.is_file() for p in paths):
        raise OSError("Restart entry point unavailable")
    return [str(p) for p in paths]


def spawn(*args):
    return subprocess.Popen(command() + list(args), cwd=Path.cwd(), shell=False,
                            close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)


def session_lock():
    from PySide6.QtCore import QLockFile
    lock = QLockFile(str(Path(LOCK).absolute()))
    lock.setStaleLockTime(0)
    return lock


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def _api():
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    H, D, B, S = wt.HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR
    for name, result, params in (
        ("CreateEventW", H, [H, B, B, S]), ("OpenEventW", H, [D, B, S]),
        ("SetEvent", B, [H]), ("CloseHandle", B, [H]),
        ("OpenProcess", H, [D, B, D]),
        ("GetProcessTimes", B, [H] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4),
        ("GetExitCodeProcess", B, [H, ctypes.POINTER(D)]),
        ("WaitForMultipleObjects", D, [D, ctypes.POINTER(H), B, D]),
    ):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, params
    return dll


class Handles(ExitStack):
    def __init__(self):
        super().__init__()
        self.api = _api()

    def own(self, handle):
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.callback(self.api.CloseHandle, handle)
        return handle

    def process(self, pid):
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION. Pin the process
        # object before READY, never look it up by PID again.
        proc = self.own(self.api.OpenProcess(0x101000, False, pid))
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not self.api.GetProcessTimes(proc, *(ctypes.byref(t) for t in times)):
            raise OSError("Process identity unavailable")
        return proc, times[0].value

    def event(self, key, label, create=False):
        name = "Local\\SDVX-" + key + "-" + label
        if not create:
            return self.own(self.api.OpenEventW(0x100002, False, name))
        ctypes.set_last_error(0)
        handle = self.own(self.api.CreateEventW(None, False, False, name))
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise OSError("Duplicate handoff")
        return handle

    def signal(self, event):
        if not self.api.SetEvent(event):
            raise OSError("Handoff signal failed")

    def wait(self, seconds, *handles):
        array = (wt.HANDLE * len(handles))(*handles)
        result = self.api.WaitForMultipleObjects(len(handles), array, False, max(0, int(seconds * 1000)))
        if result == 258:  # WAIT_TIMEOUT
            return None
        if result >= len(handles):
            raise OSError("Windows wait failed")
        return result

    def clean_exit(self, proc):
        code = wt.DWORD()
        return self.api.GetExitCodeProcess(proc, ctypes.byref(code)) and code.value == 0


class Restart:
    """Parent side. Only a committed registry and a clean Qt exit can arm it."""
    def __init__(self, candidate):
        self.digest = fingerprint(candidate.serialized())
        self.deadline = time.monotonic() + PREPARE_SECONDS
        self.saved = False
        self.handles = h = Handles()
        try:
            key = uuid4().hex
            _, created = h.process(os.getpid())
            ready, self.cancel, self.go = [h.event(key, name, True) for name in ("ready", "cancel", "go")]
            self.child = spawn(WAIT, key, self.digest, str(os.getpid()), str(created), str(self.deadline))
            if h.wait(12, ready) != 0 or self.child.poll() is not None:
                raise OSError("Waiter not ready")
            trace("prepared")
        except Exception:
            self.finish(False)
            raise

    def check(self, candidate):
        command()
        if (self.saved or self.child.poll() is not None or time.monotonic() >= self.deadline
                or fingerprint(candidate.serialized()) != self.digest):
            raise OSError("Handoff no longer valid")

    def finish(self, normal):
        h, self.handles = self.handles, None
        if h is None:
            return
        with h:
            if normal and self.saved:
                if time.monotonic() >= self.deadline or self.child.poll() is not None:
                    raise OSError("Waiter unavailable after commit")
                h.signal(self.go)
                trace("armed")
            elif hasattr(self, "cancel"):
                h.signal(self.cancel)


def notify_failure():
    trace("manual-recovery")
    # Bounded even on an unattended desktop. The committed choice stays put.
    ctypes.windll.user32.MessageBoxTimeoutW(
        None, "自動再起動を中止しました。起動中のアプリと保存済みの選択を確認し、必要なら手動起動してください。\n"
        "Automatic restart stopped. Check running instances and the saved selection. "
        "Start manually if needed.", "SDVX Helper", 0x30, 0, 15000)


def _wait(h, key, digest, pid, created, deadline):
    proc, actual = h.process(pid)
    if created != actual:
        return False
    ready, cancel, go = [h.event(key, name) for name in ("ready", "cancel", "go")]
    trace("waiter-ready")
    h.signal(ready)
    if h.wait(deadline - time.monotonic(), cancel, go, proc) != 1:
        return False
    trace("waiter-committed")
    if h.wait(EXIT_SECONDS, proc) != 0:
        trace("exit-timeout")
        raise TimeoutError
    if not h.clean_exit(proc):
        trace("abnormal-exit")
        raise OSError("Old process failed")
    trace("old-exited")
    lock = session_lock()
    if not lock.tryLock(0):
        trace("manual-race")
        raise OSError("Session already owned")
    try:
        if fingerprint(Path("accounts.json").read_bytes()) != digest:
            raise OSError("Selection changed")
        trace("lock-free")
    finally:
        lock.unlock()  # only the waiter's own probe, after old process death
    # A separate single-use admission event prevents replaying resume argv.
    ticket = uuid4().hex
    permit = h.event(ticket, "permit", True)
    claimed = h.event(ticket, "claimed", True)
    h.signal(permit)
    trace("launch")
    spawn(RESUME, ticket, digest, str(time.monotonic() + 20))
    if h.wait(20, claimed) != 0:
        raise TimeoutError
    trace("waiter-done")
    return True


def dispatch(args):
    """Return the expected registry fingerprint, or exit in helper mode."""
    if not args or args[0] not in (WAIT, RESUME):
        return None
    waiting = args[0] == WAIT
    try:
        if len(args) != (6 if waiting else 4):
            raise ValueError
        key, digest = args[1:3]
        if not re.fullmatch("[a-f0-9]{32}", key) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError
        deadline = float(args[-1])
        if not 0 < deadline - time.monotonic() <= (PREPARE_SECONDS if waiting else 20):
            raise ValueError
        with Handles() as h:
            if waiting:
                raise SystemExit(0 if _wait(h, key, digest, int(args[3]), int(args[4]), deadline) else 1)
            if h.wait(0, h.event(key, "permit")) != 0:
                raise ValueError
            h.signal(h.event(key, "claimed"))
            trace("resume")
            return digest
    except Exception:
        trace("handoff-rejected")
        if waiting and sys.platform == "win32":
            notify_failure()
        raise SystemExit(1) from None
