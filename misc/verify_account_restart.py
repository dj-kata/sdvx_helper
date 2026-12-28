"""Exercise real Windows sessions using only the public GUI and loopback APIs."""
from contextlib import ExitStack, closing
import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen
from zipfile import ZipFile

from websockets.sync.client import connect
from src.account_restart import Handles, LOCK
from src.accounts import Accounts
from src.config import Config
from misc.verify_bundled_distribution import create_account_smoke_fixture


def eventually(fn, seconds, stage):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("Timeout: " + stage)


def windows(pid):
    user = ctypes.windll.user32
    matches = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        owner = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(512)
            kind = ctypes.create_unicode_buffer(128)
            user.GetWindowTextW(hwnd, title, len(title))
            user.GetClassNameW(hwnd, kind, len(kind))
            matches.append((hwnd, title.value, kind.value))
        return True

    user.EnumWindows(visit, 0)
    return matches


def find(pid, predicate, stage):
    try:
        return eventually(lambda: next((hwnd for hwnd, title, kind in windows(pid)
                                        if predicate(title, kind)), None), 6, stage)
    except AssertionError:
        print("Visible Qt classes:", [kind for _, _, kind in windows(pid)])
        raise


def post(hwnd, msg, key=0, detail=0):
    assert ctypes.windll.user32.PostMessageW(hwnd, msg, key, detail)


def switch(hwnd, pid, index, profiles):
    # Measure the same Fusion menu on this runner (font and DPI dependent).
    from PySide6.QtWidgets import QMenuBar, QMenu
    bar = QMenuBar()
    for name in ("&File", "&Tool", "Account"):
        action = bar.addMenu(name).menuAction()
    bar.resize(640, 30)
    point = bar.actionGeometry(action).center()
    scale = bar.devicePixelRatioF()
    pos = int(point.x() * scale) | (int(point.y() * scale) << 16)
    post(hwnd, 0x200, 0, pos)
    post(hwnd, 0x201, 1, pos)
    post(hwnd, 0x202, 0, pos)
    menu = find(pid, lambda _, kind: "QWindowPopup" in kind or "QMenu" in kind, "account menu")
    model = QMenu()
    for profile in profiles:
        model.addAction(profile.name).setCheckable(True)
    model.addSeparator()
    model.addAction("Manage accounts…")
    model.resize(model.sizeHint())
    y = model.actionGeometry(model.actions()[index]).center().y()
    pos = 40 | (int(y * scale) << 16)
    post(menu, 0x200, 0, pos)
    post(menu, 0x201, 1, pos)
    post(menu, 0x202, 0, pos)
    confirm = find(pid, lambda title, _: title == "Account", "switch confirmation")
    # Windows Fusion orders Yes, No at the bottom right. Target the
    # button directly; hosted runners do not guarantee keyboard focus.
    rect = wt.RECT()
    assert ctypes.windll.user32.GetClientRect(confirm, ctypes.byref(rect))
    pos = (rect.right - int(135 * scale)) | ((rect.bottom - int(23 * scale)) << 16)
    post(confirm, 0x200, 0, pos)
    post(confirm, 0x201, 1, pos)
    post(confirm, 0x202, 0, pos)


def ports():
    with ExitStack() as stack:
        probes = [stack.enter_context(socket.socket()) for _ in range(3)]
        for probe in probes:
            probe.bind(("127.0.0.1", 0))
        return [probe.getsockname()[1] for probe in probes]


def events(work):
    log = work / "log/startup.log"
    return [line.split() for line in log.read_text("ascii").splitlines()
            if len(line.split()) == 4] if log.exists() else []


def sessions(work, cmd):
    web, api, http = ports()
    create_account_smoke_fixture(work)
    reg = Accounts(work / "accounts.json")
    b = reg.active_id
    a = reg.add("共有 A", share_with="default").id
    c = reg.add("共有 C", share_with=b).id
    reg.select("default")
    reg.save()
    for ident in reg.profiles:
        cfg = Config(str(work / "config.json"), account_paths=reg.paths(ident))
        cfg.language = "en"
        cfg.capture_method = "direct_window"
        cfg.direct_capture_title = "Synthetic absent game"
        cfg.game_overlay_enabled = False
        cfg.monitor_source_name = "source-" + reg.profiles[ident].name
        cfg.player_name = "group-" + reg.profiles[ident].store_id
        cfg.websocket_data_port = web
        cfg.developer_api_port = api
        cfg.developer_api_enabled = True
        cfg.mobile_score_server_enabled = True
        cfg.mobile_score_server_host = "127.0.0.1"
        cfg.mobile_score_server_port = http
        assert cfg.save_config()

    env = dict(os.environ, QT_QPA_PLATFORM="windows", NO_PROXY="127.0.0.1,localhost",
               ALL_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
               HTTPS_PROXY="http://127.0.0.1:1")
    for name in ("maya2_key", "SDVX_PORTAL_DISTRIBUTABLE_VALUE"):
        env.pop(name, None)
    first = subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sequence = ["default", a, b, c, "default"]
    previous = []
    with Handles() as handles:
        for n, expected in enumerate(sequence):
            def shown():
                return next((int(pid) for _, pid, _, stage in events(work)
                             if stage == "shown" and int(pid) not in previous), None)
            pid = eventually(shown, 55, "new session")
            previous.append(pid)
            proc, _ = handles.process(pid)
            assert (work / LOCK).read_text(encoding="utf-8").splitlines()[0] == str(pid)
            active = Accounts(work / "accounts.json")
            assert active.active_id == expected, (n, sequence.index(active.active_id))
            hwnd = find(pid, lambda title, _: title.endswith(" — " + active.active.name), "active window")
            cfg = Config(str(work / "config.json"), account_paths=active.paths())
            assert cfg.monitor_source_name == "source-" + active.active.name
            assert cfg.player_name == "group-" + active.active.store_id
            with connect(f"ws://127.0.0.1:{api}/api/v1?topics=play", proxy=None, open_timeout=3) as ws:
                assert json.loads(ws.recv(timeout=3))["type"] == "play"
            with connect(f"ws://127.0.0.1:{web}", proxy=None, open_timeout=3) as ws:
                assert json.loads(ws.recv(timeout=3))["type"] == "hello"
            with urlopen(f"http://127.0.0.1:{http}/api/history", timeout=3) as response:
                items = json.load(response)["items"]
                assert [row["score"] for row in items] == [7100000 if expected in ("default", a) else 9200000]
            with closing(sqlite3.connect(active.paths().score_db, timeout=0)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
            print("session", n, "pid", pid, "selection, lock, DB, API, HTTP, WS OK", flush=True)
            if n == 4:
                post(hwnd, 0x10)  # WM_CLOSE, no switch
            else:
                eventually(lambda: any(int(p) == pid and stage == "music-check-finished"
                                       for _, p, _, stage in events(work)), 15, "initial background job")
                switch(hwnd, pid, list(reg.profiles).index(sequence[n + 1]), reg.profiles.values())
            if handles.wait(35, proc) != 0 or not handles.clean_exit(proc):
                print("Remaining windows:", [kind for _, _, kind in windows(pid)])
                raise AssertionError("old session did not exit cleanly")
    first.wait(timeout=5)
    records = events(work)
    stages = [row[3] for row in records]
    assert stages.count("shown") == 5 and stages.count("launch") == stages.count("waiter-done") == 4
    assert [s for s in stages if s in ("locked", "old-exited", "lock-free", "launch")] == (
        ["locked", "old-exited", "lock-free", "launch"] * 4 + ["locked"])
    assert stages.count("waiter-claimed") == 4
    assert [stage for stage in stages if stage in ("shown", "waiter-done")] == (
        ["shown"] + ["shown", "waiter-done"] * 4)
    for _, pid, _, stage in records:
        if stage == "waiter-ready":
            with Handles() as handles:
                try:
                    proc, _ = handles.process(int(pid))
                except OSError as exc:
                    if exc.winerror != 87:
                        raise
                else:
                    assert handles.wait(2, proc) == 0 and handles.clean_exit(proc)
    # A stale file can survive interpreter shutdown. Require the same
    # non-forcing acquisition as a manual start from a different process.
    from PySide6.QtCore import QLockFile
    probe = QLockFile(str(work / LOCK))
    probe.setStaleLockTime(0)
    assert probe.tryLock(0), "session lock still owned after normal exit"
    probe.unlock()
    assert not (work / LOCK).exists()


def main():
    os.environ["QT_QPA_PLATFORM"] = "windows"
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    app.setStyle("Fusion")
    with TemporaryDirectory(prefix="SDVX 再起動 ", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        if len(sys.argv) == 2:
            with ZipFile(sys.argv[1]) as archive:
                archive.extractall(root)
            mode, cmd = "frozen", [str(root / "sdvx_helper/sdvx_helper.exe")]
        else:
            mode, cmd = "source", [sys.executable, str(Path.cwd() / "sdvx_helper.pyw")]
        work = root / ("別 作業 " + mode)
        work.mkdir()
        try:
            sessions(work, cmd)
        finally:
            for row in events(work):
                print(mode, *row)
        print(mode, "four automatic switches and normal exit passed")


if __name__ == "__main__":
    main()
