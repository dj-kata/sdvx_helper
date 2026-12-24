"""旧Portalファイルの整理。保存先は実行中の配布版の隣に限定する。"""
import os
from pathlib import Path
import stat
import sys

from src.portal_distribution import MAX_SIZE, read_client, runtime_resource_stat

_LEGACY = "portal_secret.txt"


def _file_id(info):
    # リンク、再解析ポイント、同じ実体への別名、識別不能なファイルは変更しない。
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not 0 < info.st_size <= MAX_SIZE):
        raise ValueError("Not eligible for Portal cleanup")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _remove_windows(path, identity, value):
    """排他ハンドルで再照合し、同じハンドルを使って削除する。"""
    import ctypes
    from ctypes import wintypes
    import msvcrt

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    dispose = api.SetFileInformationByHandle
    dispose.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    dispose.restype = wintypes.BOOL
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    # GENERIC_READ | DELETE, 共有なし, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT
    handle = create(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        return False
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except (OSError, ValueError, OverflowError):
        api.CloseHandle(handle)
        raise
    try:
        if _file_id(os.fstat(fd)) != identity:
            return False
        data = os.read(fd, MAX_SIZE + 1)
        # 旧版の1行だけを許容。空白を削ったり、先頭行だけで判断したりしない。
        if len(data) != identity[2] or data not in (value, value + b"\n", value + b"\r\n"):
            return False
        if _file_id(os.fstat(fd)) != identity:
            return False
        if _client_bytes(path.parent) != value:
            return False
        # FileDispositionInfo (4), FILE_DISPOSITION_INFO.DeleteFile = TRUE
        delete = ctypes.c_ubyte(1)
        return bool(dispose(handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)))
    finally:
        os.close(fd)  # open_osfhandle 以降は fd がハンドルを所有する。


def _client_bytes(app):
    identity = _file_id(runtime_resource_stat(app))
    value = read_client(app)
    if _file_id(runtime_resource_stat(app)) != identity or not value:
        raise ValueError("Missing Portal client data")
    return value.encode("utf-8")


def cleanup_legacy_portal_file() -> bool:
    """Windows配布版の起動時にのみ実行。エラー時は削除せず、起動を継続する。"""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    try:
        exe = Path(sys.executable)
        if not exe.is_absolute() or exe.name.casefold() != "sdvx_helper.exe":
            return False
        info = exe.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        app = exe.resolve(strict=True).parent
        # Detection is shared even when no eligible legacy file exists.
        runtime_resource_stat(app)
        path = app / _LEGACY
        identity = _file_id(path.lstat())
        value = _client_bytes(app)
        return _remove_windows(path, identity, value)
    except (OSError, ValueError, RuntimeError, AttributeError, ImportError, OverflowError):
        # 他のファイルをパス指定で消す代替処理は行わない。次回起動時に再判定する。
        return False
