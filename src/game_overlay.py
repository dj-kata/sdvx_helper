"""選曲・リザルト時にSDVXのウィンドウへログを重ねる。"""

import ctypes
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from src.classes import detect_mode
from src.logger import get_logger

logger = get_logger(__name__)


class GameOverlay(QWidget):
    def __init__(self, window):
        flags = (
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
        )
        super().__init__(window, flags)
        self.window = window
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.label = QLabel()
        self.label.setTextFormat(Qt.PlainText)
        self.label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.label.setStyleSheet(
            "QLabel { color: white; background: rgba(12, 19, 34, 225);"
            "border: 1px solid #6ba5dc; border-radius: 8px; padding: 8px; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.refresh)
        self._excluded_hwnd = None
        self._last_hidden_reason = None
        self._next_affinity_check = 0.0
        self.user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
        if self.user32:
            self.user32.GetForegroundWindow.restype = wintypes.HWND
            self.user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            self.user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
            self.user32.SetWindowPos.restype = wintypes.BOOL
            self.user32.SetWindowPos.argtypes = [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]

    def set_enabled(self, enabled):
        if enabled and self.user32:
            self._next_affinity_check = 0.0
            self.timer.start()
        else:
            self.timer.stop()
            self.hide()

    def _hide_for(self, reason):
        self.hide()
        if reason != self._last_hidden_reason:
            logger.debug("ゲームオーバーレイ非表示: %s", reason)
            self._last_hidden_reason = reason

    def refresh(self):
        window = self.window
        manager = window.obs_manager
        if (window.current_mode not in (detect_mode.select, detect_mode.result, detect_mode.result_exscore)
                or manager.screen is None):
            self._hide_for("選曲・リザルト画面の取得待ち")
            return
        capture = manager.direct_capture
        foreground = self.user32.GetForegroundWindow()
        if not foreground or not capture or not capture.matches_target_window(foreground):
            self._hide_for("対象ゲームウィンドウが前面にありません")
            return
        bbox = capture.client_screen_bbox(foreground)
        if not bbox:
            self._hide_for("ゲームウィンドウの領域を取得できません")
            return
        text = self.overlay_text()
        if not text:
            self._hide_for("有効な表示項目のデータがありません")
            return

        left, top, right, bottom = bbox
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            self._hide_for("ゲームウィンドウの領域が空です")
            return

        hwnd = int(self.winId())
        now = time.monotonic()
        if self._excluded_hwnd != hwnd and now < self._next_affinity_check:
            return

        self.label.setText(text)
        panel_width = min(int(width * 0.92), 580)
        panel_height = min(int(height * 0.46), 255)
        # Qtのレイアウトにも論理ピクセルでサイズを通知する。
        dpr = self.devicePixelRatioF()
        self.resize(max(1, round(panel_width / dpr)), max(1, round(panel_height / dpr)))
        self.show()
        hwnd = int(self.winId())
        if self._excluded_hwnd != hwnd:
            # 表示初期化後のHWNDに適用し、一時的に失敗した場合は再試行する。
            if not self.user32.SetWindowDisplayAffinity(hwnd, 0x11):
                self._next_affinity_check = now + 2.0
                self._hide_for(f"キャプチャから除外できません (Win32 {ctypes.get_last_error()})")
                return
            self._excluded_hwnd = hwnd

        # Win32座標で配置し、DPIが異なるモニター間でも位置を合わせる。
        if not self.user32.SetWindowPos(
            hwnd, wintypes.HWND(-1), left + (width - panel_width) // 2,
            bottom - panel_height - int(height * 0.05),
            panel_width, panel_height, 0x0010,  # SWP_NOACTIVATE
        ):
            self._hide_for(f"ウィンドウを配置できません (Win32 {ctypes.get_last_error()})")
            return
        self._last_hidden_reason = None

    def overlay_text(self):
        server = self.window.result_database.ws_server
        if not server:
            return ""
        song = server.cursong_data or {}
        today = (server.today_results_data or {}).get("items", [])
        config = self.window.config
        jp = config.language == "ja"

        def score(value):
            return f"{value:,}" if value is not None else "—"

        lines = []
        if config.game_overlay_song_history and song.get("title"):
            title = "単曲ログ" if jp else "Song history"
            lines.append(f"{title} · {song['title']} [{song['display_difficulty']}]")
            lines.append(f"BEST {score(song['best_score'])}  /  EX {score(song['best_ex'])}")
            lines.extend(
                f"{item['date']}  {score(item.get('score'))}  EX {score(item.get('exscore'))}"
                for item in song["items"][:2]
            )
        if config.game_overlay_rivals:
            rivals = [item for item in song.get("rival_items", []) if not item.get("is_me")]
            if rivals:
                lines.append("ライバル" if jp else "Rivals")
                lines.extend(
                    f"{item['player']}  {score(item.get('score'))}"
                    for item in rivals[:2]
                )
        if config.game_overlay_today_results and today:
            title = "当日のプレーログ" if jp else "Today's results"
            lines.append(f"{title} · {len(today)}")
            lines.extend(
                f"{item['title']} [{item['difficulty']}]  {score(item.get('score'))}"
                for item in today[:3]
            )
        return "\n".join(lines)
