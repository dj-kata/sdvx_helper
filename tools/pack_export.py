"""Publish a verified, closed local archive without moving the recovery copy."""
from contextlib import contextmanager, ExitStack, suppress
import hashlib
import os
from pathlib import Path
import shutil
import stat
import time
from uuid import uuid4

from tools.select_propose import safe_path, is_link, require


def digest(path):
    with safe_path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").digest()


def _pin_windows(path, stack):
    """Deny delete sharing on each ancestor while the output is being committed."""
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [w.HANDLE]
    # OPEN_EXISTING, BACKUP_SEMANTICS (directory) | OPEN_REPARSE_POINT.
    handle = create(str(path), 0, 3, None, 3, 0x02200000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    stack.callback(close, handle)


@contextmanager
def _directories(home, name):
    home = safe_path(home)
    dest = home / name
    with ExitStack() as stack:
        if os.name == "nt":
            for part in reversed((home, *home.parents)):
                if part != Path(home.anchor):
                    _pin_windows(part, stack)
                    safe_path(part)
            safe_path(dest, missing=True).mkdir(exist_ok=True)
            _pin_windows(dest, stack)
            safe_path(dest)
            yield home, dest, None, None
        else:
            # Bind directory-relative operations to non-link descriptors.
            def enter(parent, child):
                fd = os.open(child, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, fd)
                return fd
            base = enter(None, home.anchor)
            for part in home.parts[1:]:
                base = enter(base, part)
            with suppress(FileExistsError):
                os.mkdir(name, dir_fd=base)
            target = enter(base, name)
            yield home, dest, base, target


def _commit(stage, final, base, target):
    if os.name == "nt":
        # Windows rename, unlike replace, never overwrites an existing name.
        stage.rename(final)
    else:
        os.link(stage.name, final.name, src_dir_fd=base, dst_dir_fd=target, follow_symlinks=False)


def _discard(path, fd, original):
    with suppress(OSError):
        ref = path if fd is None else path.name
        if os.path.samestat(original, os.stat(ref, dir_fd=fd, follow_symlinks=False)):
            os.unlink(ref, dir_fd=fd)


def _check(path, original, expected):
    current = safe_path(path).lstat()
    require(stat.S_ISREG(current.st_mode) and not is_link(current)
            and os.path.samestat(original, current) and digest(path) == expected, "copy mismatch")


def publish(source, expected, complete, home, monitor, *, manual=False):
    """Only called after pack_archive.verify. Return the actual, verified location."""
    monitor.export_kind = ("manual" if manual else "complete") if complete else "partial"
    monitor.export_location = "local"
    monitor.export_status = "ok"
    if home is None:  # Source runs never publish to the checkout.
        return source
    name, prefix = ("提出用", "manual" if manual else "pack") if complete else ("途中停止", "partial")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    failure = "directory"
    try:
        with _directories(home, name) as (base_path, dest, base, target):
            # Stage beside the output directory, not inside it. Its volume can
            # differ from LOCALAPPDATA. A killed process leaves no submit-looking ZIP.
            stage = base_path / (".pack-" + uuid4().hex + ".tmp")
            failure = "copy"
            fd = os.open(stage if base is None else stage.name,
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                         0o600, dir_fd=base)
            identity = os.fstat(fd)
            try:
                with os.fdopen(fd, "wb") as out, safe_path(source).open("rb") as src:
                    shutil.copyfileobj(src, out)
                    out.flush()
                    os.fsync(out.fileno())
                failure = "integrity"
                _check(stage, identity, expected)
                failure = "publish"
                for n in range(1, 1001):
                    suffix = "" if n == 1 else f"-{n:02d}"
                    final = dest / f"{prefix}-{stamp}{suffix}.zip"
                    try:
                        _commit(stage, final, base, target)
                    except FileExistsError:
                        continue
                    failure = "integrity"
                    try:
                        _check(final, identity, expected)
                    except BaseException:
                        _discard(final, target, identity)
                        raise
                    monitor.export_location = "exe"
                    monitor.copy_check = "ok"
                    return final
                raise FileExistsError("collision limit")
            finally:
                _discard(stage, base, identity)
    except (OSError, ValueError, KeyboardInterrupt):
        monitor.fallback = failure
        monitor.copy_check = "failed" if failure == "integrity" else "incomplete"
        monitor.export_status = "failed"
        require(digest(source) == expected, "local archive changed")
        monitor.export_status = "ok"
        return source
