#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import sys
import requests
import shutil
import subprocess
import queue
import tempfile
import threading
import webbrowser
from pathlib import Path
from packaging import version
import tkinter as tk
from tkinter import ttk, messagebox

import traceback
from stream_helper_core.github_update import (
    GitHubReleases, GitHubUpdateError, download_verified_asset, parse_release_version,
)
from src.logger import get_logger
logger = get_logger(__name__)

class UpdateCancelled(Exception):
    """Stop preparing an update without treating the cancellation as an error."""


class GitHubUpdater:
    def __init__(self, github_author='', github_repo='', zipfile_basename='', current_version='', main_exe_name=None, updator_exe_name=None, include_prerelease_updates=False):
        """
        GitHub自動アップデータの初期化

        Args:
            github_repo (str): GitHubリポジトリ（例: "username/repository"）
            current_version (str): 現在のバージョン（例: "1.0.0"）
            main_exe_name (str): メインプログラムのexe名（例: "main.exe"）
            updator_exe_name (str): アップデート用プログラムのexe名 (例: "update.exe"）
        """
        self.github_author = github_author
        self.github_repo = github_repo
        self.zipfile_basename = zipfile_basename
        self.current_version = current_version
        self.include_prerelease_updates = include_prerelease_updates
        self.main_exe_name = main_exe_name or "main.exe"
        self.updator_exe_name = updator_exe_name or "update.exe"
        self.base_dir = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path.cwd()
        self.temp_dir = self.base_dir / "tmp"
        logger.debug(f"base_dir:{self.base_dir}")

        # GUI関連
        self.root = None
        self.progress_var = None
        self.status_var = None
        self.progress_frame = None
        self.last_release_notes = ''
        self.last_release_url = ''
        self.last_release_is_prerelease = False
        self.last_release_blocked = False
        self._verified_asset = None

    parse_version = staticmethod(parse_release_version)

    def get_latest_release(self):
        """GitHub Releasesから更新設定に合う配布ZIPを選ぶ。"""
        api = f"https://api.github.com/repos/{self.github_author}/{self.github_repo}/releases"
        endpoint = f"{api}?per_page=30" if self.include_prerelease_updates else f"{api}/latest"
        response = requests.get(
            endpoint, headers={'Accept': 'application/vnd.github+json'}, timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
        releases = payload if self.include_prerelease_updates else [payload]
        if not isinstance(releases, list):
            raise ValueError('GitHubから取得したリリース一覧の形式が不正です')
        archive = f"{self.zipfile_basename}.zip"

        candidates = []
        for release in releases:
            if not isinstance(release, dict) or release.get('draft'):
                continue
            tag = release.get('tag_name')
            if not isinstance(tag, str) or not tag:
                continue
            try:
                parsed = self.parse_version(tag)
            except version.InvalidVersion:
                logger.warning("解釈できないリリースタグ: %s", tag)
                continue
            prerelease = bool(release.get('prerelease')) or parsed.is_prerelease
            if prerelease and not self.include_prerelease_updates:
                continue
            # Keep SDVX's historical rule: choose the newest release *with
            # the ZIP name*. Validate metadata only after choosing; a bad
            # newest ZIP must not silently downgrade to an older asset.
            if not any(isinstance(asset, dict) and asset.get('name') == archive
                       for asset in release.get('assets') or ()):
                continue
            candidates.append((parsed, not prerelease, release))

        if not candidates:
            raise RuntimeError('更新用ZIPのあるリリースが見つかりませんでした')
        return max(candidates, key=lambda item: item[:2])

    def check_for_updates(self):
        """新しいリリースのタグとダウンロードURLを返す。"""
        self.last_release_notes = ''
        self.last_release_url = ''
        self.last_release_is_prerelease = False
        self.last_release_blocked = False
        self._verified_asset = None
        try:
            _latest, _stable, release = self.get_latest_release()
            checked = GitHubReleases(self.github_author, self.github_repo).inspect(
                release,
                current_version=self.current_version,
                asset_name=f"{self.zipfile_basename}.zip",
            )
            if not checked.newer:
                return False, checked.tag, None

            self.last_release_notes = checked.notes
            self.last_release_url = checked.page_url
            self.last_release_is_prerelease = checked.prerelease
            self._verified_asset = checked.asset
            if checked.asset is None:
                self.last_release_blocked = True
                logger.warning("配布ZIPのアップロード状態・公式URL・SHA-256を確認できません: %s",
                               self.last_release_url)
                return False, checked.tag, None
            return True, checked.tag, checked.asset.url
        except Exception:
            logger.exception("アップデート情報を取得できませんでした")
            return False, None, None

    def create_gui(self):
        """アップデート用GUIの作成"""
        self.root = tk.Tk()
        self.root.title("プログラム更新中...")
        self.center_window(500, 200)
        self.root.resizable(False, False)
        self.root.withdraw()

        # メインフレーム
        self.progress_frame = ttk.Frame(self.root, padding="20")

        # タイトル
        title_label = ttk.Label(self.progress_frame, text="プログラムを最新版に更新しています...",
                               font=("Arial", 12, "bold"))
        title_label.pack(pady=(0, 20))

        # ステータステキスト
        self.status_var = tk.StringVar(value="更新確認中...")
        status_label = ttk.Label(self.progress_frame, textvariable=self.status_var)
        status_label.pack(pady=(0, 10))

        # プログレスバー
        self.progress_var = tk.DoubleVar()
        self.progress_bar = ttk.Progressbar(self.progress_frame, variable=self.progress_var,
                                          maximum=100, length=400)
        self.progress_bar.pack(pady=(0, 20))

        # キャンセルボタン
        cancel_button = ttk.Button(self.progress_frame, text="キャンセル",
                                 command=self.request_cancel)
        cancel_button.pack()

    def center_window(self, width, height):
        """指定サイズでウィンドウを画面中央に配置する。"""
        x = int((self.root.winfo_screenwidth() - width) / 2)
        y = int((self.root.winfo_screenheight() - height) / 2)
        self.root.geometry(f'{width}x{height}+{x}+{y}')

    def open_release_page(self):
        """最新Releaseの情報ページを既定のブラウザで開く。"""
        if not self.last_release_url:
            return False
        return webbrowser.open(self.last_release_url)

    def confirm_update(self, latest_version):
        """リリース情報とノートを表示し、更新するか確認する。"""
        self.root.title("アップデート確認")
        self.center_window(680, 520)
        self.root.resizable(True, True)

        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(4, weight=1)

        release_kind = 'プレリリース版' if self.last_release_is_prerelease else '正式版'
        ttk.Label(
            frame,
            text=f"新しい{release_kind}（{latest_version}）が利用可能です。",
            font=("Arial", 12, "bold"),
        ).grid(row=0, column=0, sticky=tk.W, pady=(0, 4))
        ttk.Label(
            frame,
            text=f"現在のバージョン: {self.current_version}",
        ).grid(row=1, column=0, sticky=tk.W, pady=(0, 12))

        release_link = tk.Label(
            frame,
            text="GitHubでリリース情報を開く",
            anchor=tk.W,
            justify=tk.LEFT,
            foreground="#0563c1",
            cursor="hand2",
            font=("Arial", 9, "underline"),
            takefocus=True,
        )
        release_link.grid(row=2, column=0, sticky=tk.EW, pady=(0, 12))
        release_link.bind("<Button-1>", lambda _event: self.open_release_page())
        release_link.bind("<Return>", lambda _event: self.open_release_page())

        ttk.Label(frame, text="リリースノート").grid(
            row=3, column=0, sticky=tk.W, pady=(0, 4)
        )
        notes_frame = ttk.Frame(frame)
        notes_frame.grid(row=4, column=0, sticky=tk.NSEW)
        notes_frame.columnconfigure(0, weight=1)
        notes_frame.rowconfigure(0, weight=1)

        notes_text = tk.Text(
            notes_frame,
            wrap=tk.WORD,
            padx=8,
            pady=8,
            height=14,
            relief=tk.SOLID,
            borderwidth=1,
        )
        notes_scrollbar = ttk.Scrollbar(
            notes_frame,
            orient=tk.VERTICAL,
            command=notes_text.yview,
        )
        notes_text.configure(yscrollcommand=notes_scrollbar.set)
        notes_text.grid(row=0, column=0, sticky=tk.NSEW)
        notes_scrollbar.grid(row=0, column=1, sticky=tk.NS)
        notes_text.insert(
            tk.END,
            self.last_release_notes or 'リリースノートはありません。',
        )
        notes_text.configure(state=tk.DISABLED)

        decision = tk.StringVar(value='')
        button_frame = ttk.Frame(frame)
        button_frame.grid(row=5, column=0, sticky=tk.E, pady=(16, 0))
        ttk.Button(
            button_frame,
            text="今すぐ更新",
            command=lambda: decision.set('yes'),
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            button_frame,
            text="キャンセル",
            command=lambda: decision.set('no'),
        ).pack(side=tk.LEFT)

        self.root.protocol("WM_DELETE_WINDOW", lambda: decision.set('no'))
        self.root.deiconify()
        self.root.lift()
        self.root.wait_variable(decision)
        should_update = decision.get() == 'yes'
        frame.destroy()

        if should_update:
            self.root.title("プログラム更新中...")
            self.center_window(500, 200)
            self.root.resizable(False, False)
            self.progress_frame.pack(fill=tk.BOTH, expand=True)
            self.root.protocol("WM_DELETE_WINDOW", self.request_cancel)
            self.root.update_idletasks()
        return should_update

    @staticmethod
    def _check_cancelled(cancelled):
        if cancelled.is_set():
            raise UpdateCancelled()

    def download_file(self, url, filepath, events, cancelled):
        """配布元が公開したSHA-256と一致した場合だけステージングする。"""
        self._check_cancelled(cancelled)
        asset = self._verified_asset
        if asset is None or asset.url != url:
            raise GitHubUpdateError("確認済みの配布ZIPがありません。")

        def progress(downloaded, total):
            self._check_cancelled(cancelled)
            # Unknown Content-Length still reports downloaded KiB and uses
            # the same cancellation path, without inventing a percentage.
            percent = min(50, downloaded * 50 / total) if total else None
            events.put(('progress', (percent, downloaded // 1024)))

        download_verified_asset(url, filepath, asset.digest, on_progress=progress)
        self._check_cancelled(cancelled)

    def validate_staged_version(self, release_tag):
        """A valid digest identifies the asset, not the version it contains."""
        root = self.temp_dir / self.zipfile_basename
        staged = root / "version.txt"
        # A release never contains registry or private score store data.
        # Reject rather than overwrite users' account identities or stores.
        if root.is_dir() and any(p.name.casefold() in ("accounts.json", "accounts") for p in root.iterdir()):
            raise GitHubUpdateError("更新用ZIPにアカウントの個人データが含まれています。")
        try:
            archive_version = self.parse_version(staged.read_text(encoding="utf-8").strip())
            release_version = self.parse_version(release_tag)
        except (OSError, UnicodeError, version.InvalidVersion) as exc:
            raise GitHubUpdateError("更新用ZIP内の version.txt がないか、形式が不正です。") from exc
        if archive_version != release_version:
            raise GitHubUpdateError("更新用ZIP内のバージョンがリリースタグと一致しません。")

    def create_restart_script(self):
        """終了後に全ファイルを更新する。失敗時は再起動せず展開元を残す。"""
        if not sys.platform.startswith('win'):
            raise RuntimeError('自動更新はWindowsでのみ利用できます')
        source = self.temp_dir / self.zipfile_basename
        for required in (self.main_exe_name, 'version.txt', 'lib'):
            path = source / required
            present = path.is_dir() if required == 'lib' else path.is_file()
            if not present:
                raise RuntimeError(f'更新用ZIPに必要なファイルがありません: {required}')

        def batch_value(value):
            value = str(value)
            if any(char in value for char in ('"', '\r', '\n')):
                raise ValueError('更新先のパスに使用できない文字があります')
            return value.replace('%', '%%')

        script_path = self.base_dir / "restart_update.bat"
        script_content = f"""@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
set "UPDATE_STAGE={batch_value(self.temp_dir)}"
set "UPDATE_SOURCE={batch_value(source)}"
set "UPDATE_DEST={batch_value(self.base_dir)}"
set "UPDATE_EXE={batch_value(self.main_exe_name)}"
set "UPDATE_LOG=%UPDATE_DEST%\\update_install.log"
set /a WAIT_COUNT=0
:wait_exit
tasklist /FI "PID eq {os.getpid()}" /NH | findstr /R /C:" {os.getpid()} " >nul
if errorlevel 1 goto install
set /a WAIT_COUNT+=1
if %WAIT_COUNT% GEQ 60 goto wait_failed
ping -n 2 127.0.0.1 >nul
goto wait_exit

:install
robocopy "%UPDATE_SOURCE%" "%UPDATE_DEST%" /E /COPY:DAT /IS /IT /R:5 /W:2 /XF version.txt /LOG:"%UPDATE_LOG%"
if errorlevel 8 goto failed
copy /Y "%UPDATE_SOURCE%\\version.txt" "%UPDATE_DEST%\\version.txt" >>"%UPDATE_LOG%" 2>&1
if errorlevel 1 goto failed
start "" /D "%UPDATE_DEST%" "%UPDATE_DEST%\\%UPDATE_EXE%"
if errorlevel 1 goto failed
rmdir /S /Q "%UPDATE_STAGE%"
endlocal
del "%~f0"
exit /b 0

:wait_failed
echo アプリの終了待ちがタイムアウトしました。>"%UPDATE_LOG%"
:failed
echo 更新に失敗しました。アプリは再起動しません。
echo "%UPDATE_LOG%" を確認してください。
echo アプリをすべて終了して、最新版ZIPを手動で展開してください。
pause
exit /b 1
"""
        with open(script_path, 'w', encoding='utf-8', newline='\r\n') as f:
            f.write(script_content)
        logger.info(f"path:{script_path}")
        return script_path

    def request_cancel(self):
        self.cancelled.set()
        self.status_var.set("更新のキャンセルを待っています...")

    def check_and_update(self, show_no_update_message=False):
        """更新を確認し、終了後のインストールを予約した場合はTrueを返す。"""
        available, latest, download_url = self.check_for_updates()
        if not available:
            if self.last_release_blocked:
                messagebox.showwarning(
                    "アップデート確認",
                    f"{latest} の配布ZIPのアップロード状態・公式URL・SHA-256を確認できないため、"
                    f"自動更新を中止しました。\n正規リリースページ: {self.last_release_url}",
                )
            elif show_no_update_message:
                if latest:
                    messagebox.showinfo(
                        "アップデート確認",
                        f"利用できる更新はありません。現在のバージョン: {self.current_version}",
                    )
                else:
                    messagebox.showerror("アップデート確認", "アップデート情報を取得できませんでした。")
            return False

        self.create_gui()
        try:
            if not self.confirm_update(latest):
                return False
            if sys.platform != 'win32':
                messagebox.showerror("アップデート確認", "自動更新はWindowsでのみ利用できます。", parent=self.root)
                return False
            return self.prepare_update(download_url, latest)
        finally:
            self.root.destroy()
            self.root = None

    def prepare_update(self, download_url, release_tag):
        events = queue.SimpleQueue()
        self.cancelled = threading.Event()
        self.status_var.set("最新版をダウンロード中...")

        def prepare():
            try:
                zip_path = self.temp_dir / 'update.zip'
                self.download_file(download_url, zip_path, events, self.cancelled)
                self._check_cancelled(self.cancelled)
                events.put(('status', '更新用ファイルを展開中...'))
                shutil.unpack_archive(zip_path, self.temp_dir)
                self._check_cancelled(self.cancelled)
                self.validate_staged_version(release_tag)
            except UpdateCancelled:
                pass
            except requests.RequestException as exc:
                # A failed GitHub asset redirect can include its signed query
                # in RequestException. Do not emit that URL to logs or Tk.
                logger.warning("配布ZIPの通信エラー: %s", type(exc).__name__)
                events.put(('error', '配布ZIPのダウンロードを完了できませんでした。'))
            except Exception as exc:
                logger.exception("更新の準備に失敗しました")
                events.put(('error', str(exc)))
            finally:
                events.put(('finished', None))

        staging_root = self.base_dir / "tmp"
        staging_root.mkdir(exist_ok=True)
        self.temp_dir = Path(tempfile.mkdtemp(prefix="sdvx-update-", dir=staging_root))
        threading.Thread(target=prepare, daemon=True).start()
        done = tk.BooleanVar(master=self.root, value=False)
        error = None

        def consume_events():
            nonlocal error
            while not events.empty():
                kind, data = events.get()
                if kind == 'finished':
                    done.set(True)
                    return
                if kind == 'error':
                    error = data
                elif not self.cancelled.is_set():
                    if kind == 'progress':
                        progress, kib = data
                        if progress is not None:
                            self.progress_var.set(progress)
                        self.status_var.set(f"ダウンロード中... {kib} KB")
                    elif kind == 'status':
                        self.status_var.set(data)
            self.root.after(50, consume_events)

        self.root.after(0, consume_events)
        self.root.wait_variable(done)
        if self.cancelled.is_set() or error is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            if error is not None and not self.cancelled.is_set():
                messagebox.showerror("更新エラー", error, parent=self.root)
            return False

        try:
            script = self.create_restart_script()
            subprocess.Popen(
                ["cmd.exe", "/d", "/c", str(script)],
                cwd=self.base_dir,
                close_fds=True,
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
        except Exception as exc:
            logger.exception("更新を開始できませんでした")
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            messagebox.showerror("更新エラー", str(exc), parent=self.root)
            return False
        return True


def main():
    try:
        with open('version.txt', 'r', encoding='utf-8') as f:
            SWVER = f.readline().strip()
    except Exception:
        logger.debug(traceback.format_exc())
        SWVER = "0.0.0"

    from src.config import Config

    updater = GitHubUpdater(
        github_author='dj-kata',
        github_repo='sdvx_helper',
        zipfile_basename='sdvx_helper',
        current_version=SWVER,           # 現在のバージョン
        main_exe_name="sdvx_helper.exe",  # メインプログラムのexe名
        include_prerelease_updates=Config().include_prerelease_updates,
    )

    # メインプログラムから呼び出す場合
    if updater.check_and_update():
        sys.exit(0)


if __name__ == "__main__":
    main()
