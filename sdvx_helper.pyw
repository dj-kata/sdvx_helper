"""
SDVX Helper - メインプログラム
OBS連携による自動リザルト保存アプリケーション
"""

import sys
from src import account_restart

if __name__ == "__main__":
    account_restart.trace("entry")
    _resume_digest = account_restart.dispatch(sys.argv[1:])
    if _resume_digest:
        _resume_ticket = sys.argv[2]
        del sys.argv[1:]

import base64
import datetime
from copy import deepcopy
import io
import traceback
from time import monotonic, time_ns
import os
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from PySide6.QtCore import QTimer, Qt, Signal, Slot

try:
    import keyboard
    KEYBOARD_AVAILABLE = True
except ImportError:
    KEYBOARD_AVAILABLE = False

from src.capture_identity import capture_input_key
from src.chart_detect_diagnostics import ChartDetectDiagnostics
from src.config import Config, DEVELOPER_API_CONFIG_KEYS
from src.accounts import Accounts, AccountError, DEFAULT_ID
from src.account_runtime import can_change_account, check_target, clear_active_outputs, account_summary_images
from src.account_dialog import AccountDialog, confirm_restart
from src.classes import detect_mode, clear_lamp
from src.funcs import calc_chart_id, get_title_with_chart, escape_for_filename
from src.obs_websocket_manager import OBSWebSocketManager
from src.songinfo import MasterUnavailable, SongDatabase, update_musiclist_from_remote
from src.screen_reader import ScreenReader
from src.result import OneResult
from src.result_database import BatchRecoveryError, ResultDatabase
from src.define import DETECT_CAPTURE_DELAY
from src.logger import get_logger

from src.config_dialog import ConfigDialog
from src.score_viewer import ScoreViewer, PortalDeleteJob
from src.obs_dialog import OBSControlDialog
from src.discord_dialog import DiscordConfigDialog
from src.discord_webhook import (
    matching_discord_rules,
    matching_unrecognized_discord_rules,
    post_result_to_discord,
    post_unrecognized_result_to_discord,
)
from src.unknown_jacket_webhook import post_unknown_result_jacket
from src.main_window import MainWindowUI
from src.game_overlay import GameOverlay
from src.html_catalog import HtmlCatalog
from src.official_csv_import import read_score_csv
from src.rival_data import RivalManager
from src.portal_cleanup import cleanup_legacy_portal_file
from src.portal_manager import PortalManager
from src.portal_exit import PortalExitOutcome, run_exit_portal_upload, exit_warning
from src.summary_generator import (
    capture_summary_item_from_screen,
    generate_summary,
    generate_summary_from_items,
)
from src.result_image import expand_result_info_area, prepare_result_image

logger = get_logger('sdvx_helper')

try:
    with open('version.txt', 'r') as f:
        tmp = f.readline().strip()
        SWVER = tmp[2:] if tmp.startswith('v.') else tmp.lstrip('v')
except Exception:
    SWVER = "0.0.0"


def check_auto_update():
    """起動前にGitHub releaseを確認し、更新があればupdaterを実行する。"""
    try:
        from src.update import GitHubUpdater

        updater = GitHubUpdater(
            github_author='dj-kata',
            github_repo='sdvx_helper',
            zipfile_basename='sdvx_helper',
            current_version=SWVER,
            main_exe_name='sdvx_helper.exe',
            include_prerelease_updates=Config().include_prerelease_updates,
        )
        return updater.check_and_update()
    except Exception:
        logger.error(f"自動アップデート確認エラー:\n{traceback.format_exc()}")
        return False


class MainWindow(MainWindowUI):
    """メインウィンドウクラス - 制御ロジックを担当"""

    musiclist_update_finished = Signal(object)
    select_score_register_requested = Signal()
    save_image_requested = Signal()

    def __init__(self, accounts=None):
        self.accounts = accounts if accounts is not None else Accounts()
        self._account_closing = False
        self._account_unfinished = False
        # Failed writes survive capture resets and later plays. Only the
        # successful settlement of that same result may remove its marker.
        self._account_pending_result_keys = set()
        self._account_config_dialog = None
        self._account_pending_registry = None
        self._restart = None
        self._account_paths = self.accounts.paths()
        self.config = Config(account_paths=self._account_paths)
        # Existing legacy startup still performs its historical migration.
        # An account-aware session must reject corrupt DBs rather than fall back.
        if self.accounts.path.exists():
            check_target(self._account_paths)
        super().__init__(self.config)

        self.song_database = SongDatabase()
        self.result_database = ResultDatabase(config=self.config, account_paths=self._account_paths,
                                              start_services=False, song_database=self.song_database)
        if self.accounts.path.exists():
            clear_active_outputs(self.accounts.root)
        account_restart.trace("stores-open")
        self.result_database.start_services()
        self.screen_reader = ScreenReader(
            song_db=self.song_database,
            orientation=self._parse_orientation(self.config.screen_orientation_override),
        )

        # OBS接続マネージャー
        self.obs_manager = OBSWebSocketManager()
        self.obs_manager.set_config(self.config)
        # QueuedConnection を明示: OBSMonitorThread（バックグラウンド）からの emit が
        # DirectConnection になってバックグラウンドスレッドで UI 操作されないよう保証する
        self.obs_manager.connection_changed.connect(
            self.on_obs_connection_changed, Qt.QueuedConnection
        )

        # Portal連携マネージャー
        self.portal_manager = PortalManager(token=self.config.portal_token,
                                           history_path=self.config.portal_history)
        self.portal_manager.load_cache()   # 前回キャッシュを即時反映
        self.result_database.portal_manager = self.portal_manager # ResultDatabaseにPortalManagerを連携
        self.result_database.broadcast_vf_data()   # マスタ反映後のデータを配信
        self.result_database.broadcast_stats_data()
        if self.config.portal_token:
            QTimer.singleShot(3000, self._portal_fetch_musiclist)

        self.musiclist_update_finished.connect(
            self._on_musiclist_update_finished, Qt.QueuedConnection
        )
        self.select_score_register_requested.connect(
            self.register_select_score_from_hotkey, Qt.QueuedConnection
        )
        self.save_image_requested.connect(self.save_image, Qt.QueuedConnection)
        QTimer.singleShot(100, self._update_musiclist_async)

        # ライバルマネージャー（Portal取得も同時に行う）
        self.rival_manager = RivalManager(
            parent=self, db_path=self._account_paths.rival_db,
            legacy_cache_path=RivalManager.CACHE_PATH if self.config.store_id == DEFAULT_ID else None,
        )
        self.rival_manager.storage_recovery_failed.connect(
            self._on_rival_storage_recovery_failed, Qt.QueuedConnection,
        )
        self.result_database.rival_manager = self.rival_manager
        self.rival_manager.load_cache(
            self.config.rivals,
            include_portal=bool(self.config.portal_token),
            portal_epoch=self.config.portal_rival_epoch,
        )
        def fetch_startup_rivals():
            if not self._account_closing:
                self.rival_manager.start_fetch(
                    self.config.rivals,
                    portal_fetch_fn=self.portal_manager.get_rivals if self.portal_manager.token else None)
        QTimer.singleShot(2000, fetch_startup_rivals)

        # アプリケーション状態
        self.current_mode: detect_mode = detect_mode.init
        self._developer_play_reader = None
        self._developer_play_diagnostics = None
        self._developer_api_state = None
        self._developer_api_server = None
        self._developer_api_timer = None
        self._developer_api_port = None
        self._developer_api_closing = False
        self._start_time: int = int(datetime.datetime.now().timestamp())
        self.result_database.mobile_receipt_start_time = self.start_time_with_offset
        self.play_count: int = 0
        self.play_time_seconds: float = 0.0
        self._last_playtime_tick: float = datetime.datetime.now().timestamp()
        self.startup_total_vf: int = self.result_database.get_total_vf()
        self.last_saved_song: str = "---"
        self.score_viewer = None
        self._portal_delete_job = PortalDeleteJob(self)

        # 状態変数
        self.detect_enter_time: float = 0.0   # detect状態に入った時刻
        self.detect_read_done: bool = False    # detect読み取り済みフラグ
        self._chart_detect_diagnostics = ChartDetectDiagnostics.from_environment()
        self.current_title: str | None = None  # detect/selectで確定した曲タイトル
        self.current_diff = None               # detect/selectで確定した難易度
        self._last_select_cursong_key = None   # 選曲画面から最後に履歴表示へ配信した譜面
        self._result_capture_input_key = capture_input_key(self.config)
        self._last_handled_result_key: tuple | None = None
        self._result_spout_generation = None
        self._reset_result_capture()
        self._result_summary_items = []        # 保存有無に関係なく当日summaryへ使う切り出しパーツ
        self._text_summary_results = []        # テキスト版summary用の当日リザルト
        self._portal_pending_results = self.portal_manager.pending_results

        self.rival_manager.rivals_loaded.connect(
            self._on_rival_data_changed, Qt.QueuedConnection
        )

        # 起動時プレイ数を集計
        self._count_today_plays()
        QTimer.singleShot(100, lambda: self.result_database.broadcast_today_results_data(
            self.start_time_with_offset
        ) if not self._account_closing else None)
        QTimer.singleShot(100, lambda: self.broadcast_session_stats_data() if not self._account_closing else None)
        QTimer.singleShot(100, lambda: self._load_recent_result_images_for_summary() if not self._account_closing else None)

        # UI初期化
        self.game_overlay = GameOverlay(self)
        self.html_catalog = None
        self.init_ui()
        self.game_overlay.set_enabled(self.config.game_overlay_enabled)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self.config.keep_on_top)

        # OBS接続
        self.obs_manager.connect()

        # 起動直後のOBS設定警告
        QTimer.singleShot(1000, lambda: self._check_obs_configuration() if not self._account_closing else None)

        # OBSトリガー: アプリ起動時
        self._execute_obs_triggers('app_start')

        account_restart.trace("services")
        self._sync_developer_api()

        # メインループ (100ms)
        self.main_timer = QTimer()
        self.main_timer.timeout.connect(self.main_loop)
        self.main_timer.start(100)

        # 表示更新 (500ms)
        self.display_timer = QTimer()
        self.display_timer.timeout.connect(self.update_display)
        self.display_timer.start(500)

        # グローバルホットキー
        self.setup_global_hotkeys()

        logger.info("アプリケーション起動完了")

    # ── プロパティ ────────────────────────────────────────────────────────────

    @property
    def start_time(self) -> int:
        return self._start_time

    @property
    def start_time_with_offset(self) -> int:
        return self._start_time - self.config.autoload_offset * 3600

    def get_session_stats_data(self) -> dict:
        """left_extra.html 用の起動後ステータスを返す。"""
        current_vf = self.result_database.get_total_vf()
        return {
            'plays': self.play_count,
            'uptime_seconds': max(0, int(datetime.datetime.now().timestamp() - self.start_time)),
            'playtime_seconds': max(0, int(self.play_time_seconds)),
            'vf': current_vf,
            'vf_start': self.startup_total_vf,
            'vf_delta': current_vf - self.startup_total_vf,
        }

    def broadcast_session_stats_data(self):
        self.result_database.broadcast_session_stats_data(self.get_session_stats_data())

    def _on_rival_data_changed(self):
        """ライバル設定・取得結果の変更を現在曲HTMLへ反映する。"""
        if self.current_title and self.current_diff is not None:
            self.result_database.broadcast_cursong_data(
                self.current_title,
                self.current_diff,
            )

    # ── ユーティリティ ────────────────────────────────────────────────────────

    @staticmethod
    def _parse_orientation(value: str | None):
        """設定文字列を screen_orientation Enum に変換"""
        from src.classes import screen_orientation
        _MAP = {
            'top_up':    screen_orientation.top_up,
            'top_right': screen_orientation.top_right,
            'top_left':  screen_orientation.top_left,
        }
        return _MAP.get(value)

    def _count_today_plays(self):
        """起動時にオフセット範囲内のresultリザルト数をカウント"""
        self.play_count = sum(
            1 for r in self.result_database.results
            if detect_mode.is_result(r.detect_mode)
            and r.timestamp >= self.start_time_with_offset
        )

    def _refresh_autoload_offset_dependent_state(self):
        """自動読み込みオフセット変更後に派生表示を再計算・再配信する。"""
        self._count_today_plays()
        self.result_database.mobile_receipt_start_time = self.start_time_with_offset
        self.result_database.broadcast_today_results_data(self.start_time_with_offset)
        self.broadcast_session_stats_data()
        logger.info(
            "自動読み込みオフセット反映: "
            f"offset={self.config.autoload_offset}, "
            f"start={datetime.datetime.fromtimestamp(self.start_time_with_offset)}"
        )

    def _load_recent_result_images_for_summary(self):
        """起動時に保存済みリザルト画像からsummary用パーツを復元する。"""
        try:
            if not self.config.autosave_image:
                summary_results = self.result_database.get_today_results(
                    self.start_time_with_offset
                )
                if getattr(self.config, 'summary_updated_results_only', False):
                    summary_results = [
                        r for r in summary_results
                        if self._is_result_updated(
                            r,
                            r.bestscore,
                            r.bestexscore,
                            None,
                        )
                    ]
                generate_summary(
                    summary_results,
                    bg_alpha=getattr(self.config, 'summary_bg_alpha', 200),
                    min_rows=getattr(self.config, 'summary_min_rows', 15),
                )
                logger.info(f"起動時summary再生成: テキスト版 {len(summary_results)}件")
                return

            image_dir = Path(self.config.image_save_path)
            start_time = self.start_time_with_offset
            loaded = 0
            skipped_non_result = 0
            skipped_no_update = 0
            items = []
            candidates = []

            if self.accounts.path.exists():
                # The score store, not the common image directory, authorizes
                # summary restoration; shared accounts may use distinct folders.
                candidates = account_summary_images(self.result_database.results, start_time)
            elif image_dir.exists():
                candidates = sorted(
                    (
                        p for ext in ("*.png", "*.jpg", "*.jpeg")
                        for p in image_dir.glob(ext)
                        if p.is_file() and int(p.stat().st_mtime) >= start_time
                    ),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )

            from PIL import Image

            # Saved-image OCR is not a live capture. Keep the live frame,
            # orientation, failure counts and diagnostics untouched.
            saved_reader = ScreenReader(self.song_database)
            for path in candidates:
                try:
                    with Image.open(path) as img:
                        saved_reader.update_screen(expand_result_info_area(img))
                        if not saved_reader.detect_screen().is_result_screen():
                            skipped_non_result += 1
                            continue

                        mtime = int(path.stat().st_mtime)
                        data = saved_reader.read_from_result()
                        if not self._should_include_saved_summary_image(data, mtime):
                            skipped_no_update += 1
                            continue

                        screen = saved_reader.corrected_screen
                        if screen is None:
                            continue
                        item = capture_summary_item_from_screen(screen, mtime)
                        if item is not None:
                            items.append(item)
                            loaded += 1
                except Exception:
                    logger.debug(f"起動時summary画像読み込みスキップ: {path}\n{traceback.format_exc()}")

            self._result_summary_items = sorted(
                items,
                key=lambda item: item.timestamp,
                reverse=True,
            )
            generate_summary_from_items(
                self._result_summary_items,
                bg_alpha=getattr(self.config, 'summary_bg_alpha', 200),
                min_rows=getattr(self.config, 'summary_min_rows', 15),
            )
            logger.info(
                "起動時summary再生成: "
                f"{loaded}件 読み込み / 非リザルト {skipped_non_result}件 / "
                f"更新なし {skipped_no_update}件"
            )
        except Exception:
            logger.error(f"起動時summary復元エラー:\n{traceback.format_exc()}")

    # ── OBS関連 ──────────────────────────────────────────────────────────────

    def _check_obs_configuration(self):
        """OBS設定の問題があればダイアログを表示"""
        if self.obs_manager.is_direct_capture() or not self.obs_manager.uses_obs_websocket():
            return
        status = self.obs_manager.get_detailed_status()
        warnings = []
        if not status['is_connected']:
            warnings.append("• OBS WebSocketに接続できていません")
        if not self.obs_manager.is_direct_capture() and not status['is_source_configured']:
            warnings.append("• 監視対象ソースが設定されていません")
        if warnings:
            msg = "OBS設定に問題があります:\n\n" + "\n".join(warnings)
            msg += "\n\nOBSが起動していることと本アプリの設定を確認してください。"
            msg += "\n(メニュー: ファイル → OBS制御設定)"
            mb = QMessageBox(self)
            mb.setIcon(QMessageBox.Warning)
            mb.setWindowTitle("OBS設定の警告")
            mb.setText(msg)
            mb.exec()

    def _execute_obs_triggers(self, trigger: str):
        """指定トリガーのOBS制御を実行"""
        if trigger == 'app_end':
            logger.info(
                "OBSトリガー開始(app_end): "
                f"capture_method={getattr(self.config, 'capture_method', None)}, "
                f"obs_control_enabled={getattr(self.config, 'obs_control_enabled', None)}, "
                f"uses_obs_websocket={self.obs_manager.uses_obs_websocket()}, "
                f"is_connected={self.obs_manager.is_connected}, "
                f"settings_count={len(getattr(self.config, 'obs_control_settings', []) or [])}"
            )
        if not self.obs_manager.uses_obs_websocket():
            log_func = logger.info if trigger == 'app_end' else logger.debug
            log_func(f"OBSトリガースキップ({trigger}): OBS WebSocket未使用")
            return
        try:
            all_settings = getattr(self.config, 'obs_control_settings', []) or []
            settings = [setting for setting in all_settings if setting.get("timing") == trigger]
            if not settings:
                log_func = logger.info if trigger == 'app_end' else logger.debug
                timings = [s.get("timing") for s in all_settings]
                log_func(f"OBSトリガー設定なし: {trigger}, configured_timings={timings}")
                return
            if trigger == 'app_end' and not self.obs_manager.is_connected:
                logger.info("OBSトリガー(app_end): OBS未接続のため再接続を試行")
                self.obs_manager.connect()
            if not self.obs_manager.is_connected:
                logger.warning(f"OBSトリガースキップ({trigger}): OBS未接続")
                return
            logger.info(f"OBSトリガー実行: {trigger} ({len(settings)}件)")
            for setting in settings:
                try:
                    action = setting.get("action")
                    logger.debug(f"OBSトリガー設定: trigger={trigger}, setting={setting}")
                    if action == "switch_scene":
                        target = setting.get("scene")
                        if target:
                            ok = self.obs_manager.change_scene(target)
                            logger.info(f"OBSシーン切替: target={target}, ok={bool(ok)}")
                    elif action in ("show_source", "hide_source"):
                        scene = setting.get("scene")
                        source = setting.get("source")
                        if scene and source:
                            found = self.obs_manager.search_itemid(scene, source)
                            if not found:
                                logger.warning(
                                    f"OBSソース表示制御スキップ: action={action}, scene={scene}, source={source}, シーン/ソース取得失敗"
                                )
                                continue
                            mod_scene, item_id = found
                            if item_id:
                                if action == "show_source":
                                    ok = self.obs_manager.enable_source(mod_scene, item_id)
                                else:
                                    ok = self.obs_manager.disable_source(mod_scene, item_id)
                                logger.info(
                                    f"OBSソース表示制御: action={action}, scene={mod_scene}, "
                                    f"source={source}, item_id={item_id}, ok={bool(ok)}"
                                )
                            else:
                                logger.warning(
                                    f"OBSソース表示制御スキップ: action={action}, scene={scene}, source={source}, item_idなし"
                                )
                    elif action == "autosave_source":
                        scene = setting.get("scene")
                        source = setting.get("source")
                        if scene and source:
                            image_format = getattr(self.config, 'image_save_format', 'png')
                            if image_format not in ('png', 'jpg'):
                                image_format = 'png'
                            fname = (
                                escape_for_filename(os.path.splitext(source)[0])
                                + f"_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.{image_format}"
                            )
                            dst = Path(self.config.image_save_path).resolve() / fname
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            ok = self.obs_manager.save_screenshot_dst(
                                source,
                                str(dst),
                                disable_wh=True,
                                image_format=image_format,
                            )
                            if ok:
                                logger.info(f"OBSソースキャプチャ保存: {source} -> {dst}")
                            else:
                                logger.warning(
                                    f"OBSソースキャプチャ保存失敗: scene={scene}, source={source}, dst={dst}"
                                )
                        else:
                            logger.warning(f"OBSソースキャプチャ保存スキップ: scene/source未設定 {setting}")
                    else:
                        logger.warning(f"未知のOBSトリガーアクション: {setting}")
                except Exception:
                    logger.error(f"トリガー実行エラー ({trigger}):\n{traceback.format_exc()}")
        except Exception:
            logger.error(f"トリガー実行エラー ({trigger}):\n{traceback.format_exc()}")

    def _write_obs_text(self, text: str):
        """OBSテキストソースに楽曲情報を書き込む"""
        source = self.config.obs_text_source_name
        if source and self.obs_manager.is_connected and self.obs_manager.uses_obs_websocket():
            self.obs_manager.change_text(source, text)

    # ── グローバルホットキー ────────────────────────────────────────────────

    def setup_global_hotkeys(self):
        """グローバルホットキーの設定"""
        if not KEYBOARD_AVAILABLE:
            logger.warning("keyboardライブラリが利用できません。グローバルホットキーは無効です。")
            return
        try:
            keyboard.add_hotkey('f6', lambda: self.save_image_requested.emit(), suppress=False)
            keyboard.add_hotkey(
                'f7',
                lambda: self.select_score_register_requested.emit(),
                suppress=False,
            )
            logger.info("グローバルホットキー (F6/F7) を登録しました")
        except Exception as e:
            logger.error(f"グローバルホットキー登録エラー: {e}")
            logger.warning("グローバルホットキーの登録に失敗しました。管理者権限で実行してください。")

    def remove_global_hotkeys(self):
        """グローバルホットキーの解除"""
        if not KEYBOARD_AVAILABLE:
            return
        for key in ('f6', 'f7'):
            try:
                keyboard.remove_hotkey(key)
            except Exception as e:
                logger.error(f"グローバルホットキー解除エラー ({key}): {e}")

    @Slot()
    def register_select_score_from_hotkey(self):
        """F7: 選曲画面から現在曲の自己ベストを登録する。"""
        if self.__dict__.get("_account_closing", False):
            return
        if getattr(getattr(self, "result_database", None), "storage_is_unsafe", False) is True:
            self.statusBar().showMessage(
                "DBの復旧に失敗しました。再起動してください。 / Database recovery failed; restart the app.", 0)
            return
        if self.current_mode != detect_mode.select:
            logger.info(f"F7選曲登録スキップ: 選曲画面ではありません mode={self.current_mode}")
            self.statusBar().showMessage("選曲画面ではないのでスキップします", 3000)
            return

        try:
            if "select_japanese" in self.__dict__ and self.__dict__.get("_select_frame_source") != (
                    capture_input_key(self.config), self.select_japanese.isChecked()):
                self.statusBar().showMessage("選曲画面の再取得を待ってください", 3000)
                return
            data = self.screen_reader.read_from_select()
            if self.screen_reader.select_held:
                self._hold_select(data)
                message = ("選曲判定を保留中です。曲名を手動選択して追加してください"
                           if data else "選曲判定を保留中です。スコアを再取得してください")
                self.statusBar().showMessage(message, 3000)
                return

            if not data:
                logger.info("F7選曲登録スキップ: 選曲画面の読み取りに失敗")
                self.statusBar().showMessage("選曲画面の読み取りに失敗しました", 3000)
                return

            title = data.get('title')
            diff = data.get('difficulty')
            lamp = data.get('lamp')
            score = data.get('score')
            exscore = data.get('exscore')
            jacket_img = data.get('jacket_img')

            if self.score_viewer is not None and self.score_viewer.isVisible():
                if self.score_viewer.register_current_select_score():
                    self._after_select_score_registered(
                        self.score_viewer.last_registered_select_title or title,
                        self.score_viewer.last_registered_select_diff or diff,
                    )
                return

            if not title or diff is None or score is None:
                logger.info(
                    "F7選曲登録スキップ: 認識不足 "
                    f"title={title!r}, diff={diff}, score={score}, lamp={lamp}"
                )
                self.statusBar().showMessage("曲名・難易度・スコアの認識が不足しています", 3000)
                return
            if lamp is None or lamp == clear_lamp.noplay:
                logger.info(f"F7選曲登録スキップ: ランプ未認識 lamp={lamp}")
                self.statusBar().showMessage("ランプが認識できないためスキップしました", 3000)
                return

            if self._register_select_score(title, diff, score, exscore, lamp, jacket_img):
                self._after_select_score_registered(title, diff)
                self.statusBar().showMessage(
                    f"選曲画面から登録: {get_title_with_chart(title, diff)}",
                    5000,
                )
            else:
                self.statusBar().showMessage("更新がなかったため登録をスキップしました", 3000)
        except BatchRecoveryError as exc:
            self.statusBar().showMessage(str(exc), 0)
        except Exception:
            logger.error(f"F7選曲登録エラー:\n{traceback.format_exc()}")
            self.statusBar().showMessage("選曲画面からの登録でエラーが発生しました", 5000)

    def _register_select_score(
        self,
        title: str,
        diff,
        score: int,
        exscore: int | None,
        lamp: clear_lamp,
        jacket_img=None,
    ) -> bool:
        """選曲画面の認識結果を1件登録する。"""
        info = self.song_database.get_song_info(title)
        level = info.get_level(diff) if info else None
        result = OneResult(
            title=title,
            difficulty=diff,
            lamp=lamp,
            score=score,
            exscore=exscore,
            level=level,
            detect_mode=detect_mode.select,
        )
        added = self.result_database.add(result)
        if not added:
            logger.info(f"F7選曲登録スキップ(更新なし): {result}")
            return False

        chart_id = calc_chart_id(title, diff)
        self.result_database.save_jacket_image(chart_id, jacket_img, source='select')
        logger.info(f"F7選曲登録: {result}")
        return True

    def _after_select_score_registered(self, title: str | None, diff):
        """選曲登録後の表示・配信更新をまとめる。"""
        if not title or diff is None:
            return
        self.current_title = title
        self.current_diff = diff
        if self.score_viewer is not None and self.score_viewer.isVisible():
            self.score_viewer._refresh_song_row(title, diff)
        self.result_database.broadcast_today_results_data(self.start_time_with_offset)
        self.result_database.broadcast_vf_data()
        self.result_database.broadcast_cursong_data(title, diff)
        self.result_database.broadcast_stats_data()

    # ── 設定ダイアログ ────────────────────────────────────────────────────────

    def _portal_fetch_musiclist(self):
        """バックグラウンドで楽曲マスタを取得する"""
        if self.__dict__.get("_account_closing", False):
            return
        import threading
        def _fetch():
            ok = self.portal_manager.get_musiclist()
            if ok:
                logger.info(f'Portal楽曲マスタ取得完了: {len(self.portal_manager.master_db)} 曲')
                # 取得完了後に再配信
                self.result_database.broadcast_vf_data()
                self.result_database.broadcast_stats_data()
            else:
                logger.warning('Portal楽曲マスタ取得失敗')
        threading.Thread(target=_fetch, daemon=True, name="SDVXAccountJob").start()

    def _update_musiclist_async(self):
        """楽曲DB更新フック。v2では旧musiclist.pkl更新を行わない。"""
        if self.__dict__.get("_account_closing", False):
            return
        import threading

        def _fetch():
            candidate = update_musiclist_from_remote(self.song_database)
            account_restart.trace("music-check-finished")
            if candidate is not None and not self._account_closing:
                try:
                    self.musiclist_update_finished.emit(candidate)
                except RuntimeError:
                    logger.info("v4: window already closed")

        threading.Thread(target=_fetch, daemon=True, name="SDVXAccountJob").start()

    @Slot(object)
    def _on_musiclist_update_finished(self, candidate):
        """One GUI-thread swap for both the screen reader and results."""
        if (candidate is None or self._account_closing or self._restart is not None
                or self._account_pending_registry is not None):
            return
        # Approval-only changes can revoke or replace the active slot policy.
        invalidate = self.current_mode == detect_mode.select and any(
            index and index.hybrid and index.hybrid.limits
            for index in (self.song_database._snapshot.shadow, candidate.shadow)
        )
        self.song_database.publish(candidate, "update")
        if invalidate:
            self._select_frame_source = None
            self.screen_reader.select_edit_token = None
            self.screen_reader.select_held = True
            self._hold_select(None)
        self.result_database.broadcast_vf_data()
        self.result_database.broadcast_stats_data()
        logger.info(f"楽曲DB再読み込み完了: {len(self.song_database)} 曲")

    def _rival_storage_blocks_results(self):
        paths = getattr(self, "_account_paths", None)
        rival = getattr(self, "rival_manager", None)
        return (getattr(self.result_database, "rival_storage_blocks_results", False) is True
                or (getattr(rival, "storage_is_unsafe", False) is True
                    and paths is not None and paths.score_db == paths.rival_db))

    def _rival_recovery_message(self):
        jp = self.config.language == "ja"
        if self._rival_storage_blocks_results():
            return ("共有DBのライバル処理の復旧に失敗しました。書込みを停止しました。再起動してください。" if jp else
                    "Shared database rival recovery failed. Result writes stopped; restart the app.")
        return ("ライバルDBの復旧に失敗しました。アカウント切替前に再起動してください。" if jp else
                "Rival database recovery failed. Restart before switching accounts.")

    @Slot()
    def _on_rival_storage_recovery_failed(self):
        self.statusBar().showMessage(self._rival_recovery_message(), 0)

    def _account_busy(self):
        import threading
        if any(t.name in ("SDVXAccountJob", "SDVXSummary", "DiscordWebhookThread",
                          "UnknownJacketWebhookThread", "MissingJacketHashWebhookThread", "DiscordUnknownResultWebhookThread") for t in threading.enumerate()):
            return True
        if (getattr(self.rival_manager, "storage_is_unsafe", False) is True
                or getattr(self.rival_manager, "storage_is_busy", False) is True):
            return True
        rival_worker = getattr(self.rival_manager, "_worker", None)
        if rival_worker is not None and rival_worker.isRunning():
            return True
        dialog = self._account_config_dialog
        if dialog is not None and any(
            w is not None
            for w in (getattr(dialog, n, None) for n in
                      ("_alllog_worker", "_img_worker", "_portal_upload_worker"))
        ):
            return True
        if getattr(getattr(self, "_portal_delete_job", None), "busy", False) is True:
            return True
        if self.score_viewer is not None and (
            self.score_viewer.isVisible() or self.score_viewer._delete_worker is not None
            or getattr(self.score_viewer, "_pending_delete_entry", None) is not None
        ):
            return True
        return False

    def _can_change_account(self):
        if (self.result_database.storage_is_unsafe is True
                or self.result_database.storage_is_busy is True):
            return False
        if not can_change_account(
                self.current_mode,
                unfinished=self._account_unfinished or bool(self.__dict__.get("_account_pending_result_keys")),
                busy=self._account_busy()):
            return False
        # Selection is rechecked after any nested modal event loop. Do not
        # start recognizing a game while tearing down this account.
        if self.obs_manager.is_capture_ready():
            self.obs_manager.screenshot()
            if self.obs_manager.screen is None:
                return self.current_mode == detect_mode.init
            self.screen_reader.update_screen(self.obs_manager.screen)
            return self.screen_reader.detect_screen() == detect_mode.select
        return self.current_mode == detect_mode.init

    def _accept_account_registry(self, candidate):
        if self._account_closing or self._account_pending_registry is not None:
            return
        jp = self.config.language == "ja"
        try:
            if not self._can_change_account():
                if getattr(self.rival_manager, "storage_is_unsafe", False) is True:
                    raise AccountError(self._rival_recovery_message())
                raise AccountError("処理中またはプレー未確定です。" if jp else
                                   "Wait until processing and the current play finish.")
            candidate.validate()
            changed = candidate.active != self.accounts.active
            if changed:
                paths = candidate.paths()
                Config(account_paths=paths)
                check_target(paths, writable=True)
                # Recheck after potentially slow DB preflight and before
                # committing any registry change.
                if not self._can_change_account():
                    raise AccountError("プレー中は切り替えできません。" if jp else "Cannot switch during play.")
                try:
                    restart = account_restart.Restart(candidate)
                except Exception as exc:
                    raise AccountError("自動再起動を準備できません。アプリのファイルを確認してください。" if jp else
                                       "Cannot prepare automatic restart. Check the application files.") from exc
                self._restart = restart
                try:
                    if not self._can_change_account():
                        raise AccountError("処理中です。" if jp else "Another operation is active.")
                    self._account_pending_registry = candidate
                    self.close()
                finally:
                    if not restart.saved:
                        restart.finish(False)
                        self._restart = None
                        self._account_pending_registry = None
                        self.refresh_account_menu()
            else:
                candidate.save()
                self.accounts = candidate
                self.refresh_account_menu()
        except Exception as exc:
            logger.warning("Account operation failed: %s", type(exc).__name__)
            QMessageBox.warning(self, "アカウント" if jp else "Account", str(exc))
            self.refresh_account_menu()

    def open_account_dialog(self):
        jp = self.config.language == "ja"
        if not self._can_change_account():
            if getattr(self.rival_manager, "storage_is_unsafe", False) is True:
                QMessageBox.warning(self, "アカウント" if jp else "Account",
                                    self._rival_recovery_message())
                return
            QMessageBox.warning(self, "アカウント" if jp else "Account",
                                "プレー・データ処理を終了してから操作してください。" if jp else
                                "Finish the play and other data operations first.")
            return
        dialog = AccountDialog(self.accounts, japanese=jp, parent=self)
        if dialog.exec():
            self._accept_account_registry(dialog.accounts)

    def switch_account(self, account_id):
        if account_id == self.accounts.active_id:
            self.refresh_account_menu()
            return
        jp = self.config.language == "ja"
        account_restart.trace("confirm")
        if not confirm_restart(self, self.accounts.profiles[account_id].name, jp):
            account_restart.trace("cancelled")
            self.refresh_account_menu()
            return
        account_restart.trace("approved")
        candidate = self.accounts.copy()
        candidate.select(account_id)
        self._accept_account_registry(candidate)

    def open_config_dialog(self):
        """設定ダイアログを開く"""
        old_dialog = getattr(self, "_account_config_dialog", None)
        if old_dialog is not None and (old_dialog.isVisible() or old_dialog.has_active_workers()):
            old_dialog.raise_()
            old_dialog.activateWindow()
            return
        previous_config = deepcopy(vars(self.config))
        dialog = ConfigDialog(self.config, self.result_database,
                              rival_manager=self.rival_manager,
                              portal_manager=self.portal_manager,
                              parent=self)
        self._account_config_dialog = dialog
        dialog.result_images_import_requested.connect(self._on_result_images_imported)
        dialog.import_finished.connect(self._on_any_data_imported)
        if dialog.exec():
            legacy_applied = self._apply_config_changes(previous_config)
            # トークンが更新された場合は楽曲マスタを再取得
            if legacy_applied and self.config.portal_token and not self.portal_manager.master_db:
                self._portal_fetch_musiclist()
            self.statusBar().showMessage("設定を更新しました", 3000)

    def open_obs_dialog(self):
        """OBS制御設定ダイアログを開く"""
        previous_config = deepcopy(vars(self.config))
        dialog = OBSControlDialog(self.config, self.obs_manager, parent=self)
        if dialog.exec():
            self._apply_config_changes(previous_config)
            self.statusBar().showMessage("OBS制御設定を更新しました", 3000)

    def open_discord_config_dialog(self):
        """Discord連携設定ダイアログを開く"""
        previous_config = deepcopy(vars(self.config))
        dialog = DiscordConfigDialog(self.config, parent=self)
        if dialog.exec():
            self._apply_config_changes(previous_config)
            self.statusBar().showMessage("Discord連携設定を更新しました", 3000)

    def open_score_viewer(self):
        """スコアビューワを開く"""
        if self.__dict__.get("_account_closing", False):
            return
        if self.score_viewer is not None and (
            self.score_viewer.isVisible()
            or getattr(getattr(self, "_portal_delete_job", None), "busy", False) is True
            or getattr(self.score_viewer, "_pending_delete_entry", None) is not None
        ):
            self.score_viewer.show()
            self.score_viewer.raise_()
            self.score_viewer.activateWindow()
            return
        self.score_viewer = ScoreViewer(
            self.config, self.result_database,
            rival_manager=self.rival_manager,
            portal_manager=self.portal_manager,
            app_version=f"v.{SWVER}",
            portal_delete_job=self._portal_delete_job,
        )
        self.score_viewer.show()

    def open_html_catalog(self):
        if self.html_catalog is None:
            self.html_catalog = HtmlCatalog(self, japanese=self.config.language == 'ja')
        self.html_catalog.show()
        self.html_catalog.raise_()
        self.html_catalog.activateWindow()

    def set_game_overlay_enabled(self, enabled):
        self.config.game_overlay_enabled = enabled
        self.config.save_config()
        self.game_overlay.set_enabled(enabled)

    def import_score_csv(self):
        jp = self.config.language == 'ja'
        title = self.ui.menu.import_score_csv
        if self.result_database.storage_is_unsafe is True:
            QMessageBox.warning(self, title, "DBの復旧に失敗しました。再起動してください。 / Database recovery failed; restart the app.")
            return
        filename, _ = QFileDialog.getOpenFileName(self, title, '', 'CSV (*.csv)')
        if not filename:
            return
        try:
            results, invalid, arcade = read_score_csv(filename)
            if not results:
                raise ValueError('取り込める行がありません。' if jp else 'No importable rows.')
            if arcade:
                message = (
                    'AC版のスコアを現在の自己ベストに統合します。続けますか？' if jp else
                    'Merge the arcade scores into the current personal bests?'
                )
                if QMessageBox.question(self, title, message) != QMessageBox.Yes:
                    return
            for result in results:
                title_in_db = self.song_database.convert_v1_title(result.title)
                if not arcade and '，' in title_in_db and not self.song_database.get_song_info(title_in_db):
                    # 既存のスコア出力はASCIIのカンマを全角に置き換える。
                    candidate = self.song_database.convert_v1_title(title_in_db.replace('，', ','))
                    if self.song_database.get_song_info(candidate):
                        title_in_db = candidate
                result.title = title_in_db
            added = self.result_database.import_score_bests(results)
        except Exception as exc:
            logger.exception('スコアCSVをインポートできませんでした')
            QMessageBox.warning(self, title, str(exc))
            return

        self._on_any_data_imported()
        self._on_rival_data_changed()
        self.result_database.broadcast_vf_data()
        self.result_database.broadcast_stats_data()
        QMessageBox.information(
            self, title,
            f'{added} 件追加、更新なし {len(results) - added} 件、対象外 {invalid} 行' if jp else
            f'Added {added}, unchanged {len(results) - added}, skipped {invalid} rows.',
        )

    def _on_result_images_imported(self):
        """画像インポート完了時の処理"""
        if self.score_viewer is not None and self.score_viewer.isVisible():
            self.score_viewer.refresh_data()

    def _on_any_data_imported(self):
        """インポート完了または復旧後、確定したDBの表示を再配信する。"""
        if (self.result_database.storage_is_unsafe is True
                or self.result_database.storage_is_busy is True):
            return
        if self.score_viewer is not None and self.score_viewer.isVisible():
            self.score_viewer.refresh_data()
        self.result_database.broadcast_stats_data()
        self.result_database.broadcast_vf_data()
        self.result_database.broadcast_today_results_data(self.start_time_with_offset)
        if self.current_title and self.current_diff:
            self.result_database.broadcast_cursong_data(self.current_title, self.current_diff)

    def _apply_config_changes(self, previous_config=None):
        """設定変更を全モジュールに反映。APIのみの変更は配信し直さない。"""
        self.config.load_config()
        self._sync_developer_api()
        changed = set()
        if previous_config is not None:
            current = vars(self.config)
            changed = {key for key in current.keys() | previous_config.keys()
                       if not key.startswith('_') and current.get(key) != previous_config.get(key)}
            if changed and changed <= DEVELOPER_API_CONFIG_KEYS:
                return False
        api = self.__dict__.get("_developer_api_state")
        if api is not None:
            api.sync_capture_input(self.config, previous_config)
        self.obs_manager.set_config(self.config)
        if not self._sync_result_capture_input(previous_config):
            self._reset_capture_reader()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self.config.keep_on_top)
        self.show()
        if not self.config.result_image_cache_enabled:
            self.result_database.clear_session_result_images()
        self.result_database.restart_mobile_http_server()
        self.update_mobile_score_url()
        self.overlay_action.setChecked(self.config.game_overlay_enabled)
        self.game_overlay.set_enabled(self.config.game_overlay_enabled)
        if not self.obs_manager.uses_obs_websocket():
            self.obs_manager.disconnect()
        elif changed & {"websocket_host", "websocket_port", "websocket_password", "obs_scene_collection"}:
            self.obs_manager.disconnect()
            self.obs_manager.connect()
        elif not self.obs_manager.is_connected:
            self.obs_manager.connect()
        self._refresh_autoload_offset_dependent_state()
        return True

    def _reset_capture_reader(self):
        self.screen_reader = ScreenReader(
            song_db=self.song_database,
            orientation=self._parse_orientation(self.config.screen_orientation_override),
        )

    def _sync_result_capture_input(self, previous_config=None):
        """Do not use one capture source's chart or result state for another."""
        current = capture_input_key(self.config)
        prior = self.__dict__.get("_result_capture_input_key")
        if prior is None and previous_config is not None:
            prior = capture_input_key(previous_config)
        self._result_capture_input_key = current
        if prior is None or prior == current:
            return False

        self._result_spout_generation = None
        self.obs_manager.screen = None
        self._reset_capture_input_state()
        return True

    def _sync_result_spout_sample(self, token):
        # The generation belongs to the very same cached frame as the pixels.
        # Advancing only the frame sequence is not an input change.
        generation = token[0]
        prior = self.__dict__.get("_result_spout_generation")
        self._result_spout_generation = generation
        if prior is not None and generation != prior:
            self._reset_capture_input_state()

    def _reset_capture_input_state(self):
        import time
        self.current_title = self.current_diff = None
        self.detect_read_done = False
        self._detect_read_attempts = 0
        self._detect_previous_token = None
        # The replacement source may already be on the same detect/result mode.
        self.detect_enter_time = time.time() if self.current_mode == detect_mode.detect else 0.0
        self._last_select_cursong_key = None
        self._reset_result_capture()
        self._reset_capture_reader()

    def _sync_developer_api(self):
        """Only replace a listener when its own settings actually changed."""
        port = self.config.developer_api_port if self.config.developer_api_enabled else None
        if self._developer_api_closing or port == self._developer_api_port:
            return
        self._developer_api_port = port
        self._developer_api_state = None  # Retire the producer before requesting stop.
        self._developer_play_reader = None
        if self._developer_api_server is not None:
            self._developer_api_server.stop(timeout=0)
        self._poll_developer_api()

    def _poll_developer_api(self):
        server = self._developer_api_server
        if server is not None and (self._developer_api_state is None or server.start_error):
            if self._developer_api_state is not None:
                self._developer_api_state = None
                self._developer_play_reader = None
                self._developer_api_failed(server.port, server.start_error)
            if not server.stop(timeout=0):
                self._schedule_developer_api_poll()
                return
            self._developer_api_server = None
            # Failed binds are not repeatedly retried; a config change can retry.
            if server.port == self._developer_api_port and server.start_error:
                return
        elif server is not None:
            if server.bound_port is None:
                self._schedule_developer_api_poll()
            return

        port = self._developer_api_port
        if port is None or self._developer_api_closing:
            return
        try:
            from src.developer_api_state import DeveloperApiState
            from src.developer_api_transport import DeveloperApiServer

            server = DeveloperApiServer(port)
            state = DeveloperApiState(server)
            self._developer_play_reader = self._configured_play_reader()
            server.start(state.initial())
        except Exception as exc:
            self._developer_play_reader = None
            self._developer_api_failed(port, str(exc))
            return
        self._developer_api_server = server
        self._developer_api_state = state
        diagnostic_dir = os.environ.get("SDVX_PLAY_SCORE_DIAGNOSTICS")
        if (diagnostic_dir and self._developer_play_reader is not None
                and self._developer_play_diagnostics is None):
            try:
                from src.live_score_diagnostics import LiveScoreDiagnostics
                self._developer_play_diagnostics = LiveScoreDiagnostics(
                    diagnostic_dir, self._developer_play_reader.calibration)
            except Exception:
                logger.warning("ライブスコア診断を開始できませんでした", exc_info=True)
        self._schedule_developer_api_poll()

    @staticmethod
    def _configured_play_reader():
        from src.play_calibration_resource import bundled_profile_path, BUNDLED_PROFILE_SHA256
        from src.play_score_reader import PlayScoreCalibration, PlayScoreReader

        override = os.environ.get("SDVX_PLAY_SCORE_CALIBRATION", "")
        explicit = bool(override.strip())
        source = "external" if explicit else "bundled"
        try:
            path = Path(override) if explicit else bundled_profile_path()
            calibration = PlayScoreCalibration.from_json(path)
            if not explicit and calibration.sha256 != BUNDLED_PROFILE_SHA256:
                raise ValueError("bundled play-score calibration SHA-256 mismatch")
            reader = PlayScoreReader(calibration)
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            logger.warning("ライブスコア校正 [%s] の読み込みに失敗しました (%s)。"
                           "ライブ値は配信しません。SDVX_PLAY_SCORE_CALIBRATION と配布ファイルを確認してください",
                           source, type(exc).__name__)
            return None
        logger.info("ライブスコア校正 [%s] loaded SHA-256=%s", source, calibration.sha256)
        return reader

    def _read_developer_play(self, api, fresh, sampled_at):
        if not fresh or self._developer_play_reader is None:
            return
        generation = api.transport.play_generation()
        if generation is None:
            return
        now = monotonic()
        if sampled_at is None or not 0 <= now - sampled_at < 1.0:
            api.observe_live(None, None, generation, now=now)
            return
        observed = time_ns() // 1_000_000 - int((now - sampled_at) * 1000)
        image = (self.screen_reader.corrected_screen
                 if self.screen_reader.get_orientation() is not None else None)
        raw = self._developer_play_reader.read(image)
        finished = monotonic()
        expired = finished - sampled_at >= 1.0
        value = None if expired else raw
        diagnostic = self.__dict__.get("_developer_play_diagnostics")
        if diagnostic is None:
            api.observe_live(value, observed, generation, sampled_at=sampled_at)
            return
        state = {}
        api.observe_live(value, observed, generation, sampled_at=sampled_at, diagnostic=state)
        try:
            token = (self.obs_manager.capture_sample
                     if self.obs_manager.is_spout_capture() else None)
            diagnostic.capture(image, raw, state, token=token, observed_ms=observed,
                               sampled_at=sampled_at, read_finished_at=finished,
                               normalization=getattr(self.screen_reader, "normalization_evidence", None),
                               expired_before_handoff=expired)
        except Exception:
            logger.warning("ライブスコア診断の記録に失敗しました", exc_info=True)

    def _schedule_developer_api_poll(self):
        # Use one coalescing timer, and only while an API bind/stop is pending.
        if self._developer_api_timer is None:
            self._developer_api_timer = QTimer(self)
            self._developer_api_timer.setSingleShot(True)
            self._developer_api_timer.timeout.connect(self._poll_developer_api)
        self._developer_api_timer.start(50)

    def _developer_api_failed(self, port, reason):
        message = self.ui.feature.developer_api_failed.format(port=port, reason=reason)
        logger.warning("%s", message)
        self.statusBar().showMessage(message, 10000)

    def _stop_developer_api(self, *, timeout=0):
        self._developer_api_closing = True
        self._developer_api_state = None
        self._developer_play_reader = None
        if self._developer_api_timer is not None:
            self._developer_api_timer.stop()
        server = self._developer_api_server
        if server is not None and server.stop(timeout=timeout):
            self._developer_api_server = None

    def show_about(self):
        """バージョン情報表示"""
        QMessageBox.about(
            self, self.ui.window.about_title,
            f"SDVX Helper {SWVER}\n\nauthor: dj-kata"
        )

    # ── メインループ ──────────────────────────────────────────────────────────

    def main_loop(self):
        """メインループ - 100ms毎に呼ばれる"""
        if (self.__dict__.get("_account_closing", False)
                or self.result_database.storage_is_unsafe is True
                or self._rival_storage_blocks_results() is True):
            return
        api = self.__dict__.get("_developer_api_state")

        def lost_selection():
            if (self.current_mode == detect_mode.select and "select_japanese" in self.__dict__
                    and self.song_database.select_frame_failed() is True):
                self.screen_reader.select_held = True
                self.screen_reader.select_edit_token = None
                self._hold_select(None)

        try:
            # OBS controls can change the shared capture config in a modal
            # dialog while Qt timers still run. Notice it before reading pixels.
            self._sync_result_capture_input()
            if api is not None:
                api.sync_capture_input(self.config)
            if "select_japanese" in self.__dict__:
                self._select_frame_source = None
                source = capture_input_key(self.config)
                if source != self.__dict__.get("_select_source", source):
                    lost_selection()
                    self.select_japanese.setChecked(False)
                self._select_source = source
                self.select_japanese.setEnabled(source[0] == "spout")
            if not self.obs_manager.is_capture_ready():
                lost_selection()
                if api is not None:
                    api.frame(False)
                return

            track_spout = self.obs_manager.is_spout_capture()
            capture_started = monotonic() if api is not None and not track_spout else None
            token = None
            try:
                if track_spout:
                    self.obs_manager.screenshot(track_sample=True)
                    token = self.obs_manager.capture_sample
                    self._sync_result_spout_sample(token)
                else:
                    self.obs_manager.screenshot()
            except Exception:
                lost_selection()
                raise
            if self.obs_manager.screen is None:
                lost_selection()
                if api is not None:
                    api.frame(False, token)
                return

            if api is not None:
                sampled_at = self.obs_manager.capture_sample_at if track_spout else capture_started
                fresh = api.frame(True, token, sampled_at=sampled_at)

            diagnostic = self.__dict__.get("_chart_detect_diagnostics")
            if (self.__dict__.get("_developer_play_diagnostics") is not None
                    or (diagnostic is not None and diagnostic.extended
                        and (diagnostic.enabled or diagnostic.result_enabled or diagnostic.terminal_enabled))):
                self.screen_reader.update_screen(self.obs_manager.screen, diagnostics=True)
            else:
                self.screen_reader.update_screen(self.obs_manager.screen)

            new_mode = self.screen_reader.detect_screen()
            if diagnostic is not None and diagnostic.terminal_enabled:
                try:
                    diagnostic.observe_terminal(self.obs_manager, self.screen_reader,
                                                self.current_mode.name, new_mode.name, monotonic())
                except Exception:
                    logger.warning("Terminal diagnostic unavailable", exc_info=True)

            if new_mode != self.current_mode:
                if diagnostic is not None and diagnostic.extended:
                    try:
                        if new_mode == detect_mode.detect and diagnostic.enabled:
                            metrics, crops = self.screen_reader.capture_diagnostic_regions()
                            diagnostic.record(dict(
                                diagnostic.capture_context(self.obs_manager, self.screen_reader),
                                **metrics, phase="decision_entered",
                                recorded_at_ms=time_ns() // 1_000_000,
                            ), crops)
                        if self.current_mode == detect_mode.detect and diagnostic.enabled:
                            diagnostic.record(dict(
                                diagnostic.capture_context(self.obs_manager, self.screen_reader),
                                phase="decision_exited",
                                attempt_count=self.__dict__.get("_detect_read_attempts", 0),
                                read_done=self.detect_read_done,
                                next_mode=new_mode.name,
                                recorded_at_ms=time_ns() // 1_000_000,
                            ), None)
                        if diagnostic.result_enabled and (new_mode.is_result_screen() or self.current_mode.is_result_screen()):
                            diagnostic.record_result(dict(
                                diagnostic.capture_context(self.obs_manager, self.screen_reader),
                                phase="mode_transition", old_mode=self.current_mode.name, new_mode=new_mode.name,
                                result_registered=self._result_registered,
                                recorded_at_ms=time_ns() // 1_000_000,
                            ), self.screen_reader)
                    except Exception:
                        logger.warning("Capture transition diagnostic unavailable", exc_info=True)
                self._result_diagnostic_flags = None
                self._on_mode_changed(self.current_mode, new_mode)
                self.current_mode = new_mode
            if api is not None:
                api.transition(new_mode.name, handled=self._result_registered)

            # 各モード処理
            if self.current_mode == detect_mode.select:
                if "select_japanese" in self.__dict__:
                    japanese = self.select_japanese.isChecked()
                    self.song_database.set_select_source(spout=track_spout, japanese=japanese)
                    self._select_frame_source = (source, japanese)
                self._process_select()
                # A held selection on hybrid-capable readers must not leave
                # the previous chart in the API snapshot or play candidate.
                if api is not None and getattr(self.screen_reader, "select_held", False) is True:
                    api.selection()
            elif self.current_mode == detect_mode.detect:
                self._detect_frame_token = token
                self._process_detect()
            elif self.current_mode == detect_mode.play:
                if api is not None:
                    self._read_developer_play(api, fresh, sampled_at)
            elif self.current_mode.is_result_screen():
                # A cached Spout frame can outlive a timer tick. It must
                # never count as a second OCR observation of the result.
                if token is None or token != self._result_spout_token:
                    self._result_spout_token = token
                    self._process_result()

        except Exception as exc:
            logger.error(f"メインループエラー:\n{traceback.format_exc()}")
            if self.result_database.storage_is_unsafe is True:
                # Do not retry a potentially durable write after a failed
                # recovery. main_loop is gated on this flag on later ticks.
                self.statusBar().showMessage(str(exc), 10000)

    def _on_mode_changed(self, old: detect_mode, new: detect_mode):
        """モード変更時の処理"""
        import time
        logger.info(f"モード変更: {old.name} → {new.name}")
        if new == detect_mode.play or new.is_result_screen():
            self._account_unfinished = True
        elif new == detect_mode.select:
            # A positively recognized selection ends an abandoned play or
            # unreadable result. An init miss/disconnect alone does not.
            # A validated result whose DB write failed remains unresolved,
            # even if a later independent play was successfully saved.
            self._account_unfinished = bool(self.__dict__.get("_account_pending_result_keys"))
        if old == detect_mode.detect and new != detect_mode.detect and not self.detect_read_done:
            elapsed = time.time() - self.detect_enter_time if self.detect_enter_time else 0.0
            logger.warning(
                f"detect読み取り前に画面遷移: {old.name} → {new.name}, "
                f"elapsed={elapsed:.3f}s"
            )

        # OBSトリガー実行
        old_trigger_mode = detect_mode.result if old.is_result_screen() else old
        new_trigger_mode = detect_mode.result if new.is_result_screen() else new
        trigger_map = {
            (detect_mode.select, detect_mode.detect): ("select_end", "detect_start"),
            (detect_mode.select, detect_mode.init):   ("select_end", None),
            (detect_mode.select, detect_mode.play):   ("select_end", "play_start"),
            (detect_mode.init,   detect_mode.detect): (None, "detect_start"),
            (detect_mode.init,   detect_mode.play):   (None, "play_start"),
            (detect_mode.init,   detect_mode.result): (None, "result_start"),
            (detect_mode.detect, detect_mode.play):   ("detect_end", "play_start"),
            (detect_mode.detect, detect_mode.init):   ("detect_end", None),
            (detect_mode.detect, detect_mode.result): ("detect_end", "result_start"),
            (detect_mode.play,   detect_mode.result): ("play_end",  "result_start"),
            (detect_mode.play,   detect_mode.init):   ("play_end",  None),
            (detect_mode.result, detect_mode.select): ("result_end","select_start"),
            (detect_mode.result, detect_mode.init):   ("result_end", None),
            (detect_mode.init,   detect_mode.select): (None, "select_start"),
        }
        triggers = trigger_map.get((old_trigger_mode, new_trigger_mode), (None, None))
        for t in triggers:
            if t:
                self._execute_obs_triggers(t)

        # detect状態に入った時刻を記録
        if new == detect_mode.detect:
            self.detect_enter_time = time.time()
            self.detect_read_done = False
            self._detect_read_attempts = 0
            self._detect_previous_token = None
            self.current_title = None
            self.current_diff = None
            logger.info(f"detect切り出し短期待機開始: delay={DETECT_CAPTURE_DELAY:.3f}s")

        # A positively identified different screen ends the result episode.
        # An init miss alone cannot tell whether the same result is still visible.
        if new in (detect_mode.select, detect_mode.detect, detect_mode.play):
            self._last_handled_result_key = None
        if new == detect_mode.play:
            self._reset_result_capture()
        elif old.is_result_screen() and not new.is_result_screen():
            # 一時的な認識外れでは同じプレーとして扱い、読み取りだけ確認し直す。
            self.result_data_pre = None

    def _reset_result_capture(self):
        """起動時と新しいプレー画面の検出時にリザルトの処理状態を初期化する。"""
        self._account_result_epoch = object()
        self._result_spout_token = None
        self.result_timestamp: int | None = None
        self.result_data_pre: tuple | None = None
        self._result_registered = False
        self._result_image_path: Path | None = None
        self._session_result_image_id: str | None = None
        self._result_summary_captured = False
        self._unknown_result_discord_sent = False
        self._unknown_result_jacket_checked = False

    # ── 各モードの処理 ────────────────────────────────────────────────────────

    def _hold_select(self, data):
        """Discard automatic state, including a hidden viewer's pending retry."""
        api = self.__dict__.get("_developer_api_state")
        if api is not None:
            api.selection()
        self.current_title = None
        self.current_diff = None
        self._last_select_cursong_key = None
        data = data or {}
        if self.score_viewer is not None:
            self.score_viewer.update_select_data(
                None, data.get('difficulty'), data.get('score'), data.get('exscore'),
                data.get('lamp'), jacket_img=data.get('jacket_img'), held=True,
                edit_token=self.screen_reader.select_edit_token,
            )

        # Clear both retained snapshots, not only the API. An OBS/browser
        # reconnect during a hold must not restore the previous chart.
        db = self.__dict__.get("result_database")
        if db is not None and getattr(db, "selection_blocked", False) is not True:
            db.selection_blocked = True
            ws = getattr(db, "ws_server", None)
            if ws is not None:
                ws.clear_selection()
            self._write_obs_text("")

    def _process_select(self):
        """選曲画面の処理: OBSテキスト更新 & スコアビューワ編集パネル更新。
        DB への登録はスコアビューワの「自動登録」モード有効時のみ行う。
        """
        api = self.__dict__.get("_developer_api_state")
        data = self.screen_reader.read_from_select()
        if self.screen_reader.select_held:
            self._hold_select(data)
            return
        if not data:
            if api is not None:
                api.selection()
            return

        title   = data.get('title')
        diff    = data.get('difficulty')
        lamp    = data.get('lamp')
        score   = data.get('score')
        exscore = data.get('exscore')

        if self.score_viewer is not None and self.score_viewer.isVisible():
            self.score_viewer.update_select_data(
                title, diff, score, exscore, lamp,
                jacket_img=data.get('jacket_img'),
            )

        if not title or diff is None:
            if api is not None:
                api.selection()
            return

        self.result_database.selection_blocked = False
        # OBSテキストに曲情報を書く
        info = self.song_database.get_song_info(title)
        level = info.get_level(diff) if info else None
        if api is not None:
            api.selection(title, diff, level)
        lv_str = f"Lv.{level}" if level else ""
        self._write_obs_text(f"{title}\n{diff} {lv_str}")

        self.current_title = title
        self.current_diff  = diff

        chart_id = calc_chart_id(title, diff)
        if self.result_database.save_jacket_image(chart_id, data.get('jacket_img'), source='select'):
            self.result_database.broadcast_vf_data()
            self.result_database.broadcast_today_results_data(self.start_time_with_offset)

        # v1の gen_history_cursong 相当: 選曲画面で認識した曲の履歴/ライバル表示を更新
        cursong_key = (title, diff)
        if cursong_key != self._last_select_cursong_key:
            self.result_database.broadcast_cursong_data(title, diff)
            self._broadcast_nowplaying(data, title, diff, info, level)
            self._last_select_cursong_key = cursong_key

    def _process_detect(self):
        """楽曲情報画面の処理: detect判定後、短く待って曲情報を読み取る"""
        import time
        if self.detect_read_done:
            return
        elapsed = time.time() - self.detect_enter_time

        if elapsed < DETECT_CAPTURE_DELAY:
            return

        token = self.__dict__.get("_detect_frame_token")
        if token is not None and token == self.__dict__.get("_detect_previous_token"):
            return
        self._detect_previous_token = token
        attempt = self.__dict__.get("_detect_read_attempts", 0) + 1
        self._detect_read_attempts = attempt
        logger.info(f"detect読み取り開始: attempt={attempt}, elapsed={elapsed:.3f}s, delay={DETECT_CAPTURE_DELAY:.3f}s")

        image_data = None
        if attempt == 1:
            image_data = self.screen_reader.read_detect_images()
            if image_data:
                logger.info(f"detect切り出し成功: keys={list(image_data.keys())}")
                self._save_nowplaying_images(image_data)
            else:
                logger.warning("detect切り出し失敗: read_detect_images returned None")

        api = self.__dict__.get("_developer_api_state")
        diagnostic = self.__dict__.get("_chart_detect_diagnostics")
        evidence = {} if diagnostic is not None and diagnostic.enabled else None
        data = (self.screen_reader.read_from_detect(diagnostics=evidence) if evidence is not None
                else self.screen_reader.read_from_detect())
        title = data.get('title') if data else None
        diff = data.get('difficulty') if data else None
        available = bool(title and diff is not None)
        api_supported = available and data.get("difficulty_hash_matched") is not False
        # The first frame after the delay can still be dim or animating.
        # Retry only on this decision screen, without inheriting select data.
        self.detect_read_done = bool(api_supported or api is None or attempt >= 3)
        if available and attempt == 1:
            self.current_title = title
            self.current_diff = diff
        info = self.song_database.get_song_info(title) if available else None
        level = info.get_level(diff) if info else None
        sequence_before = api.sequences["select"] if evidence is not None and api is not None else None
        if api is not None:
            if api_supported:
                api.selection(title, diff, level, source="detect")
            else:
                api.selection(source="detect")
        if evidence is not None:
            try:
                if diagnostic.extended:
                    evidence.update(diagnostic.capture_context(self.obs_manager, self.screen_reader))
                    metrics, marker_crops = self.screen_reader.capture_diagnostic_regions()
                    evidence.update(metrics)
                else:
                    marker_crops = {}
                    spout = self.obs_manager.is_spout_capture()
                    evidence.update(
                        frame_token=self.obs_manager.capture_sample if spout else None,
                        sampled_at=self.obs_manager.capture_sample_at if spout else None,
                    )
                evidence.update(
                    phase="decision_attempt",
                    attempt=attempt,
                    reason=("read_failed" if not data else
                            "badge_unmatched" if data.get("difficulty_hash_matched") is False else
                            "title_not_found" if not title else
                            "difficulty_missing" if diff is None else
                            "level_not_found" if level is None else "matched"),
                    recorded_at_ms=time.time_ns() // 1_000_000,
                    detect_elapsed_ms=round(elapsed * 1000),
                    detect_delay_ms=round(DETECT_CAPTURE_DELAY * 1000),
                    title_identified=bool(title),
                    legacy_difficulty=getattr(diff, "name", None),
                    legacy_db_level=level,
                    api_allowed=bool(api_supported),
                    api_select_sequence=api.sequences["select"] if api is not None else None,
                    api_select_changed=api.sequences["select"] != sequence_before if api is not None else None,
                )
                diagnostic.record(evidence, {**(data or image_data or {}), **marker_crops})
            except Exception:
                logger.warning("Chart decision diagnostic metadata unavailable", exc_info=True)
        logger.info(f"detect認識結果: title={title!r}, difficulty={diff}")
        if not available:
            logger.warning(f"detect認識不足: title={title!r}, difficulty={diff}")
            return

        # Retry recognition is API-only. Never change the legacy result fallback,
        # OBS text, status bar or nowplaying broadcast based on API enablement.
        if attempt > 1:
            return

        self.result_database.selection_blocked = False
        # OBSテキストに曲情報を書く
        lv_str = f"Lv.{level}" if level else ""
        self._write_obs_text(f"{title}\n{diff} {lv_str}")

        logger.info(f"detect: {get_title_with_chart(title, diff)} {lv_str}")
        self.statusBar().showMessage(f"detect: {get_title_with_chart(title, diff)} {lv_str}", 5000)
        self._broadcast_nowplaying(data, title, diff, info, level)

    def _image_data_url(self, image) -> str:
        """PIL ImageをHTMLでそのまま表示できるdata URLに変換する。"""
        if image is None:
            return ''
        try:
            buf = io.BytesIO()
            image.save(buf, format='PNG')
            encoded = base64.b64encode(buf.getvalue()).decode('ascii')
            return f'data:image/png;base64,{encoded}'
        except Exception:
            logger.error(f"画像エンコード失敗:\n{traceback.format_exc()}")
            return ''

    def _save_nowplaying_images(self, data: dict, warn_missing: bool = True):
        """v1互換: 曲決定画面の切り出し画像をout/select_*.pngへ保存する。"""
        out_dir = Path('out')
        out_dir.mkdir(exist_ok=True)
        targets = {
            'jacket_img': 'select_jacket.png',
            'whole_img': 'select_whole.png',
            'title_img': 'select_title.png',
            'lv_img': 'select_level.png',
            'diff_img': 'select_difficulty.png',
            'bpm_img': 'select_bpm.png',
            'ef_img': 'select_effector.png',
            'illust_img': 'select_illustrator.png',
        }
        try:
            for key, filename in targets.items():
                image = data.get(key)
                if image is not None:
                    path = out_dir / filename
                    image.save(path)
                elif warn_missing:
                    logger.warning(f"nowplaying画像なし: key={key}, file={filename}")
        except Exception:
            logger.error(f"nowplaying画像保存失敗:\n{traceback.format_exc()}")

    def _broadcast_nowplaying(self, data: dict, title: str, diff, info, level):
        """曲決定画面の表示用データをWebSocketへ配信する。"""
        payload = {
            'title': title,
            'difficulty': str(diff),
            'level': level or '',
            'artist': info.artist if info else '',
            'bpm': info.bpm if info else '',
            'images': {
                'jacket': self._image_data_url(data.get('jacket_img')),
                'title': self._image_data_url(data.get('title_img')),
                'level': self._image_data_url(data.get('lv_img')),
                'bpm': self._image_data_url(data.get('bpm_img')),
                'effector': self._image_data_url(data.get('ef_img')),
                'illustrator': self._image_data_url(data.get('illust_img')),
            },
        }
        self.result_database.broadcast_nowplaying_data(payload)

    def _process_result(self):
        """リザルト画面の処理: スコアを DB に登録して画像保存"""
        if self._result_registered:
            return
        if self.result_timestamp is None:
            self.result_timestamp = int(datetime.datetime.now().timestamp())
        data = self.screen_reader.read_from_result()
        detected = data or {}
        observed_key = self._result_data_key(detected)
        stable = (detected.get('score') is not None and detected.get('lamp') is not None
                  and observed_key == self.result_data_pre)
        diagnostic = self.__dict__.get("_chart_detect_diagnostics")
        if diagnostic is not None and diagnostic.result_enabled:
            # Record when the OCR stage changes, not every frame.
            flags = (self.current_mode.name, bool(data), bool(detected.get("title")),
                     detected.get("score") is not None, detected.get("exscore") is not None,
                     detected.get("lamp") is not None, stable)
            if flags != self.__dict__.get("_result_diagnostic_flags"):
                self._result_diagnostic_flags = flags
                try:
                    state = self.__dict__.get("_developer_api_state")
                    diagnostic.record_result(dict(
                        diagnostic.capture_context(self.obs_manager, self.screen_reader),
                        correlation=state.result_correlation_evidence(detected) if state is not None else None,
                        phase="result_read", new_mode=self.current_mode.name,
                        read=flags[1], title_identified=flags[2], score_read=flags[3],
                        ex_score_read=flags[4], lamp_read=flags[5], stable=stable,
                        recorded_at_ms=time_ns() // 1_000_000,
                    ), self.screen_reader)
                except Exception:
                    logger.warning("Result read diagnostic unavailable", exc_info=True)
        # Preserve only the identity of the already handled result, not its
        # candidate, timestamp or image links. After an input change the new
        # input must independently recognize the same chart on two frames.
        handled_key = self.__dict__.get('_last_handled_result_key')
        if stable and handled_key is not None:
            title, diff, score, exscore, lamp, _ = observed_key
            old_title, old_diff, old_score, old_exscore, old_lamp = handled_key
            # Compare the settled result separately from the strict two-frame
            # check above. Missing EX on either input doesn't identify a new
            # result; two distinct known EX values (including zero) can.
            if ((title, diff, score, lamp) == (old_title, old_diff, old_score, old_lamp)
                    and (exscore == old_exscore or exscore is None or old_exscore is None)):
                self._result_registered = True
                return

        cached_current_frame = False
        # Do not create another image before deciding if the changed source
        # is only looking at the already handled result.
        if ((handled_key is None or stable) and self.config.result_image_cache_enabled
                and self._session_result_image_id is None):
            screen = self.screen_reader.current_image
            if screen is not None:
                snapshot = OneResult(
                    title=detected.get('title') or self.current_title or "Unknown result",
                    difficulty=detected.get('difficulty') or self.current_diff,
                    lamp=detected.get('lamp'),
                    score=detected.get('score'),
                    exscore=detected.get('exscore'),
                    timestamp=self.result_timestamp,
                    detect_mode=self.current_mode,
                )
                self._session_result_image_id = self.result_database.cache_session_result_image(
                    snapshot, prepare_result_image(
                        screen, crop=self.config.autosave_result_info_area_only,
                    ),
                )
                cached_current_frame = self._session_result_image_id is not None
        if not data:
            self.result_data_pre = None
            return

        recognized_title = data.get('title')

        score      = data.get('score')
        lamp       = data.get('lamp')
        exscore    = data.get('exscore')
        bestscore  = data.get('bestscore')
        bestex     = data.get('bestexscore')

        api = self.__dict__.get("_developer_api_state")
        if api is not None:
            api.observe_result_identity(recognized_title, data.get("difficulty"), score, lamp,
                                        exscore=exscore)

        if score is None or lamp is None:
            self.result_data_pre = None
            logger.warning(
                "リザルト登録スキップ: スコア/ランプ認識不足 "
                f"title={recognized_title!r}, difficulty={data.get('difficulty')}, "
                f"score={score}, lamp={lamp}"
            )
            return

        # 同一内容を2回連続で読み取ったら確定。
        if not stable:
            self.result_data_pre = observed_key
            return

        # 調査用Webhookには、リザルト内容が連続して安定したフレームだけを送る。
        # 画面判定直後に送ると、遷移中のロード画面をリザルトと誤検知した
        # 最初のフレームが添付されることがある。
        if not recognized_title and not self._unknown_result_jacket_checked:
            self._unknown_result_jacket_checked = True
            post_unknown_result_jacket(
                data.get('difficulty'),
                data.get('jacket_img'),
                self.screen_reader.current_image,
                version=f"v.{SWVER}",
            )

        title = recognized_title or self.current_title
        diff = data.get('difficulty') or self.current_diff
        if not title or diff is None:
            screen = self._current_result_screen()
            self._capture_result_summary_from_current_screen(self.result_timestamp, screen=screen)
            if self.config.autosave_image and screen is not None and self._result_image_path is None:
                self._result_image_path = self.save_image(
                    score=score, exscore=exscore, lamp=lamp, screen=screen,
                ) or None
                if self._result_image_path is not None:
                    self.result_database.link_session_result_file(
                        self._session_result_image_id, self._result_image_path,
                    )
            self._send_unknown_discord_result_once(
                score=score, exscore=exscore, lamp=lamp, screen=screen,
            )
            return

        self.current_title = title
        self.current_diff  = diff

        info  = self.song_database.get_song_info(title)
        level = info.get_level(diff) if info else None

        result = OneResult(
            title=title,
            difficulty=diff,
            lamp=lamp,
            score=score,
            exscore=exscore,
            level=level,
            timestamp=self.result_timestamp,
            detect_mode=data.get('detect_mode') or detect_mode.result,
            bestscore=bestscore,
            bestexscore=bestex,
        )

        if self._session_result_image_id is not None:
            screen = self.screen_reader.current_image
            rows = self._result_rival_rows(result)
            prepared = (
                prepare_result_image(screen, crop=self.config.autosave_result_info_area_only, rival_rows=rows)
                if screen is not None and (rows or self._result_spout_token is not None and not cached_current_frame)
                else None
            )
            self.result_database.update_session_result_image(self._session_result_image_id, result, prepared)

        result_jacket_saved = self.result_database.save_jacket_image(
            result.chart_id,
            data.get('jacket_img'),
            source='result',
        )

        pre_score, pre_exscore, pre_lamp = self.result_database.get_best(
            title=title,
            diff=diff,
        )
        is_result_updated = self._is_result_updated(
            result,
            pre_score,
            pre_exscore,
            pre_lamp,
        )
        should_include_summary = self._should_include_summary_result(is_result_updated)

        pending = self.__dict__.setdefault("_account_pending_result_keys", set())
        # This marker identifies the candidate before attempting a durable DB
        # write. A different capture epoch must never settle an older failure.
        pending_key = (self.__dict__.setdefault("_account_result_epoch", object()),
                       result.timestamp, title, diff, score, exscore, lamp)
        pending.add(pending_key)
        added = self.result_database.add(result)
        # add() has committed, or returned its existing no-new-row result.
        pending.discard(pending_key)
        self._last_handled_result_key = (title, diff, score, exscore, lamp)
        self._result_registered = True
        if api is not None:
            api.settled_result(
                result, added=added,
                score_display="ex_score" if result.detect_mode == detect_mode.result_exscore else "score",
                full_recognition=bool(recognized_title and data.get("difficulty") is not None),
                previous=(pre_score, pre_exscore, pre_lamp), updated=is_result_updated,
            )
        if added:
            # Keep the existing settlement and notification order. A failed
            # final save still vetoes switching, without making the handled
            # result eligible for a duplicate automatic insertion.
            pending.add(pending_key)
            self.result_database.save()
            pending.discard(pending_key)
            self.play_count += 1
            if is_result_updated:
                self._portal_pending_results.append(result)
            self.last_saved_song = get_title_with_chart(title, diff)
            if self.score_viewer is not None and self.score_viewer.isVisible():
                self.score_viewer._refresh_song_row(title, diff)

            # WebSocket配信
            self.result_database.selection_blocked = False
            self.result_database.broadcast_today_results_data(self.start_time_with_offset)
            self.result_database.broadcast_vf_data()
            self.result_database.broadcast_cursong_data(title, diff)
            self.result_database.broadcast_stats_data()

            # 画像保存が無効な場合のみテキスト版summaryを使う。
            # 有効時は下の切り出し版summaryが同じ出力先を更新する。
            if not self.config.autosave_image:
                if should_include_summary:
                    self._text_summary_results.append(result)
                summary_results = (
                    self._text_summary_results
                    if getattr(self.config, 'summary_updated_results_only', False)
                    else self.result_database.get_today_results(self.start_time_with_offset)
                )
                generate_summary(
                    summary_results,
                    bg_alpha=getattr(self.config, 'summary_bg_alpha', 200),
                    min_rows=getattr(self.config, 'summary_min_rows', 15),
                )

            screen = self._current_result_screen()
            if not self._unknown_result_discord_sent:
                self._send_discord_result(
                    result=result,
                    info=info,
                    pre_score=pre_score,
                    pre_exscore=pre_exscore,
                    is_result_updated=is_result_updated,
                    screen=screen,
                )

            if self.config.autosave_image:
                if should_include_summary:
                    self._capture_result_summary_from_current_screen(result.timestamp, screen=screen)

                if self._result_image_path is None:
                    if not recognized_title or self._should_save_result_image(is_result_updated):
                        self._result_image_path = self.save_image(
                            score=score, exscore=exscore, lamp=lamp, screen=screen, result=result,
                        ) or None
                    else:
                        logger.info(f"画像保存スキップ(更新なし): {result}")

            if self._result_image_path is not None:
                try:
                    updated_path = self.result_database.update_result_image_path(result, str(self._result_image_path))
                except BatchRecoveryError as exc:
                    QMessageBox.critical(self, "DBエラー / Database error", str(exc))
                    return
                if updated_path is False:
                    message = ("リザルトは登録済みですが画像パスの保存に失敗しました。"
                               if self.config.language == "ja" else
                               "Result saved, but its image path could not be linked.")
                    self.statusBar().showMessage(message, 10000)
                    if self.result_database.storage_is_unsafe is True:
                        QMessageBox.critical(self, "DBエラー / Database error",
                            message + "\n再起動してください。 / Restart the app.")
                    return

            logger.info(f"リザルト登録: {result}")
            self.statusBar().showMessage(f"リザルト登録: {get_title_with_chart(title, diff)}", 10000)
        elif result_jacket_saved:
            self.result_database.broadcast_vf_data()
            self.result_database.broadcast_today_results_data(self.start_time_with_offset)

    def _send_discord_result(self, result, info, pre_score, pre_exscore,
                             is_result_updated: bool, screen):
        """条件を満たすリザルトをDiscordへバックグラウンド送信する。"""
        rules = matching_discord_rules(self.config, result, is_result_updated)
        if not rules:
            return

        import threading

        artist = getattr(info, 'artist', '') if info else ''

        def _post():
            for rule in rules:
                post_result_to_discord(
                    self.config,
                    result,
                    artist=artist,
                    pre_score=pre_score,
                    pre_exscore=pre_exscore,
                    screen=screen,
                    webhook_url=str(rule.get('webhook_url', '')).strip(),
                )

        threading.Thread(target=_post, daemon=True, name="DiscordWebhookThread").start()

    def _send_unknown_discord_result_once(self, score=None, exscore=None, lamp=None,
                                          screen=None):
        """曲名未確定リザルトを、設定されたDiscordルールへ1回だけ送信する。"""
        if self._unknown_result_discord_sent:
            return
        rules = matching_unrecognized_discord_rules(self.config)
        if not rules:
            return

        import threading

        def _post():
            for rule in rules:
                post_unrecognized_result_to_discord(
                    self.config,
                    score=score,
                    exscore=exscore,
                    lamp=lamp,
                    screen=screen,
                    webhook_url=str(rule.get('webhook_url', '')).strip(),
                )

        self._unknown_result_discord_sent = True
        threading.Thread(
            target=_post,
            daemon=True,
            name="DiscordUnknownResultWebhookThread",
        ).start()

    # ── 画像保存 ──────────────────────────────────────────────────────────────

    def _current_result_screen(self):
        """回転補正済みの現在画面を返す。"""
        if self.obs_manager.screen is not None:
            self.screen_reader.update_screen(self.obs_manager.screen)
        return self.screen_reader.corrected_screen or self.obs_manager.screen

    @staticmethod
    def _is_result_updated(result, pre_score, pre_exscore, pre_lamp) -> bool:
        """スコア・EXスコア・ランプのいずれかが自己ベスト更新しているか。"""
        if pre_score is None:
            return True
        if result.score is not None and result.score > pre_score:
            return True
        if pre_exscore is None and result.exscore is not None:
            return True
        if (
            pre_exscore is not None
            and result.exscore is not None
            and result.exscore > pre_exscore
        ):
            return True
        if pre_lamp is not None and result.lamp is not None and result.lamp > pre_lamp:
            return True
        return False

    def _should_save_result_image(self, is_result_updated: bool) -> bool:
        """画像保存設定に基づき、今回のリザルト画像を保存するかを返す。"""
        if not getattr(self.config, 'autosave_updated_score_only', False):
            return True
        return is_result_updated

    def _should_include_summary_result(self, is_result_updated: bool) -> bool:
        """summary_*.png に今回のリザルトを含めるかを返す。"""
        if not getattr(self.config, 'summary_updated_results_only', False):
            return True
        return is_result_updated

    @staticmethod
    def _result_data_key(data: dict) -> tuple:
        """リザルト読み取りの安定判定に使うキー。"""
        return (
            data.get('title'),
            data.get('difficulty'),
            data.get('score'),
            data.get('exscore'),
            data.get('lamp'),
            data.get('detect_mode'),
        )

    def _capture_result_summary_from_current_screen(
        self,
        timestamp: int,
        screen=None,
    ) -> bool:
        """現在のリザルト画面を summary_*.png 用に取り込む。"""
        if not self.config.autosave_image:
            return False
        if self._result_summary_captured:
            return False

        screen = screen or self._current_result_screen()
        if screen is None:
            return False

        summary_item = capture_summary_item_from_screen(
            screen,
            timestamp or int(datetime.datetime.now().timestamp()),
        )
        if summary_item is None:
            return False

        self._result_summary_items.append(summary_item)
        self._result_summary_captured = True
        generate_summary_from_items(
            self._result_summary_items,
            bg_alpha=getattr(self.config, 'summary_bg_alpha', 200),
            min_rows=getattr(self.config, 'summary_min_rows', 15),
        )
        return True

    def _should_include_saved_summary_image(self, data: dict | None, image_mtime: int) -> bool:
        """保存済み画像を起動時summary復元に含めるかを返す。"""
        if not getattr(self.config, 'summary_updated_results_only', False):
            return True
        if not data:
            return True

        title = data.get('title')
        diff = data.get('difficulty')
        score = data.get('score')
        lamp = data.get('lamp')
        if not title or diff is None or score is None or lamp is None:
            return True

        candidates = [
            r for r in self.result_database.search(title=title, diff=diff)
            if detect_mode.is_result(r.detect_mode)
            and r.score == score
            and r.lamp == lamp
            and abs(r.timestamp - image_mtime) <= 600
        ]
        if data.get('exscore') is not None:
            candidates = [
                r for r in candidates
                if r.exscore is None or r.exscore == data.get('exscore')
            ]

        if not candidates:
            logger.debug(f"起動時summary復元: 対応するDBリザルトなし title={title} diff={diff}")
            return True

        matched = min(candidates, key=lambda r: abs(r.timestamp - image_mtime))
        return self._is_result_updated(
            matched,
            matched.bestscore,
            matched.bestexscore,
            None,
        )

    def _result_rival_rows(self, result: OneResult) -> list[dict]:
        if not self.config.save_result_rivals or not result.title or result.difficulty is None:
            return []
        rows = self.result_database.get_cursong_rival_items(
            result.title, str(result.difficulty), result.score, result.exscore, result.lamp,
        )
        return rows if any(not row["is_me"] for row in rows) else []

    def save_image(self, score=None, exscore=None, lamp=None, screen=None, *, result=None):
        """現在の画面キャプチャを保存する"""
        if self.__dict__.get("_account_closing", False):
            return False
        try:
            image_format = getattr(self.config, 'image_save_format', 'png')
            if image_format not in ('png', 'jpg'):
                image_format = 'png'

            date_str = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            if self.current_title and self.current_diff:
                parts = [
                    "sdvx",
                    self.current_title,
                    str(self.current_diff),
                ]
                if score is not None:
                    parts.append(str(score//10000))
                if exscore is not None:
                    parts.append(f"ex{exscore}")
                if lamp is not None:
                    parts.append(str(lamp))
                parts.append(date_str)
                filename = "_".join(parts) + f".{image_format}"
            else:
                filename = f"sdvx_{date_str}.{image_format}"

            filename = escape_for_filename(filename)
            os.makedirs(self.config.image_save_path, exist_ok=True)
            full_path = Path(self.config.image_save_path) / filename
            if getattr(self.config, "account_id", DEFAULT_ID) != DEFAULT_ID:
                full_path = full_path.with_stem(full_path.stem + "_" + self.config.account_id)

            if screen is None and self.obs_manager.is_capture_ready():
                self.obs_manager.screenshot()

            # 回転補正済み画像を優先、なければ生キャプチャ
            screen = screen or self._current_result_screen()
            if screen is not None:
                if result is not None or self.screen_reader.is_onresult():
                    if result is None and self.config.save_result_rivals:
                        data = self.screen_reader.read_from_result() or {}
                        title = data.get('title') or self.current_title
                        diff = data.get('difficulty') or self.current_diff
                        if title and diff is not None:
                            result = OneResult(
                                title, diff, data.get('lamp'), score=data.get('score'),
                                exscore=data.get('exscore'),
                            )
                    screen = prepare_result_image(
                        screen,
                        crop=self.config.autosave_result_info_area_only,
                        rival_rows=self._result_rival_rows(result) if result is not None else [],
                    )
                if image_format == 'jpg':
                    if screen.mode not in ('RGB', 'L'):
                        screen = screen.convert('RGB')
                    screen.save(str(full_path), format='JPEG', quality=92, optimize=True)
                else:
                    screen.save(str(full_path), format='PNG')
                logger.info(f"画像保存: {full_path}")
                self.statusBar().showMessage(f"保存: {filename}", 5000)
                return full_path
        except Exception:
            logger.error(f"画像保存エラー:\n{traceback.format_exc()}")
            self.statusBar().showMessage("画像保存エラー", 3000)
        return False

    def _save_summary_image_on_exit(self):
        """終了時に out/summary_full.png を画像保存先へ JPG として保存する。"""
        if not getattr(self.config, 'save_summary_on_exit', False):
            return

        src = Path('out') / 'summary_full.png'
        if not src.exists():
            logger.info(f"終了時レシート画像保存スキップ: {src} がありません")
            return

        try:
            summary_mtime = int(src.stat().st_mtime)
            if summary_mtime < self.start_time_with_offset:
                logger.info(
                    "終了時レシート画像保存スキップ: "
                    f"{src} が自動読み込み範囲外です "
                    f"(mtime={datetime.datetime.fromtimestamp(summary_mtime)}, "
                    f"start={datetime.datetime.fromtimestamp(self.start_time_with_offset)})"
                )
                return

            now = datetime.datetime.now()
            if getattr(self.config, 'summary_exit_filename', 'datetime') == 'date':
                prefix = now.strftime('%Y%m%d')
            else:
                prefix = now.strftime('%Y%m%d_%H%M')

            filename = f"{prefix}_sdvx_summary.jpg"
            if getattr(self.config, "account_id", DEFAULT_ID) != DEFAULT_ID:
                filename = f"{prefix}_sdvx_summary_{self.config.account_id}.jpg"
            dst_dir = Path(self.config.image_save_path)
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / filename

            from PIL import Image
            with Image.open(src) as img:
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                img.save(str(dst), format='JPEG', quality=95, optimize=True)

            logger.info(f"終了時レシート画像保存: {dst}")
        except Exception:
            logger.error(f"終了時レシート画像保存エラー:\n{traceback.format_exc()}")

    # ── 終了処理 ──────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        """Quiesce the old account before committing a pending registry choice."""
        # Reentrant event processing during shutdown must not save a choice
        # before services have joined. A normal window close accepts once.
        if self.__dict__.get("_account_closing", False):
            event.ignore()
            return
        dialog = self.__dict__.get("_account_config_dialog")
        if dialog is not None and dialog.has_active_workers():
            dialog._wait_for_workers()
            event.ignore()
            return
        portal_job = self.__dict__.get("_portal_delete_job")
        viewer = self.__dict__.get("score_viewer")
        if (getattr(portal_job, "busy", False) is True
                or (viewer is not None
                    and getattr(viewer, "_pending_delete_entry", None) is not None)):
            event.ignore()
            QMessageBox.warning(self, "Portal",
                "Portal削除処理が完了してから終了してください。 / "
                "Wait for Portal deletion to finish before closing.")
            return
        if portal_job is not None:
            portal_job.stop_accepting()
        self._account_closing = True
        pending = self.__dict__.get("_account_pending_registry")
        self._account_shutdown_ok = True
        portal_in_flight = False
        # A recovery failure or unresolved batch must never publish its
        # memory caches, send Portal data or commit a next-account choice.
        storage_safe = (self.result_database.storage_is_unsafe is not True
                        and self.result_database.storage_is_busy is not True)
        if not storage_safe:
            self._account_shutdown_ok = False

        def attempt(action):
            try:
                result = action()
                if result is False:
                    self._account_shutdown_ok = False
                return result
            except Exception:
                self._account_shutdown_ok = False
                logger.exception("Account shutdown step failed")
                return False

        logger.info("アプリ終了処理開始")
        attempt(self.main_timer.stop)
        attempt(self.display_timer.stop)
        attempt(self.remove_global_hotkeys)
        discovery, self._mobile_url_discovery = self._mobile_url_discovery, None
        if discovery is not None:
            attempt(discovery.close)
        attempt(self._stop_developer_api)
        if self._developer_play_diagnostics is not None:
            attempt(self._developer_play_diagnostics.close)

        def reload_bound_config():
            self.config.load_config()
            self.obs_manager.set_config(self.config)
            self.portal_manager.update_token(self.config.portal_token, history_path=self.config.portal_history)
        config_ok = attempt(reload_bound_config) is not False
        if config_ok:
            attempt(lambda: self._execute_obs_triggers('app_end'))
        if pending is None:
            attempt(QApplication.processEvents)
        attempt(lambda: self.game_overlay.set_enabled(False))
        attempt(self.obs_manager.spout_capture.stop)
        attempt(self.obs_manager.disconnect)
        attempt(self.rival_manager.shutdown)
        if self.score_viewer is not None:
            attempt(self.score_viewer.close)
            if getattr(self.score_viewer, "_config_save_ok", None) is False:
                self._account_shutdown_ok = False

        # Finish output from the old store and account. Never use an invalid
        # reloaded config for a personal export or external request.
        if config_ok:
            if pending is None:
                attempt(self.save_window_geometry)
            else:
                # Explicit save success is required at the switch boundary.
                if attempt(self.save_window_geometry) is not True:
                    self._account_shutdown_ok = False
                    config_ok = False
        if config_ok and storage_safe:
            csv_path = self.config.csv_export_path or None
            attempt(lambda: self.result_database.write_best_csv(csv_path=csv_path))
            attempt(lambda: self.result_database.write_daily_play_count_csv(csv_path=csv_path))
            attempt(self._save_summary_image_on_exit)
            if self.config.portal_token and self._portal_pending_results:
                try:
                    total_vf = self.result_database.get_total_vf()
                    outcome = run_exit_portal_upload(
                        self.portal_manager, self.result_database,
                        self._portal_pending_results,
                        player_name=self.config.player_name or 'NONAME',
                        volforce=f'{total_vf / 1000:.3f}',
                    )
                except Exception as exc:
                    logger.warning("Could not prepare Portal exit upload: %s", type(exc).__name__)
                    outcome = PortalExitOutcome("uncertain")
                # A resolved Portal failure does not prevent a registry change.
                # A still-running non-daemon upload is bound to the old account;
                # retain its registry until the process fully exits, then a
                # fresh switch can be requested. Never auto-retry any outcome.
                portal_in_flight = outcome.in_flight
                message = exit_warning(outcome, self.config.language == "ja")
                if message:
                    QMessageBox.warning(self, "Portal", message)

        if pending is not None:
            attempt(self.result_database.clear_account_broadcasts)
        attempt(self.result_database.shutdown)
        attempt(lambda: self._stop_developer_api(timeout=4.0))
        if self._developer_api_server is not None:
            self._account_shutdown_ok = False
            logger.warning("Developer API listener did not finish during application shutdown")
        if pending is not None:
            try:
                if not self._account_shutdown_ok or portal_in_flight:
                    raise AccountError("Old account shutdown did not finish")
                restart = self.__dict__.get("_restart")
                if restart is not None:
                    restart.check(pending)
                pending.save()
                if restart is not None:
                    restart.saved = True
            except Exception as exc:
                logger.warning("Account switch not saved: %s", type(exc).__name__)
                if not portal_in_flight or not self._account_shutdown_ok:
                    QMessageBox.warning(self, "アカウント / Account",
                                        "切替を保存できませんでした。再起動時は元のアカウントです。 / Switch failed; the original account remains selected.")
        logger.info("アプリケーション終了")
        event.accept()


def main():
    """メイン関数"""
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    # Keep this reference through interpreter teardown. The waiter must
    # observe actual process death even if Qt removes the file first.
    global _account_session_lock
    _account_session_lock = account_restart.session_lock()
    if not _account_session_lock.tryLock(0):
        account_restart.trace("lock-busy")
        if _resume_digest:
            outcome = "busy" if account_restart.lock_contended(_account_session_lock) else "failed"
            account_restart.report_startup(_resume_ticket, outcome)
        else:
            QMessageBox.warning(None, "SDVX Helper", "アプリの別プロセスを終了してください。 / Close the other application instance.")
        return
    account_restart.trace("locked")
    try:
        accounts = Accounts()
        if _resume_digest and (accounts._original is None or
                               account_restart.fingerprint(accounts._original) != _resume_digest):
            raise AccountError("Registry changed")
        if cleanup_legacy_portal_file():
            logger.info("同梱値と一致する旧Portalファイルを削除しました")
        account_restart.trace("initializing")
        window = MainWindow(accounts)
        icon_path = Path('src/icon.ico')
        if icon_path.exists():
            window.setWindowIcon(QIcon(str(icon_path)))
        window.show()
        if not window.isVisible():
            raise AccountError("Main window not visible")
    except Exception as exc:
        account_restart.trace("init-failed")
        logger.error("Account startup failed: %s", type(exc).__name__)
        if _resume_digest:
            account_restart.report_startup(_resume_ticket, "failed")
            return
        if isinstance(exc, MasterUnavailable):
            QMessageBox.critical(None, "SDVX Helper", str(exc))
            return
        QMessageBox.critical(None, "SDVX Helper",
                             "起動できません。登録・設定・DBを確認し手動で起動してください。保存済みの選択は変更しません。 / "
                             "Startup failed. Check the registry, settings and DB, then start manually. Saved selection retained.")
        return
    account_restart.trace("shown")
    if _resume_digest:
        account_restart.report_startup(_resume_ticket, "shown")
    code = app.exec()
    if window._restart is not None:
        try:
            window._restart.finish(code == 0)
        except Exception:
            account_restart.notify_failure()
    account_restart.trace("qt-exit")
    sys.exit(code)


if __name__ == "__main__":
    account_restart.trace("imports")
    if _resume_digest or not check_auto_update():
        account_restart.trace("qt-start")
        main()
