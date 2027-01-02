"""
メインウィンドウUI - UIレイアウトと表示更新を担当
"""

from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                               QLabel, QGroupBox, QGridLayout, QPushButton,
                               QMessageBox)
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtCore import QSize, Qt
import time

try:
    import keyboard
    KEYBOARD_AVAILABLE = True
except ImportError:
    KEYBOARD_AVAILABLE = False

from src.classes import detect_mode
from src.logger import get_logger
from src.network_info import MobileScoreURLDiscovery
from src.funcs import load_ui_text
logger = get_logger(__name__)

# UIの型チェック用
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from src.ui_jp import UIText


class MainWindowUI(QMainWindow):
    """メインウィンドウのUIレイアウトを担当するクラス"""

    def __init__(self, config):
        super().__init__()
        self.config = config

        # UIテキストをロード
        self.ui: UIText = load_ui_text(self.config)

        # UIコンポーネントの参照（サブクラスから使用可能）
        self.obs_status_label = None
        self.mode_label = None
        self.uptime_label = None
        self.play_count_label = None
        self.vf_label = None
        self.last_song_label = None
        self.save_image_button = None
        self._mobile_url_discovery = MobileScoreURLDiscovery()

    def init_ui(self):
        """UI初期化"""
        account = getattr(getattr(self, "accounts", None), "active", None)
        self.setWindowTitle(self.ui.window.main_title + (f" — {account.name}" if account else ""))
        self.create_menu_bar()

        # 中央ウィジェット
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout()
        central_widget.setLayout(main_layout)
        if account is not None:
            label = QLabel(account.name)
            label.setTextFormat(Qt.PlainText)
            label.setStyleSheet(f"color: {account.color}; font-weight: bold;")
            main_layout.addWidget(label)

        # OBS接続状態グループ
        obs_group = QGroupBox(self.ui.obs.connection_state)
        obs_layout = QHBoxLayout()
        self.obs_status_label = QLabel(self.ui.obs.not_connected)
        self.obs_status_label.setStyleSheet("color: red; font-weight: bold;")
        obs_layout.addWidget(self.obs_status_label)
        obs_group.setLayout(obs_layout)
        main_layout.addWidget(obs_group)

        # 状態情報グループ
        status_group = QGroupBox(self.ui.main.other_info)
        status_layout = QGridLayout()

        status_layout.addWidget(QLabel(self.ui.main.current_mode), 0, 0)
        self.mode_label = QLabel(self.ui.mode.init)
        status_layout.addWidget(self.mode_label, 0, 1)

        status_layout.addWidget(QLabel(self.ui.main.ontime), 1, 0)
        self.uptime_label = QLabel("00:00:00")
        status_layout.addWidget(self.uptime_label, 1, 1)

        status_layout.addWidget(QLabel(self.ui.main.play_count), 2, 0)
        self.play_count_label = QLabel("0")
        status_layout.addWidget(self.play_count_label, 2, 1)

        status_layout.addWidget(QLabel(self.ui.main.total_vf), 3, 0)
        self.vf_label = QLabel("0")
        status_layout.addWidget(self.vf_label, 3, 1)

        status_layout.addWidget(QLabel(self.ui.main.last_saved_song), 4, 0)
        self.last_song_label = QLabel("---")
        self.last_song_label.setWordWrap(True)
        status_layout.addWidget(self.last_song_label, 4, 1)

        status_layout.addWidget(QLabel(self.ui.main.mobile_score_url), 5, 0)
        self.mobile_score_url_label = QLabel()
        self.mobile_score_url_label.setWordWrap(True)
        self.mobile_score_url_label.setTextFormat(Qt.RichText)
        self.mobile_score_url_label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.mobile_score_url_label.setOpenExternalLinks(True)
        status_layout.addWidget(self.mobile_score_url_label, 5, 1)
        self.update_mobile_score_url()

        status_group.setLayout(status_layout)
        main_layout.addWidget(status_group)

        # 画像保存ボタン
        save_button_layout = QHBoxLayout()
        self.save_image_button = QPushButton(self.ui.main.save_image)
        self.save_image_button.clicked.connect(self.save_image)
        save_button_layout.addWidget(self.save_image_button)
        main_layout.addLayout(save_button_layout)

        main_layout.addStretch()

        # ステータスバー
        self.statusBar().showMessage(self.ui.main.status_ready)
        self.restore_window_geometry()

    def create_menu_bar(self):
        """メニューバー作成"""
        menubar = self.menuBar()

        # ファイルメニュー
        file_menu = menubar.addMenu(self.ui.menu.file)

        config_action = QAction(self.ui.menu.base_config, self)
        config_action.triggered.connect(self.open_config_dialog)
        file_menu.addAction(config_action)

        obs_action = QAction(self.ui.menu.obs_config, self)
        obs_action.triggered.connect(self.open_obs_dialog)
        file_menu.addAction(obs_action)

        discord_action = QAction(self.ui.menu.discord_config, self)
        discord_action.triggered.connect(self.open_discord_config_dialog)
        file_menu.addAction(discord_action)

        file_menu.addSeparator()

        save_image_action = QAction(self.ui.menu.save_image, self)
        save_image_action.setShortcut("F6")
        save_image_action.triggered.connect(self.save_image)
        file_menu.addAction(save_image_action)

        file_menu.addSeparator()

        exit_action = QAction(self.ui.menu.exit, self)
        exit_action.setShortcut("Ctrl+Q")
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        file_menu.addSeparator()

        check_update_action = QAction(self.ui.menu.check_update, self)
        check_update_action.triggered.connect(self.check_update)
        file_menu.addAction(check_update_action)

        # ツールメニュー
        tool_menu = menubar.addMenu(self.ui.menu.tool)
        score_viewer_action = QAction(self.ui.menu.score_viewer, self)
        score_viewer_action.triggered.connect(self.open_score_viewer)
        tool_menu.addAction(score_viewer_action)

        catalog_action = tool_menu.addAction(self.ui.menu.html_catalog)
        catalog_action.triggered.connect(self.open_html_catalog)
        csv_action = tool_menu.addAction(self.ui.menu.import_score_csv)
        csv_action.triggered.connect(self.import_score_csv)
        self.overlay_action = tool_menu.addAction(self.ui.menu.game_overlay)
        self.overlay_action.setCheckable(True)
        self.overlay_action.setChecked(self.config.game_overlay_enabled)
        self.overlay_action.setEnabled(self.game_overlay.user32 is not None)
        self.overlay_action.triggered.connect(self.set_game_overlay_enabled)

        if getattr(self, "accounts", None) is not None:
            self.account_menu = menubar.addMenu("アカウント" if self.config.language == "ja" else "Account")
            self.refresh_account_menu()

        # 言語メニュー
        language_menu = menubar.addMenu(self.ui.menu.language)

        language_group = QActionGroup(self)
        language_group.setExclusive(True)

        action_ja = QAction(self.ui.menu.japanese, self)
        action_ja.setCheckable(True)
        action_ja.setChecked(self.config.language == 'ja')
        action_ja.triggered.connect(lambda: self.change_language('ja'))
        language_group.addAction(action_ja)
        language_menu.addAction(action_ja)

        action_en = QAction(self.ui.menu.english, self)
        action_en.setCheckable(True)
        action_en.setChecked(self.config.language == 'en')
        action_en.triggered.connect(lambda: self.change_language('en'))
        language_group.addAction(action_en)
        language_menu.addAction(action_en)

        # This is the game's locale, not the application's UI language.
        # Session only: do not inherit confirmation from an old installation.
        language_menu.addSeparator()
        self.select_japanese = QAction(
            "ゲーム画面は日本語（Spout・今回のみ）" if self.config.language == "ja"
            else "Game is in Japanese (Spout, this session)", self)
        self.select_japanese.setCheckable(True)
        self.select_japanese.setEnabled(self.config.capture_method == "spout")
        language_menu.addAction(self.select_japanese)

        # ヘルプメニュー
        help_menu = menubar.addMenu(self.ui.menu.help)

        about_action = QAction(self.ui.menu.about, self)
        about_action.triggered.connect(self.show_about)
        help_menu.addAction(about_action)

    def refresh_account_menu(self):
        self.account_menu.clear()
        for profile in self.accounts.profiles.values():
            action = QAction(profile.name.replace("&", "&&"), self.account_menu)
            action.setCheckable(True)
            action.setChecked(profile.id == self.accounts.active_id)
            action.triggered.connect(lambda _checked=False, account_id=profile.id: self.switch_account(account_id))
            self.account_menu.addAction(action)
        self.account_menu.addSeparator()
        action = self.account_menu.addAction(
            "アカウント管理…" if self.config.language == "ja" else "Manage accounts…")
        action.triggered.connect(self.open_account_dialog)

    def restore_window_geometry(self):
        """ウィンドウ位置とサイズを復元"""
        minimum = self.minimumSizeHint().expandedTo(QSize(400, 320))
        self.setMinimumSize(minimum)
        if self.config.main_window_geometry:
            import base64
            from PySide6.QtCore import QByteArray
            geometry_bytes = base64.b64decode(self.config.main_window_geometry)
            geometry = QByteArray(geometry_bytes)
            self.restoreGeometry(geometry)
        else:
            self.setGeometry(100, 100, minimum.width(), minimum.height())

    def save_window_geometry(self):
        """ジオメトリを保存"""
        import base64
        geometry = self.saveGeometry()
        geometry_str = base64.b64encode(geometry.data()).decode('ascii')
        self.config.main_window_geometry = geometry_str
        return self.config.save_config()

    def setup_global_hotkeys(self):
        """グローバルホットキーの設定"""
        if KEYBOARD_AVAILABLE:
            try:
                keyboard.add_hotkey('f6', self.save_image, suppress=False)
                logger.info("グローバルホットキー (F6) を登録しました")
            except Exception as e:
                logger.error(f"グローバルホットキー登録エラー: {e}")

    def remove_global_hotkeys(self):
        """グローバルホットキーの解除"""
        if KEYBOARD_AVAILABLE:
            try:
                keyboard.remove_hotkey('f6')
            except Exception as e:
                logger.error(f"グローバルホットキー解除エラー: {e}")

    def update_mobile_score_url(self):
        discovery = self._mobile_url_discovery
        if discovery is None:
            return
        label = self.mobile_score_url_label
        if not self.config.mobile_score_server_enabled:
            discovery.disable()
            text = self.ui.main.mobile_score_url_disabled
        else:
            server = self.result_database.mobile_http_server
            if server is None or server.httpd is None:
                discovery.disable()
                text = self.ui.main.mobile_score_url_stopped
            else:
                host, port = server.httpd.server_address
                url = discovery.url(port, self.config.mobile_score_server_interface, host)
                text = f'<a href="{url}">{url}</a>' if url else self.ui.main.mobile_score_url_unavailable
        if label.text() != text:
            label.setText(text)

    def update_display(self):
        """表示更新（サブクラスから呼ばれる）"""
        try:
            now = time.time()
            if hasattr(self, "play_time_seconds") and hasattr(self, "_last_playtime_tick"):
                if self.current_mode == detect_mode.play:
                    self.play_time_seconds += max(0.0, now - self._last_playtime_tick)
                self._last_playtime_tick = now

            # OBS接続状態
            status_msg, is_connected = self.obs_manager.get_status()
            self.obs_status_label.setText(status_msg)
            if is_connected:
                self.obs_status_label.setStyleSheet("color: green; font-weight: bold;")
            else:
                self.obs_status_label.setStyleSheet("color: red; font-weight: bold;")

            self.update_mobile_score_url()

            # モード表示
            mode_names = {
                detect_mode.init:   self.ui.mode.init,
                detect_mode.select: self.ui.mode.select,
                detect_mode.detect: self.ui.mode.detect,
                detect_mode.play:   self.ui.mode.play,
                detect_mode.result: self.ui.mode.result,
                detect_mode.result_exscore: self.ui.mode.result,
            }
            self.mode_label.setText(mode_names.get(self.current_mode, "?"))

            # 起動時間
            elapsed = int(time.time() - self.start_time)
            h = elapsed // 3600
            m = (elapsed % 3600) // 60
            s = elapsed % 60
            self.uptime_label.setText(f"{h:02d}:{m:02d}:{s:02d}")

            # プレイ数・VF
            self.play_count_label.setText(str(self.play_count))
            self.vf_label.setText(f"{self.result_database.get_total_vf() / 1000:.3f}")

            # 最後に保存した曲
            self.last_song_label.setText(self.last_saved_song)

            if hasattr(self, "broadcast_session_stats_data"):
                self.broadcast_session_stats_data()

        except Exception:
            import traceback
            logger.debug(traceback.format_exc())

    def on_obs_connection_changed(self, is_connected: bool, message: str):
        """OBS接続状態変化時のハンドラ"""
        self.obs_status_label.setText(message)
        if is_connected:
            self.obs_status_label.setStyleSheet("color: green; font-weight: bold;")
        else:
            self.obs_status_label.setStyleSheet("color: red; font-weight: bold;")

    def change_language(self, language: str):
        """言語を変更してアプリケーションを再起動"""
        if language == self.config.language:
            return
        self.config.language = language
        self.config.save_config()
        if language == 'en':
            QMessageBox.information(
                self,
                "Language Changed",
                "The new language will be applied when you restart the application."
            )
        else:
            QMessageBox.information(
                self,
                "言語設定変更",
                "言語設定を変更しました。\n次回起動時に反映されます。"
            )

    # ── サブクラスで実装 ────────────────────────────────────────────────────

    def open_config_dialog(self):
        raise NotImplementedError

    def open_obs_dialog(self):
        raise NotImplementedError

    def open_discord_config_dialog(self):
        raise NotImplementedError

    def show_about(self):
        raise NotImplementedError

    def save_image(self):
        raise NotImplementedError

    def open_score_viewer(self):
        raise NotImplementedError

    def check_update(self):
        """GitHub releaseを手動確認する。"""
        try:
            from src.update import GitHubUpdater

            try:
                with open('version.txt', 'r') as f:
                    current_version = f.readline().strip()
            except Exception:
                current_version = "0.0.0"

            if current_version.startswith('v.'):
                current_version = current_version[2:]
            else:
                current_version = current_version.lstrip('v')

            updater = GitHubUpdater(
                github_author='dj-kata',
                github_repo='sdvx_helper',
                zipfile_basename='sdvx_helper',
                current_version=current_version,
                main_exe_name='sdvx_helper.exe',
                include_prerelease_updates=self.config.include_prerelease_updates,
            )
            if updater.check_and_update(show_no_update_message=True):
                self.close()
        except SystemExit:
            raise
        except Exception as e:
            logger.error(f"手動アップデート確認エラー: {e}")
            QMessageBox.critical(
                self,
                self.ui.message.error_title,
                f"アップデート確認エラー: {e}",
            )
