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
from urllib.parse import quote
from packaging import version
import tkinter as tk
from tkinter import ttk, messagebox

import traceback
from src.logger import get_logger
logger = get_logger(__name__)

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

    @staticmethod
    def parse_version(tag):
        """v.付きの既存タグを含め、PEP 440の順序で比較する。"""
        return version.Version(tag.removeprefix('v.'))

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
        archive = f"{self.zipfile_basename}.zip"

        candidates = []
        for release in releases:
            tag = release.get('tag_name') or ''
            if release.get('draft'):
                continue
            try:
                parsed = self.parse_version(tag)
            except version.InvalidVersion:
                logger.warning("解釈できないリリースタグ: %s", tag)
                continue
            prerelease = bool(release.get('prerelease')) or parsed.is_prerelease
            if prerelease and not self.include_prerelease_updates:
                continue
            if not any(asset.get('name') == archive for asset in release.get('assets', [])):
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
        try:
            latest, stable, release = self.get_latest_release()
            tag = release['tag_name']
            current = self.parse_version(self.current_version)
            if latest <= current:
                return False, tag, None

            repo = f"https://github.com/{self.github_author}/{self.github_repo}/releases"
            tag_path = quote(tag, safe='')
            self.last_release_notes = release.get('body') or ''
            self.last_release_url = f"{repo}/tag/{tag_path}"
            self.last_release_is_prerelease = not stable
            archive = quote(f"{self.zipfile_basename}.zip", safe='')
            return True, tag, f"{repo}/download/{tag_path}/{archive}"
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

    def download_file(self, url, filepath, events, cancelled):
        """ZIPをダウンロードし、進捗をGUIスレッドへ送る。"""
        with requests.get(url, stream=True, timeout=30) as response:
            response.raise_for_status()
            total = int(response.headers.get('content-length', 0))
            downloaded = 0
            with filepath.open('wb') as target:
                for chunk in response.iter_content(chunk_size=65536):
                    if cancelled.is_set():
                        return
                    target.write(chunk)
                    downloaded += len(chunk)
                    if total:
                        events.put(('progress', (downloaded * 50 / total, downloaded // 1024)))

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

    def check_and_update(self, show_no_update_message=False, *, checked=None, confirmed=False):
        """更新を確認し、終了後のインストールを予約した場合はTrueを返す。"""
        available, latest, download_url = checked if checked is not None else self.check_for_updates()
        if not available:
            if show_no_update_message:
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
            if confirmed:
                self.progress_frame.pack(fill=tk.BOTH, expand=True)
                self.root.protocol("WM_DELETE_WINDOW", self.request_cancel)
                self.root.deiconify()
            elif not self.confirm_update(latest):
                return False
            if sys.platform != 'win32':
                messagebox.showerror("アップデート確認", "自動更新はWindowsでのみ利用できます。", parent=self.root)
                return False
            return self.prepare_update(download_url)
        finally:
            self.root.destroy()
            self.root = None

    def prepare_update(self, download_url):
        events = queue.SimpleQueue()
        self.cancelled = threading.Event()
        self.status_var.set("最新版をダウンロード中...")

        def prepare():
            try:
                zip_path = self.temp_dir / 'update.zip'
                self.download_file(download_url, zip_path, events, self.cancelled)
                if not self.cancelled.is_set():
                    events.put(('status', '更新用ファイルを展開中...'))
                    shutil.unpack_archive(zip_path, self.temp_dir)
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
