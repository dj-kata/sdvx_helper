"""選曲・リザルト時にSDVXのウィンドウへログを重ねる。"""

import ctypes
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QWidget

from src.classes import detect_mode
from src.funcs import calc_chart_id
from src.game_overlay_panels import draw_overlay_panels, overlay_panels, overlay_viewport
from src.result_image import RESULT_FULL_SIZE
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
        self._scene = None
        self._window_rect = None
        self._next_topmost_refresh = 0.0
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
        server = window.result_database.ws_server
        song = (server.cursong_data or {}) if server else {}
        chart_id = calc_chart_id(window.current_title, window.current_diff)
        if song.get("chart_id") != chart_id:
            song = {}
        today = (server.today_results_data or {}).get("items", ()) if server else ()
        panels = overlay_panels(window.current_mode, window.config, song, today)
        if not panels:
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

        reader = window.screen_reader
        scene = (panels, manager.screen.size, reader.get_orientation(), reader.portrait_content_region)
        if scene != self._scene:
            self._scene = scene
            self.update()
        rect = (left, top, width, height)
        geometry_changed = rect != self._window_rect
        needs_show = not self.isVisible()
        if geometry_changed or needs_show:
            dpr = self.devicePixelRatioF()
            self.resize(max(1, round(width / dpr)), max(1, round(height / dpr)))
        if needs_show:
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
        if geometry_changed or needs_show or now >= self._next_topmost_refresh:
            if not self.user32.SetWindowPos(hwnd, wintypes.HWND(-1), *rect, 0x0010):
                self._hide_for(f"ウィンドウを配置できません (Win32 {ctypes.get_last_error()})")
                return
            self._window_rect = rect
            self._next_topmost_refresh = now + 1.0
        self._last_hidden_reason = None

    def paintEvent(self, event):
        if self._scene is None:
            return
        panels, source_size, orientation, content = self._scene
        angle, (x, y, width, height) = overlay_viewport(
            self.width(), self.height(), source_size, orientation, content,
        )
        with QPainter(self) as painter:
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.transparent)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            if angle == 90:
                painter.translate(self.width(), 0)
            elif angle == -90:
                painter.translate(0, self.height())
            painter.rotate(angle)
            painter.translate(x, y)
            painter.scale(width / RESULT_FULL_SIZE[0], height / RESULT_FULL_SIZE[1])
            draw_overlay_panels(painter, panels)
