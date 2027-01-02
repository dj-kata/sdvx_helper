"""
設定ダイアログ（SDVX版）
基本設定を行うためのダイアログウィンドウ
"""

import datetime
import json
import pickle
import traceback
import os
import threading
from pathlib import Path

from PySide6.QtCore import Signal, QThread, QTimer, QUrl, Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
                               QLineEdit, QSpinBox, QCheckBox, QPushButton,
                               QGroupBox, QFileDialog, QTabWidget, QWidget,
                               QLabel, QDialogButtonBox, QRadioButton,
                               QButtonGroup, QMessageBox, QComboBox,
                               QProgressBar, QListWidget, QListWidgetItem)
from PySide6.QtGui import QIntValidator, QDesktopServices

from src.network_info import get_local_ipv4_interfaces

from src.config import Config
from src.logger import get_logger
from src.funcs import load_ui_text, convert_difficulty, convert_lamp
from src.result import OneResult
from src.classes import detect_mode
from src.result_image import expand_result_info_area
from src.screen_reader import ScreenReader
from src.image_import_scope import (
    ImageImportScope, scan_image_import, confirmed_entries, file_identity, verified_image_stream,
)
from src.accounts import AccountError
from src.portal_uploaded_scores import (
    ManageUploadedScores,
    load_uploaded_scores_from_path,
)
logger = get_logger(__name__)

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from src.ui_jp import UIText
    from src.result_database import ResultDatabase
    from src.rival_data import RivalManager
    from src.portal_manager import PortalManager


# ── v1 alllog.pkl インポート ──────────────────────────────────────────────────

class _AlllogProxy:
    """sdvxh_classes.OnePlayData の代替クラス（pickle 復元用）"""
    def __init__(self, *args, **kwargs):
        pass

    def __setstate__(self, state: dict):
        self.__dict__.update(state)
        if 'cur_exscore' not in self.__dict__:
            self.cur_exscore = 0
        if 'pre_exscore' not in self.__dict__:
            self.pre_exscore = 0


class _AlllogUnpickler(pickle.Unpickler):
    """sdvxh_classes をインポートせずに alllog.pkl を読むカスタム Unpickler"""
    def find_class(self, module, name):
        if name == 'OnePlayData':
            return _AlllogProxy
        try:
            return super().find_class(module, name)
        except Exception:
            # 依存ライブラリのクラスが見つからない場合は汎用プロキシで代替
            return _AlllogProxy


# v1 ランプ文字列 → convert_lamp() が解釈できる形式
_V1_LAMP = {
    'puc':   'PUC',
    'uc':    'UC',
    'hard':  'EXC-COMP',
    'exh':   'MAXXIVE',
    'clear': 'CLEAR',
}

# v1 難易度フルネーム・内部キー → 短縮形
_V1_DIFF = {
    'NOVICE':   'NOV',
    'ADVANCED': 'ADV',
    'EXHAUST':  'EXH',
    'MAXIMUM':  'MXM',
    'INFINITE': 'INF',
    'GRAVITY':  'GRV',
    'HEAVENLY': 'HVN',
    'VIVID':    'VVD',
    'EXCEED':   'XCD',
    'APPEND':   'MXM',  # v1 内部キー (MXM/INF/GRV/HVN/VVD/XCD を統合)
}


class AlllogImportWorker(QThread):
    """alllog.pkl をバックグラウンドでインポートするワーカー"""
    progress = Signal(int, int)   # (current, total)
    finished = Signal(int, int)   # (registered, total)
    error    = Signal(str)

    def __init__(self, pkl_path: str, result_database):
        super().__init__()
        self.pkl_path        = pkl_path
        self.result_database = result_database
        self._cancelled      = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            with open(self.pkl_path, 'rb') as f:
                data = _AlllogUnpickler(f).load()

            if not isinstance(data, (list, tuple)):
                self.error.emit("pkl のフォーマットが不正です (list/tuple が期待されます)")
                return

            total      = len(data)
            registered = 0

            with self.result_database.result_batch():
                for i, item in enumerate(data):
                    if self._cancelled:
                        break
                
                    # 100件ごと、または最初と最後のみ進捗を更新してUIへの負荷を下げる
                    if i == 0 or (i + 1) % 100 == 0 or (i + 1) == total:
                        self.progress.emit(i + 1, total)

                    try:
                        # 難易度変換（フルネーム・短縮形の両方に対応）
                        diff_raw = str(getattr(item, 'difficulty', '')).upper()
                        diff_raw = _V1_DIFF.get(diff_raw, diff_raw)
                        diff = convert_difficulty(diff_raw)
                        if diff is None:
                            continue

                        # ランプ変換
                        lamp_v1 = str(getattr(item, 'lamp', '')).lower()
                        lamp = convert_lamp(_V1_LAMP.get(lamp_v1, 'PLAYED'))

                        # スコア・EXスコア
                        score   = int(getattr(item, 'cur_score',   0) or 0)
                        exscore = int(getattr(item, 'cur_exscore', 0) or 0) or None

                        # 日時 → UNIX タイムスタンプ
                        date_str = str(getattr(item, 'date', ''))
                        ts = None
                        for fmt in ('%Y-%m-%d %H:%M', '%Y/%m/%d %H:%M',
                                    '%Y-%m-%d %H:%M:%S', '%Y/%m/%d %H:%M:%S',
                                    '%Y%m%d_%H%M%S', '%Y%m%d_%H%M'):
                            try:
                                ts = int(datetime.datetime.strptime(date_str, fmt).timestamp())
                                break
                            except ValueError:
                                continue

                        title = str(getattr(item, 'title', ''))
                        title = self.result_database.song_database.convert_v1_title(title)

                        result = OneResult(
                            title       = title,
                            difficulty  = diff,
                            lamp        = lamp,
                            score       = score,
                            exscore     = exscore,
                            timestamp   = ts,
                            detect_mode = detect_mode.result,
                        )
                    except Exception:
                        # ログ出力を制限（大量に失敗するとここも負荷になるため）
                        if registered % 100 == 0:
                            logger.debug(f"alllog item skip: {traceback.format_exc()}")
                        continue

                    if self.result_database.add(result, commit=False):
                        registered += 1

            self.finished.emit(registered, total)

        except Exception as e:
            self.error.emit(str(e))



class ImageImportWorker(QThread):
    """リザルト画像フォルダをスキャンしてインポートするワーカー"""
    progress = Signal(int, int)   # (current, total)
    finished = Signal(int, int)   # (registered, total)
    error    = Signal(str)
    selection_required = Signal(object)

    def __init__(self, folder_path: str, result_database, screen_reader=None, *,
                 prompt_for_unverified=False):
        super().__init__()
        self.folder_path     = folder_path
        self.result_database = result_database
        # All mutable capture state belongs to this import job. Saved
        # screenshots are corrected/upright or need their own auto-detected
        # orientation, never the live OBS/direct/Spout capture orientation.
        # The result DB's song master uses snapshot reads; it is safe to
        # share for result recognition. An explicit reader supports isolated
        # offline test adapters only, not a live application reader.
        self.screen_reader = (ScreenReader(result_database.song_database)
                              if screen_reader is None else screen_reader)
        self._cancelled      = False
        self._prompt_for_unverified = prompt_for_unverified
        self._selection_ready = threading.Event()
        self._selection_plan = None
        self._approved_paths = ()

    def cancel(self):
        self._cancelled = True
        self._selection_ready.set()

    def approve_selection(self, plan, selected_paths):
        # The UI approves specific entries from this exact immutable plan.
        # A stale prompt or additional arbitrary pathname cannot expand it.
        if (self._cancelled or self._selection_ready.is_set()
                or plan is not self._selection_plan):
            return False
        selected = frozenset(Path(p) for p in selected_paths)
        if not selected <= {e.path for e in plan.review}:
            self.cancel()
            return False
        self._approved_paths = tuple(selected)
        self._selection_ready.set()
        return True

    def run(self):
        try:
            from PIL import Image

            if self._cancelled:
                self.finished.emit(0, 0)
                return
            scope = ImageImportScope.for_database(self.result_database)
            plan = scan_image_import(scope, self.folder_path, cancelled=lambda: self._cancelled)
            if self._cancelled:
                self.finished.emit(0, 0)
                return
            if self._prompt_for_unverified and plan.review:
                self._selection_plan = plan
                self.selection_required.emit(plan)
                self._selection_ready.wait()
                self._selection_plan = None
                if self._cancelled:
                    self.finished.emit(0, 0)
                    return
            # Re-read the exact original paths before OCR, even if no
            # review dialog was needed. New files and changed ownership
            # cannot piggyback on an approved or automatic selection.
            scope.check_binding(self.result_database)
            fresh = scan_image_import(scope, plan.folder,
                                      exact_paths=[e.path for e in plan.entries],
                                      cancelled=lambda: self._cancelled)
            if self._cancelled:
                self.finished.emit(0, 0)
                return
            files = confirmed_entries(plan, fresh, self._approved_paths)
            total = len(files)
            registered = 0
            binding_error = None

            with self.result_database.result_batch():
                for i, entry in enumerate(files):
                    if self._cancelled:
                        break
                    f = entry.path
                    self.progress.emit(i + 1, total)

                    result = None
                    try:
                        scope.check_binding(self.result_database)
                        # Decode the verified bytes, not a newly opened path.
                        with verified_image_stream(
                            f, entry.identity, cancelled=lambda: self._cancelled
                        ) as stream, Image.open(stream) as img:
                            self.screen_reader.update_screen(expand_result_info_area(img))
                            mode = self.screen_reader.detect_screen()

                            if mode.is_result_screen():
                                data = self.screen_reader.read_from_result()
                                if not data:
                                    continue

                                score   = data.get('score')
                                lamp    = data.get('lamp')
                                exscore = data.get('exscore')
                                title   = data.get('title')
                                diff    = data.get('difficulty')

                                if diff is None or score is None or lamp is None:
                                    continue
                                if self._cancelled or file_identity(
                                    f, cancelled=lambda: self._cancelled
                                ) != entry.identity:
                                    continue
                                scope.check_binding(self.result_database)
                                # Preserve the existing mtime-based import rule.
                                ts = entry.identity.mtime_ns // 1_000_000_000

                                result = OneResult(
                                    title=title or "UNKNOWN",
                                    difficulty=diff,
                                    lamp=lamp,
                                    score=score,
                                    exscore=exscore,
                                    timestamp=ts,
                                    detect_mode=data.get('detect_mode') or detect_mode.result,
                                    image_path=entry.identity.resolved,
                                )
                    except AccountError as exc:
                        binding_error = str(exc)
                        break
                    except Exception as e:
                        logger.debug(f"Image import skip ({f.name}): {e}")
                        continue

                    if result is not None and self.result_database.add(result, commit=False):
                        registered += 1

            if binding_error is not None:
                self.error.emit(binding_error)
            else:
                self.finished.emit(registered, total)

        except Exception as e:
            logger.error(f"ImageImportWorker error: {traceback.format_exc()}")
            self.error.emit(str(e))


class _ImageImportSelectionDialog(QDialog):
    """The default action imports only entries already linked to this store."""

    def __init__(self, plan, japanese, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.japanese = japanese
        self.setWindowTitle("リザルト画像の取り込み確認" if japanese else "Review result images")
        self.resize(680, 420)
        layout = QVBoxLayout(self)
        account, store = plan.scope.account_name, plan.scope.store_name
        message = (
            f"対象アカウント: {account} / スコア保存先: {store}\n"
            f"DB参照で確認済み: {len(plan.automatic)}件。\n"
            "下の未確認画像は既定では取り込みません。"
            "旧画像、別アカウントや外部画像のうち、この保存先に登録するものだけ選択してください。"
            if japanese else
            f"Account: {account} / Score store: {store}\n"
            f"Confirmed by DB references: {len(plan.automatic)}.\n"
            "Unverified images below are excluded by default. Select only old, "
            "other-account or external images you intend to register to this store."
        )
        if not plan.complete:
            message += ("\n一部DBを確認できなかったため自動選択は行いません。" if japanese else
                        "\nSome DB references could not be checked; automatic selection is disabled.")
        label = QLabel(message)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label)
        self.files = QListWidget()
        self._items = []
        reasons = {
            "multiple_stores": ("複数保存先に紐付く", "multiple score stores"),
            "foreign_store": ("別の保存先に紐付く", "other score store"),
            "unverified": ("参照またはファイルの確認不能", "unverified references or file"),
            "legacy_or_external": ("旧形式・外部画像", "legacy or external"),
            "same_group_unlinked": ("同じ共有グループのID・DB参照なし", "same-group ID, not DB-linked"),
            "other_or_unknown_account": ("別・不明アカウントのID", "other or unknown account ID"),
        }
        for entry in plan.review:
            reason = reasons[entry.reason][0 if japanese else 1]
            item = QListWidgetItem(f"{entry.path.name}  [{reason}]")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.files.addItem(item)
            self._items.append((entry, item))
        layout.addWidget(self.files)
        legacy = QPushButton("旧形式・外部画像をすべて選択" if japanese else "Select all legacy/external images")
        legacy.clicked.connect(self._select_legacy)
        layout.addWidget(legacy)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _select_legacy(self):
        for entry, item in self._items:
            if entry.reason == "legacy_or_external":
                item.setCheckState(Qt.CheckState.Checked)

    def selected_paths(self):
        return tuple(entry.path for entry, item in self._items
                     if item.checkState() == Qt.CheckState.Checked)

    def _confirm(self):
        chosen = self.selected_paths()
        if chosen:
            message = (
                f"選択した未確認画像 {len(chosen)}件をこのスコア保存先に取り込みます。"
                "別アカウントのスコアが混ざらないことを確認しましたか？"
                if self.japanese else
                f"Import {len(chosen)} selected unverified images into this score store? "
                "Make sure these are the scores you intend to add."
            )
            if QMessageBox.question(self, self.windowTitle(), message,
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        self.accept()


class _PortalUploadAllWorker(QThread):
    """全プレーログをPortalにアップロードするワーカー"""
    result_ready = Signal(bool, str)  # (success, detail)

    def __init__(self, portal_manager, result_database,
                 player_name: str, volforce: str):
        super().__init__()
        self.portal_manager  = portal_manager
        self.result_database = result_database
        self.player_name     = player_name
        self.volforce        = volforce

    def run(self):
        try:
            # マスター未取得なら先に取得する
            if not self.portal_manager.master_db:
                ok = self.portal_manager.get_musiclist()
                if not ok:
                    self.result_ready.emit(False, 'musiclist fetch failed')
                    return

            res = self.portal_manager.upload_scores(
                self.result_database,
                upload_all=True,
                player_name=self.player_name,
                volforce=self.volforce,
            )
            if res is None:
                detail = getattr(
                    self.portal_manager,
                    'last_upload_error',
                    '',
                ) or 'no data or token not set'
                self.result_ready.emit(False, detail)
            elif res.status_code == 200:
                if getattr(res, "portal_history_saved", True) is False:
                    self.result_ready.emit(True, 'Portalでの送信は成功しましたが、ローカルの送信履歴を保存できませんでした。再送せずPortalの状態をご確認ください。')
                else:
                    self.result_ready.emit(True, '')
            else:
                self.result_ready.emit(False, f'HTTP {res.status_code}')
        except Exception as e:
            self.result_ready.emit(False, str(e))


class ConfigDialog(QDialog):
    """設定ダイアログクラス"""

    # リザルト画像フォルダ取り込みリクエスト (folder_path)
    result_images_import_requested = Signal(str)

    # インポート完了通知 (alllog / images)
    import_finished = Signal()

    def __init__(self, config: Config, result_database=None,
                 rival_manager=None, portal_manager=None,
                 parent=None):
        super().__init__(parent)
        self.config = config
        self.result_database: ResultDatabase = result_database
        self.rival_manager: RivalManager = rival_manager
        self.portal_manager: PortalManager = portal_manager
        self.ui: UIText = load_ui_text(config)
        self._alllog_worker = None
        self._img_worker = None

        self.setWindowTitle(self.ui.window.settings_title)
        self.setMinimumSize(750, 600)

        self.init_ui()
        self.load_config_values()
        if rival_manager is not None:
            rival_manager.rivals_loaded.connect(
                self._update_rival_status, Qt.QueuedConnection
            )

    def init_ui(self):
        """UI初期化"""
        layout = QVBoxLayout()
        self.setLayout(layout)

        tab_widget = QTabWidget()
        layout.addWidget(tab_widget)

        tab_widget.addTab(self.create_feature_tab(), self.ui.tab.feature)
        tab_widget.addTab(self.create_image_save_tab(), self.ui.tab.image_save)
        tab_widget.addTab(self.create_capture_tab(), self.ui.tab.capture)
        tab_widget.addTab(self.create_overlay_tab(), self.ui.tab.overlay)
        tab_widget.addTab(self.create_rival_tab(), self.ui.tab.rival)
        tab_widget.addTab(self.create_portal_tab(), self.ui.tab.portal)
        tab_widget.addTab(self.create_import_tab(), self.ui.tab.import_data)

        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    _WORKER_BUTTONS = {
        "_alllog_worker": "_alllog_import_btn",
        "_img_worker": "_img_import_btn",
        "_portal_upload_worker": "_portal_upload_btn",
    }

    def has_active_workers(self):
        # The workers' result/error signals are not proof that QThread.run()
        # has returned. Keep references through terminal callback processing.
        return any(getattr(self, attr, None) is not None
                   for attr in self._WORKER_BUTTONS)

    def _can_start_data_job(self):
        jp = self.config.language == "ja"
        if getattr(self.result_database, "storage_is_unsafe", False) is True:
            warning = ("データベースを復旧できません。アプリを再起動してください。" if jp else
                       "Database recovery failed. Restart the app before continuing.")
        elif (self.has_active_workers() or
                getattr(self.result_database, "storage_is_busy", False) is True):
            warning = ("別のデータ処理が実行中です。完了するまで待ってください。" if jp else
                       "Another data operation is in progress. Wait for it to finish.")
        else:
            return True
        QMessageBox.warning(self, self.ui.message.warning_title, warning)
        return False

    def _wait_for_workers(self):
        if not self.has_active_workers():
            return False
        QMessageBox.warning(self, self.ui.message.warning_title,
            "データ処理中です。完了するか、キャンセル処理が終了してから閉じてください。"
            if self.config.language == "ja" else
            "Data processing is in progress. Wait for it to finish or for cancellation to complete before closing.")
        return True

    def _release_worker(self, attr):
        worker = getattr(self, attr)
        if worker is None:
            return
        if not worker.isFinished() or not worker.wait(0):
            # Import workers emit custom finished(int,int) inside run().
            # Avoid blocking the GUI or dropping the last QThread reference
            # until actual termination, not merely a result notification.
            QTimer.singleShot(25, self, lambda: self._release_worker(attr))
            return
        worker.deleteLater()
        setattr(self, attr, None)
        getattr(self, self._WORKER_BUTTONS[attr]).setEnabled(True)

    def reject(self):
        if not self._wait_for_workers():
            super().reject()

    def done(self, result):
        if not self._wait_for_workers():
            super().done(result)

    def closeEvent(self, event):
        if self._wait_for_workers():
            event.ignore()
            return
        super().closeEvent(event)

    # ── タブ作成 ─────────────────────────────────────────────────────────────

    def create_feature_tab(self):
        """機能設定タブ"""
        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        other_group = QGroupBox(self.ui.feature.other_group)
        other_layout = QFormLayout()
        other_group.setLayout(other_layout)

        self.autoload_offset_spin = QSpinBox()
        self.autoload_offset_spin.setRange(0, 100000)
        other_layout.addRow(self.ui.feature.autoload_offset, self.autoload_offset_spin)

        self.websocket_data_port_edit = QLineEdit()
        validator = QIntValidator(1000, 65535)
        self.websocket_data_port_edit.setValidator(validator)
        other_layout.addRow(self.ui.feature.websocket_port, self.websocket_data_port_edit)

        self.mobile_score_server_enabled_check = QCheckBox(
            self.ui.feature.mobile_score_server_enabled
        )
        other_layout.addRow(self.mobile_score_server_enabled_check)
        self.result_image_cache_enabled_check = QCheckBox(self.ui.feature.result_image_cache_enabled)
        other_layout.addRow(self.result_image_cache_enabled_check)

        self.mobile_score_server_port_edit = QLineEdit()
        self.mobile_score_server_port_edit.setValidator(validator)
        other_layout.addRow(
            self.ui.feature.mobile_score_server_port,
            self.mobile_score_server_port_edit,
        )

        self.mobile_score_server_interface_combo = QComboBox()
        other_layout.addRow(
            self.ui.feature.mobile_score_server_interface,
            self.mobile_score_server_interface_combo,
        )

        self.keep_on_top_check = QCheckBox(self.ui.feature.keep_on_top)
        other_layout.addRow(self.keep_on_top_check)
        self.include_prerelease_updates_check = QCheckBox(self.ui.feature.include_prerelease_updates)
        other_layout.addRow(self.include_prerelease_updates_check)

        layout.addWidget(other_group)

        developer_api_group = QGroupBox(self.ui.feature.developer_api_group)
        developer_api_layout = QFormLayout(developer_api_group)
        self.developer_api_enabled_check = QCheckBox(self.ui.feature.developer_api_enabled)
        developer_api_layout.addRow(self.developer_api_enabled_check)
        self.developer_api_port_spin = QSpinBox()
        self.developer_api_port_spin.setRange(1, 65535)
        self.developer_api_port_spin.setEnabled(False)
        self.developer_api_enabled_check.toggled.connect(self.developer_api_port_spin.setEnabled)
        developer_api_layout.addRow(self.ui.feature.developer_api_port, self.developer_api_port_spin)
        api_help = QLabel(self.ui.feature.developer_api_help)
        api_help.setWordWrap(True)
        developer_api_layout.addRow(api_help)
        layout.addWidget(developer_api_group)

        csv_group = QGroupBox(self.ui.feature.csv_group)
        csv_layout = QFormLayout()
        csv_group.setLayout(csv_layout)

        self.csv_export_path_edit = QLineEdit()
        csv_browse_button = QPushButton(self.ui.dialog.browse)
        csv_browse_button.clicked.connect(self._browse_csv_path)

        csv_row = QHBoxLayout()
        csv_row.addWidget(self.csv_export_path_edit)
        csv_row.addWidget(csv_browse_button)
        csv_layout.addRow(self.ui.feature.csv_export_path, csv_row)

        layout.addWidget(csv_group)
        layout.addStretch()
        return widget

    def create_image_save_tab(self):
        """画像保存設定タブ"""
        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        path_group = QGroupBox(self.ui.image_save.path_group)
        path_layout = QFormLayout()
        path_group.setLayout(path_layout)

        self.image_save_path_edit = QLineEdit()
        browse_button = QPushButton(self.ui.dialog.browse)
        browse_button.clicked.connect(self._browse_image_path)

        path_row = QHBoxLayout()
        path_row.addWidget(self.image_save_path_edit)
        path_row.addWidget(browse_button)
        path_layout.addRow(self.ui.image_save.image_save_path, path_row)

        self.image_format_group = QButtonGroup()
        self.image_format_png_radio = QRadioButton(self.ui.image_save.image_format_png)
        self.image_format_jpg_radio = QRadioButton(self.ui.image_save.image_format_jpg)
        self.image_format_group.addButton(self.image_format_png_radio, 0)
        self.image_format_group.addButton(self.image_format_jpg_radio, 1)

        format_row = QHBoxLayout()
        format_row.addWidget(self.image_format_png_radio)
        format_row.addWidget(self.image_format_jpg_radio)
        format_row.addStretch()
        path_layout.addRow(self.ui.image_save.image_format, format_row)

        self.autosave_image_check = QCheckBox(self.ui.image_save.autosave_image)
        path_layout.addRow(self.autosave_image_check)

        self.autosave_result_info_area_only_check = QCheckBox(
            self.ui.image_save.autosave_result_info_area_only
        )
        path_layout.addRow(self.autosave_result_info_area_only_check)
        self.save_result_rivals_check = QCheckBox(self.ui.image_save.save_result_rivals)
        path_layout.addRow(self.save_result_rivals_check)

        self.autosave_updated_score_only_check = QCheckBox(
            self.ui.image_save.autosave_updated_score_only
        )
        path_layout.addRow(self.autosave_updated_score_only_check)

        self.summary_updated_results_only_check = QCheckBox(
            self.ui.image_save.summary_updated_results_only
        )
        path_layout.addRow(self.summary_updated_results_only_check)

        self.summary_min_rows_spin = QSpinBox()
        self.summary_min_rows_spin.setRange(0, 1000)
        path_layout.addRow(
            self.ui.image_save.summary_min_rows,
            self.summary_min_rows_spin,
        )

        self.summary_bg_alpha_spin = QSpinBox()
        self.summary_bg_alpha_spin.setRange(0, 255)
        path_layout.addRow(
            self.ui.image_save.summary_bg_alpha,
            self.summary_bg_alpha_spin,
        )

        self.save_summary_on_exit_check = QCheckBox(
            self.ui.image_save.save_summary_on_exit
        )
        self.save_summary_on_exit_check.toggled.connect(
            self._update_summary_exit_filename_enabled
        )
        path_layout.addRow(self.save_summary_on_exit_check)

        self.summary_exit_filename_group = QButtonGroup()
        self.summary_exit_filename_datetime_radio = QRadioButton(
            self.ui.image_save.summary_exit_filename_datetime
        )
        self.summary_exit_filename_date_radio = QRadioButton(
            self.ui.image_save.summary_exit_filename_date
        )
        self.summary_exit_filename_group.addButton(
            self.summary_exit_filename_datetime_radio, 0
        )
        self.summary_exit_filename_group.addButton(
            self.summary_exit_filename_date_radio, 1
        )

        summary_filename_row = QHBoxLayout()
        summary_filename_row.addWidget(self.summary_exit_filename_datetime_radio)
        summary_filename_row.addWidget(self.summary_exit_filename_date_radio)
        summary_filename_row.addStretch()
        self.summary_exit_filename_label = QLabel(
            self.ui.image_save.summary_exit_filename
        )
        path_layout.addRow(self.summary_exit_filename_label, summary_filename_row)

        layout.addWidget(path_group)

        layout.addStretch()
        return widget

    def _update_summary_exit_filename_enabled(self, checked: bool):
        """終了時レシート保存が有効な場合だけファイル名形式を選べるようにする。"""
        self.summary_exit_filename_label.setEnabled(checked)
        self.summary_exit_filename_datetime_radio.setEnabled(checked)
        self.summary_exit_filename_date_radio.setEnabled(checked)

    def create_capture_tab(self):
        """キャプチャ設定タブ"""
        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        method_group = QGroupBox(self.ui.capture.method_group)
        method_layout = QFormLayout()
        method_group.setLayout(method_layout)

        self.capture_method_group = QButtonGroup()
        self.capture_method_direct_radio = QRadioButton(self.ui.capture.method_direct_window)
        self.capture_method_obs_radio = QRadioButton(self.ui.capture.method_obs_websocket)
        self.capture_method_group.addButton(self.capture_method_direct_radio, 0)
        self.capture_method_group.addButton(self.capture_method_obs_radio, 1)
        self.capture_method_spout_radio = QRadioButton("Spout2")
        self.capture_method_group.addButton(self.capture_method_spout_radio, 2)

        method_radio_row = QHBoxLayout()
        method_radio_row.addWidget(self.capture_method_direct_radio)
        method_radio_row.addWidget(self.capture_method_obs_radio)
        method_radio_row.addWidget(self.capture_method_spout_radio)
        method_radio_row.addStretch()
        method_layout.addRow(self.ui.capture.method_label, method_radio_row)

        self.direct_capture_all_monitors_check = QCheckBox(self.ui.capture.direct_capture_all_monitors)
        self.direct_capture_all_monitors_check.setToolTip(self.ui.capture.direct_capture_all_monitors_tip)
        method_layout.addRow(self.direct_capture_all_monitors_check)
        self.spout_sender_edit = QLineEdit()
        method_layout.addRow(self.ui.capture.spout_sender, self.spout_sender_edit)
        self.capture_method_group.idClicked.connect(self._update_direct_capture_option_enabled)

        layout.addWidget(method_group)

        orient_group = QGroupBox(self.ui.capture.orientation_group)
        orient_layout = QVBoxLayout()
        orient_group.setLayout(orient_layout)

        self.orientation_group = QButtonGroup()
        self.orient_auto_radio  = QRadioButton(self.ui.capture.orientation_auto)
        self.orient_up_radio    = QRadioButton(self.ui.capture.orientation_top_up)
        self.orient_right_radio = QRadioButton(self.ui.capture.orientation_top_right)
        self.orient_left_radio  = QRadioButton(self.ui.capture.orientation_top_left)

        self.orientation_group.addButton(self.orient_auto_radio,  0)
        self.orientation_group.addButton(self.orient_up_radio,    1)
        self.orientation_group.addButton(self.orient_right_radio, 2)
        self.orientation_group.addButton(self.orient_left_radio,  3)

        for radio in [self.orient_auto_radio, self.orient_up_radio,
                      self.orient_right_radio, self.orient_left_radio]:
            orient_layout.addWidget(radio)

        layout.addWidget(orient_group)
        layout.addStretch()
        return widget

    def _update_direct_capture_option_enabled(self):
        """直接取得向けの詳細設定を、直接取得選択時だけ操作可能にする。"""
        is_direct_capture = self.capture_method_group.checkedId() == 0
        self.direct_capture_all_monitors_check.setEnabled(is_direct_capture)
        self.spout_sender_edit.setEnabled(self.capture_method_group.checkedId() == 2)

    def create_overlay_tab(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        self.overlay_enabled_check = QCheckBox(self.ui.overlay.enabled)
        self.overlay_song_history_check = QCheckBox(self.ui.overlay.song_history)
        self.overlay_rivals_check = QCheckBox(self.ui.overlay.rivals)
        self.overlay_today_results_check = QCheckBox(self.ui.overlay.today_results)

        layout.addWidget(self.overlay_enabled_check)
        for checkbox in (
            self.overlay_song_history_check,
            self.overlay_rivals_check,
            self.overlay_today_results_check,
        ):
            checkbox.setEnabled(False)
            self.overlay_enabled_check.toggled.connect(checkbox.setEnabled)
            layout.addWidget(checkbox)

        layout.addStretch()
        return widget

    def create_rival_tab(self):
        """ライバル登録タブ"""
        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        # ヒント
        hint_label = QLabel(self.ui.rival.url_hint)
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)

        # ── 追加 ──
        add_group = QGroupBox("ライバル追加")
        add_form = QFormLayout()
        add_group.setLayout(add_form)

        self._rival_name_edit = QLineEdit()
        self._rival_name_edit.setPlaceholderText("ライバル名")
        add_form.addRow("名前:", self._rival_name_edit)

        self._rival_url_edit = QLineEdit()
        self._rival_url_edit.setPlaceholderText("Google Drive URL またはファイルID")
        add_form.addRow("URL:", self._rival_url_edit)

        add_btn = QPushButton("追加")
        add_btn.clicked.connect(self._rival_add)
        add_form.addRow(add_btn)

        layout.addWidget(add_group)

        # ── 有効/無効・削除・再取得 ──
        mgmt_group = QGroupBox("ライバル管理")
        mgmt_v = QVBoxLayout()
        mgmt_group.setLayout(mgmt_v)

        self._rival_list = QListWidget()
        self._rival_list.setMinimumHeight(120)
        self._rival_list.itemChanged.connect(self._rival_item_changed)
        mgmt_v.addWidget(self._rival_list)

        del_row = QHBoxLayout()
        del_btn = QPushButton("削除")
        del_btn.clicked.connect(self._rival_delete)
        del_row.addWidget(del_btn)
        del_row.addStretch()
        mgmt_v.addLayout(del_row)

        refetch_row = QHBoxLayout()
        refetch_btn = QPushButton("再取得")
        refetch_btn.clicked.connect(self._rival_refetch)
        refetch_row.addWidget(refetch_btn)
        self._rival_status_label = QLabel("")
        refetch_row.addWidget(self._rival_status_label)
        refetch_row.addStretch()
        mgmt_v.addLayout(refetch_row)

        layout.addWidget(mgmt_group)
        layout.addStretch()
        return widget

    def create_import_tab(self):
        """データ取り込みタブ"""
        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        # alllog.pkl グループ
        alllog_group = QGroupBox(self.ui.import_data.alllog_group)
        alllog_layout = QFormLayout()
        alllog_group.setLayout(alllog_layout)

        self.alllog_path_edit = QLineEdit()
        alllog_browse_btn = QPushButton(self.ui.dialog.browse)
        alllog_browse_btn.clicked.connect(self._browse_alllog_path)

        alllog_path_row = QHBoxLayout()
        alllog_path_row.addWidget(self.alllog_path_edit)
        alllog_path_row.addWidget(alllog_browse_btn)
        alllog_layout.addRow(self.ui.import_data.alllog_label, alllog_path_row)

        self._alllog_import_btn = QPushButton(self.ui.import_data.alllog_button)
        self._alllog_import_btn.clicked.connect(self._on_alllog_import)
        alllog_layout.addRow(self._alllog_import_btn)

        self._alllog_progress = QProgressBar()
        self._alllog_progress.setVisible(False)
        alllog_layout.addRow(self._alllog_progress)

        alllog_status_row = QHBoxLayout()
        self._alllog_status_label = QLabel("")
        self._alllog_cancel_btn = QPushButton("キャンセル")
        self._alllog_cancel_btn.setVisible(False)
        self._alllog_cancel_btn.clicked.connect(self._on_alllog_import_cancel)
        alllog_status_row.addWidget(self._alllog_status_label)
        alllog_status_row.addStretch()
        alllog_status_row.addWidget(self._alllog_cancel_btn)
        alllog_layout.addRow(alllog_status_row)

        self._alllog_worker = None

        layout.addWidget(alllog_group)

        # リザルト画像フォルダ グループ
        img_group = QGroupBox(self.ui.import_data.result_image_group)
        img_layout = QFormLayout()
        img_group.setLayout(img_layout)

        self.result_image_path_edit = QLineEdit()
        img_browse_btn = QPushButton(self.ui.dialog.browse)
        img_browse_btn.clicked.connect(self._browse_result_image_path)

        img_path_row = QHBoxLayout()
        img_path_row.addWidget(self.result_image_path_edit)
        img_path_row.addWidget(img_browse_btn)
        img_layout.addRow(self.ui.import_data.result_image_label, img_path_row)

        self._img_import_btn = QPushButton(self.ui.import_data.result_image_button)
        self._img_import_btn.clicked.connect(self._on_result_images_import)
        img_layout.addRow(self._img_import_btn)

        self._img_progress = QProgressBar()
        self._img_progress.setVisible(False)
        img_layout.addRow(self._img_progress)

        img_status_row = QHBoxLayout()
        self._img_status_label = QLabel("")
        self._img_cancel_btn = QPushButton("キャンセル")
        self._img_cancel_btn.setVisible(False)
        self._img_cancel_btn.clicked.connect(self._on_result_images_import_cancel)
        img_status_row.addWidget(self._img_status_label)
        img_status_row.addStretch()
        img_status_row.addWidget(self._img_cancel_btn)
        img_layout.addRow(img_status_row)

        layout.addWidget(img_group)

        # v1 settings.json グループ
        settings_group = QGroupBox(self.ui.import_data.settings_group)
        settings_layout = QFormLayout()
        settings_group.setLayout(settings_layout)

        self.v1_settings_path_edit = QLineEdit()
        settings_browse_btn = QPushButton(self.ui.dialog.browse)
        settings_browse_btn.clicked.connect(self._browse_v1_settings_path)

        settings_path_row = QHBoxLayout()
        settings_path_row.addWidget(self.v1_settings_path_edit)
        settings_path_row.addWidget(settings_browse_btn)
        settings_layout.addRow(
            self.ui.import_data.settings_label,
            settings_path_row,
        )

        self._v1_settings_import_btn = QPushButton(
            self.ui.import_data.settings_rival_button
        )
        self._v1_settings_import_btn.clicked.connect(
            self._on_v1_settings_rivals_import
        )
        settings_layout.addRow(self._v1_settings_import_btn)

        self._v1_settings_status_label = QLabel("")
        settings_layout.addRow(self._v1_settings_status_label)

        layout.addWidget(settings_group)
        layout.addStretch()
        return widget

    def create_portal_tab(self):
        """Portal連携タブ"""
        from src.portal_manager import PORTAL_URL
        widget = QWidget()
        layout = QVBoxLayout()
        widget.setLayout(layout)

        # ── Portal URL ──
        url_group = QGroupBox(self.ui.portal.url_group)
        url_layout = QHBoxLayout()
        url_group.setLayout(url_layout)

        url_label = QLabel(f'<a href="{PORTAL_URL}">{PORTAL_URL}</a>')
        url_label.setOpenExternalLinks(True)
        url_layout.addWidget(url_label)

        open_btn = QPushButton(self.ui.portal.open_button)
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PORTAL_URL)))
        url_layout.addWidget(open_btn)
        url_layout.addStretch()

        layout.addWidget(url_group)

        # ── トークン・プレイヤー名 ──
        token_group = QGroupBox(self.ui.portal.token_group)
        token_form = QFormLayout()
        token_group.setLayout(token_form)

        self._portal_token_edit = QLineEdit()
        self._portal_token_edit.setPlaceholderText(self.ui.portal.token_placeholder)
        self._portal_token_edit.setEchoMode(QLineEdit.Password)
        token_form.addRow(self.ui.portal.token_label, self._portal_token_edit)

        self._portal_player_name_edit = QLineEdit()
        token_form.addRow(self.ui.portal.player_name_label, self._portal_player_name_edit)

        layout.addWidget(token_group)

        # ── データ送信 ──
        upload_group = QGroupBox(self.ui.portal.upload_group)
        upload_v = QVBoxLayout()
        upload_group.setLayout(upload_v)

        upload_row = QHBoxLayout()
        self._portal_upload_btn = QPushButton(self.ui.portal.upload_all_button)
        self._portal_upload_btn.clicked.connect(self._on_portal_upload_all)
        upload_row.addWidget(self._portal_upload_btn)
        upload_row.addStretch()
        upload_v.addLayout(upload_row)

        self._portal_status_label = QLabel(self.ui.portal.upload_status_idle)
        upload_v.addWidget(self._portal_status_label)

        self._portal_upload_worker = None

        layout.addWidget(upload_group)
        layout.addStretch()
        return widget

    # ── ファイルブラウザ ──────────────────────────────────────────────────────

    def _browse_image_path(self):
        if getattr(self.config, 'image_path_overridden', False):
            return
        current = self.image_save_path_edit.text()
        if not os.path.exists(current):
            current = os.path.expanduser("~")
        dir_path = QFileDialog.getExistingDirectory(
            self, self.ui.dialog.select_image_path, current
        )
        if dir_path:
            self.image_save_path_edit.setText(dir_path)

    def _browse_csv_path(self):
        current = self.csv_export_path_edit.text()
        if not os.path.exists(current):
            current = os.path.expanduser("~")
        dir_path = QFileDialog.getExistingDirectory(self, "CSV出力先フォルダを選択", current)
        if dir_path:
            self.csv_export_path_edit.setText(dir_path)

    def _browse_alllog_path(self):
        current = self.alllog_path_edit.text()
        start_dir = os.path.dirname(current) if current else os.path.expanduser("~")
        file_path, _ = QFileDialog.getOpenFileName(
            self, "alllog.pkl を選択", start_dir, "Pickle files (*.pkl)"
        )
        if file_path:
            self.alllog_path_edit.setText(file_path)

    def _browse_result_image_path(self):
        current = self.result_image_path_edit.text()
        if not os.path.exists(current):
            current = os.path.expanduser("~")
        dir_path = QFileDialog.getExistingDirectory(self, "リザルト画像フォルダを選択", current)
        if dir_path:
            self.result_image_path_edit.setText(dir_path)

    def _browse_v1_settings_path(self):
        current = self.v1_settings_path_edit.text()
        start_dir = os.path.dirname(current) if current else os.path.expanduser("~")
        file_path, _ = QFileDialog.getOpenFileName(
            self, "v1 settings.json を選択", start_dir, "JSON files (*.json)"
        )
        if file_path:
            self.v1_settings_path_edit.setText(file_path)

    # ── ライバル操作 ──────────────────────────────────────────────────────────

    def _rival_load_del_combo(self):
        """ライバル一覧を config.rivals から更新する。"""
        current_item = self._rival_list.currentItem()
        current = current_item.data(Qt.UserRole) if current_item else ''
        self._rival_list.blockSignals(True)
        self._rival_list.clear()
        for rival in self.config.rivals:
            name = rival.get('name', '')
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(
                Qt.Checked if rival.get('enabled', True) is not False else Qt.Unchecked
            )
            item.setData(Qt.UserRole, name)
            item.setToolTip(rival.get('url', ''))
            self._rival_list.addItem(item)
            if name == current:
                self._rival_list.setCurrentItem(item)
        self._rival_list.blockSignals(False)

    def _rival_selected_name(self) -> str:
        item = self._rival_list.currentItem()
        return item.data(Qt.UserRole) if item else ''

    def _reload_rivals_from_config(self):
        """設定変更を RivalManager に反映して表示対象を更新する。"""
        if self.rival_manager is not None:
            self.rival_manager.load_cache(
                self.config.rivals,
                include_portal=bool(self.config.portal_token),
                portal_epoch=self.config.portal_rival_epoch,
            )
        self._update_rival_status()

    def _update_rival_status(self):
        """rival_manager の状態をステータスラベルに反映"""
        if self.rival_manager is None:
            self._rival_status_label.setText("")
            return
        tm = getattr(self.rival_manager, 'last_fetch_time', None)
        csv_rivals = [
            r for r in self.rival_manager.rivals
            if getattr(r, 'source', 'csv') != 'portal'
        ]
        disabled_count = sum(
            1 for r in self.config.rivals
            if r.get('enabled', True) is False
        )
        portal_rivals = [
            r for r in self.rival_manager.rivals
            if getattr(r, 'source', 'csv') == 'portal'
        ]
        n  = len(csv_rivals)
        suffix = f" + Portal {len(portal_rivals)}人" if portal_rivals else ""
        disabled_suffix = f" / 無効 {disabled_count}人" if disabled_count else ""
        if tm:
            ok = sum(1 for r in csv_rivals if not r.error)
            self._rival_status_label.setText(
                f"取得: {tm}  ({ok}/{n}人{suffix}{disabled_suffix})"
            )
        elif n:
            self._rival_status_label.setText(
                f"キャッシュ ({n}人{suffix}{disabled_suffix})"
            )
        elif portal_rivals:
            self._rival_status_label.setText(
                f"キャッシュ (Portal {len(portal_rivals)}人{disabled_suffix})"
            )
        elif disabled_count:
            self._rival_status_label.setText(f"無効 {disabled_count}人")
        else:
            self._rival_status_label.setText("")

    def _rival_item_changed(self, item: QListWidgetItem):
        """一覧のチェック状態を enabled として保存する。"""
        name = item.data(Qt.UserRole)
        enabled = item.checkState() == Qt.Checked
        updated = False
        for rival in self.config.rivals:
            if rival.get('name') == name:
                if rival.get('enabled', True) is not enabled:
                    rival['enabled'] = enabled
                    updated = True
                break
        if not updated:
            return
        self.config.save_config()
        self._reload_rivals_from_config()

    def _rival_add(self):
        """ライバルを追加してフェッチ開始"""
        name = self._rival_name_edit.text().strip()
        url  = self._rival_url_edit.text().strip()
        if not name or not url:
            QMessageBox.warning(self, self.ui.message.warning_title,
                                "名前とURLを入力してください")
            return
        if any(r['name'] == name for r in self.config.rivals):
            QMessageBox.warning(self, self.ui.message.warning_title,
                                f"'{name}' は既に登録されています")
            return
        self.config.rivals.append({'name': name, 'url': url, 'enabled': True})
        if self.config.save_config() is False:
            return
        self._rival_name_edit.clear()
        self._rival_url_edit.clear()
        self._rival_load_del_combo()
        if self.rival_manager is not None:
            self._rival_status_label.setText("取得中...")
            portal_fn = (self.portal_manager.get_rivals
                         if self.portal_manager and self.config.portal_token else None)
            self.rival_manager.start_fetch(self.config.rivals, portal_fetch_fn=portal_fn)

    def _rival_delete(self):
        """選択ライバルを削除"""
        name = self._rival_selected_name()
        if not name:
            return
        self.config.rivals = [r for r in self.config.rivals if r['name'] != name]
        if self.config.save_config() is False:
            return
        self._rival_load_del_combo()
        if self.rival_manager is not None:
            self.rival_manager.delete_cached_rival(name)
        self._update_rival_status()

    def _rival_refetch(self):
        """全ライバルデータを再取得"""
        if self.rival_manager is None:
            return
        self._rival_status_label.setText("取得中...")
        portal_fn = (self.portal_manager.get_rivals
                     if self.portal_manager and self.config.portal_token else None)
        if not self.config.rivals and portal_fn is None:
            self._rival_status_label.setText("未登録")
            return
        self.rival_manager.start_fetch(self.config.rivals, portal_fetch_fn=portal_fn)

    # ── ボタンハンドラ ────────────────────────────────────────────────────────

    def _on_alllog_import(self):
        if self._alllog_worker is not None:
            return
        if not self._can_start_data_job():
            return
        path = self.alllog_path_edit.text().strip()
        if not path or not os.path.isfile(path):
            QMessageBox.warning(self, self.ui.message.warning_title, "有効なファイルを指定してください")
            return
        if self.result_database is None:
            QMessageBox.warning(self, self.ui.message.warning_title, "データベースが初期化されていません")
            return

        self._confirm_and_import_uploaded_scores(path)
        if not self._can_start_data_job():
            return

        self._alllog_import_btn.setEnabled(False)
        self._alllog_cancel_btn.setVisible(True)
        self._alllog_progress.setVisible(True)
        self._alllog_progress.setValue(0)
        self._alllog_status_label.setText("読み込み中...")

        self._alllog_worker = AlllogImportWorker(path, self.result_database)
        self._alllog_worker.progress.connect(self._on_alllog_progress)
        self._alllog_worker.finished.connect(self._on_alllog_finished)
        self._alllog_worker.error.connect(self._on_alllog_error)
        self._alllog_worker.start()

    def _on_alllog_progress(self, current: int, total: int):
        self._alllog_progress.setMaximum(total)
        self._alllog_progress.setValue(current)
        self._alllog_status_label.setText(f"{current} / {total}")

    def _on_alllog_finished(self, registered: int, total: int):
        self._alllog_cancel_btn.setVisible(False)
        self._alllog_progress.setValue(self._alllog_progress.maximum())
        self._alllog_status_label.setText(f"完了: {registered} / {total} 件登録")
        self.import_finished.emit()
        self._release_worker("_alllog_worker")

    def _report_import_failure(self, message):
        jp = self.config.language == "ja"
        unsafe = getattr(self.result_database, "storage_is_unsafe", False) is True
        busy = getattr(self.result_database, "storage_is_busy", False) is True
        if unsafe:
            explanation = ("データベースの復旧に失敗しました。アプリを再起動するまで"
                           "登録・出力・アカウント切替を続行しないでください。"
                           if jp else
                           "Database recovery failed. Do not continue saving results, "
                           "exporting data or switching accounts until the app is restarted.")
        elif busy:
            explanation = ("別のデータベース処理が実行中です。完了してから再試行してください。"
                           if jp else
                           "Another database operation is in progress. Wait for it to finish before retrying.")
        else:
            # The transactional result cache was restored, or an earlier
            # valid partial import completed before an account-binding stop.
            self.import_finished.emit()
            explanation = ("インポートに失敗しました。保存済みデータを確認してください。"
                           if jp else
                           "Import failed. Check the saved results.")
        QMessageBox.critical(self, "エラー" if jp else "Error", f"{explanation}\n{message}")

    def _on_alllog_error(self, msg: str):
        self._alllog_cancel_btn.setVisible(False)
        self._alllog_progress.setVisible(False)
        self._alllog_status_label.setText(f"エラー: {msg}")
        self._report_import_failure(msg)
        self._release_worker("_alllog_worker")

    def _on_alllog_import_cancel(self):
        if self._alllog_worker:
            self._alllog_worker.cancel()
        self._alllog_cancel_btn.setVisible(False)
        self._alllog_status_label.setText("キャンセル中...")

    def _confirm_and_import_uploaded_scores(self, alllog_path: str):
        """alllog.pkl と同じ v1 ルート配下の uploaded_score.pkl を任意で取り込む。"""
        v1_root = os.path.dirname(os.path.abspath(alllog_path))
        uploaded_path = os.path.join(v1_root, 'out', 'uploaded_score.pkl')
        if not os.path.isfile(uploaded_path):
            return

        reply = QMessageBox.question(
            self,
            self.ui.message.confirm_title,
            'v1の out/uploaded_score.pkl が見つかりました。\n'
            'sdvx_helper portal 送信済み履歴も取り込みますか？',
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes or not self._can_start_data_job():
            return

        try:
            imported = load_uploaded_scores_from_path(uploaded_path)
            mng = (self.portal_manager._get_mng() if self.portal_manager else
                   ManageUploadedScores(self.config.portal_history))
            added = mng.merge_and_save(imported)
            QMessageBox.information(
                self,
                self.ui.message.completed_title,
                f'portal 送信済み履歴を取り込みました。\n'
                f'{added} / {len(imported)} 件を追加しました。',
            )
        except Exception as e:
            logger.warning(f'uploaded_score.pkl import failed:\n{traceback.format_exc()}')
            QMessageBox.warning(
                self,
                self.ui.message.warning_title,
                f'uploaded_score.pkl の取り込みに失敗しました:\n{e}',
            )

    def _on_portal_upload_all(self):
        """全プレーログをPortalに送信"""
        if self._portal_upload_worker is not None:
            return
        if not self._can_start_data_job():
            return
        if self.portal_manager is None or self.result_database is None:
            QMessageBox.warning(self, self.ui.message.warning_title,
                                self.ui.portal.upload_no_token)
            return
        token = self._portal_token_edit.text().strip()
        if not token:
            QMessageBox.warning(self, self.ui.message.warning_title,
                                self.ui.portal.upload_no_token)
            return
        paths = getattr(self.config, "account_paths", None)
        if paths is not None and (paths.root / "accounts.json").exists():
            jp = self.config.language == "ja"
            message = ("現在のスコア保存先の全履歴（共有アカウントの記録を含む）を、"
                       "現在入力したPortalアカウントへ送信します。よろしいですか？" if jp else
                       "Upload the entire current score store (including shared account records) to the Portal account entered here?")
            if QMessageBox.question(self, self.ui.message.confirm_title, message) != QMessageBox.Yes:
                return
        if not self._can_start_data_job():
            return
        if token != self.config.portal_token or token != self.portal_manager.token:
            QMessageBox.warning(self, self.ui.message.warning_title,
                                "送信前にPortal設定を保存してください。" if self.config.language == "ja"
                                else "Save Portal settings before uploading.")
            return

        player_name = self._portal_player_name_edit.text().strip() or 'NONAME'
        total_vf = self.result_database.get_total_vf()
        self._portal_upload_btn.setEnabled(False)
        self._portal_status_label.setText(self.ui.portal.upload_status_running)

        self._portal_upload_worker = _PortalUploadAllWorker(
            self.portal_manager,
            self.result_database,
            player_name=player_name,
            volforce=f'{total_vf / 1000:.3f}',
        )
        self._portal_upload_worker.result_ready.connect(
            self._on_portal_upload_finished,
            Qt.QueuedConnection,
        )
        self._portal_upload_worker.finished.connect(
            self._cleanup_portal_upload_worker,
            Qt.QueuedConnection,
        )
        self._portal_upload_worker.start()

    def _on_portal_upload_finished(self, success: bool, detail: str):
        if success:
            self._portal_status_label.setText(detail or self.ui.portal.upload_status_ok)
        else:
            self._portal_status_label.setText(
                self.ui.portal.upload_status_error.format(detail=detail)
            )

    def _cleanup_portal_upload_worker(self):
        self._release_worker("_portal_upload_worker")

    def _on_result_images_import(self):
        if self._img_worker is not None:
            return
        if not self._can_start_data_job():
            return
        path = self.result_image_path_edit.text().strip()
        if not path or not os.path.isdir(path):
            QMessageBox.warning(self, self.ui.message.warning_title, "有効なフォルダを指定してください")
            return
        
        if self.result_database is None or getattr(self.result_database, "song_database", None) is None:
            QMessageBox.warning(self, self.ui.message.warning_title, "認識エンジンが準備できていません")
            return

        self._img_import_btn.setEnabled(False)
        self._img_progress.setVisible(True)
        self._img_progress.setValue(0)
        self._img_status_label.setText("解析中...")
        self._img_cancel_btn.setVisible(True)

        self._img_worker = ImageImportWorker(
            path, self.result_database, prompt_for_unverified=True
        )
        self._img_worker.selection_required.connect(self._on_img_import_selection, Qt.QueuedConnection)
        self._img_worker.progress.connect(self._on_img_import_progress)
        self._img_worker.finished.connect(self._on_img_import_finished)
        self._img_worker.error.connect(self._on_img_import_error)
        self._img_worker.start()

    def _on_img_import_selection(self, plan):
        worker = self.sender()
        if worker is not self._img_worker or worker._cancelled:
            if worker is not None:
                worker.cancel()
            return
        approved = False
        try:
            dialog = _ImageImportSelectionDialog(plan, self.config.language == "ja", self)
            if dialog.exec() == QDialog.Accepted:
                approved = worker.approve_selection(plan, dialog.selected_paths())
        except Exception:
            logger.exception("Image import selection failed")
        finally:
            # An exception, stale request or rejected dialog must wake the
            # waiting worker. It cannot be left blocked during shutdown.
            if not approved:
                worker.cancel()

    def _on_img_import_progress(self, current, total):
        self._img_progress.setMaximum(total)
        self._img_progress.setValue(current)
        self._img_status_label.setText(f"解析中... ({current}/{total})")

    def _on_img_import_finished(self, registered, total):
        self._img_progress.setVisible(False)
        self._img_cancel_btn.setVisible(False)
        self._img_status_label.setText(f"完了: {registered}/{total} 件を登録しました")
        self.import_finished.emit()
        # MainWindow側でデータを再読み込みさせるためにリクエストを飛ばす
        self.result_images_import_requested.emit(self.result_image_path_edit.text().strip())
        self._release_worker("_img_worker")

    def _on_img_import_error(self, message):
        self._img_progress.setVisible(False)
        self._img_cancel_btn.setVisible(False)
        self._img_status_label.setText(f"エラー: {message}")
        self._report_import_failure(message)
        self._release_worker("_img_worker")

    def _on_result_images_import_cancel(self):
        if self._img_worker:
            self._img_worker.cancel()
            self._img_status_label.setText("キャンセル中...")
            self._img_cancel_btn.setEnabled(False)

    def _on_v1_settings_rivals_import(self):
        path = self.v1_settings_path_edit.text().strip()
        if not path or not os.path.isfile(path):
            QMessageBox.warning(
                self,
                self.ui.message.warning_title,
                "有効な settings.json を指定してください",
            )
            return

        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except UnicodeDecodeError:
            try:
                with open(path, 'r', encoding='cp932') as f:
                    data = json.load(f)
            except Exception as e:
                QMessageBox.critical(
                    self,
                    self.ui.message.error_title,
                    f"settings.json の読み込みに失敗しました:\n{e}",
                )
                return
        except Exception as e:
            QMessageBox.critical(
                self,
                self.ui.message.error_title,
                f"settings.json の読み込みに失敗しました:\n{e}",
            )
            return

        if not isinstance(data, dict):
            QMessageBox.warning(
                self,
                self.ui.message.warning_title,
                "settings.json のフォーマットが不正です",
            )
            return

        names = data.get('rival_names')
        urls = data.get('rival_googledrive')
        if not isinstance(names, list) or not isinstance(urls, list):
            QMessageBox.warning(
                self,
                self.ui.message.warning_title,
                "rival_names / rival_googledrive が見つかりません",
            )
            return

        existing_names = {
            str(r.get('name', '')).strip()
            for r in self.config.rivals
            if isinstance(r, dict)
        }
        existing_urls = {
            str(r.get('url', '')).strip()
            for r in self.config.rivals
            if isinstance(r, dict)
        }

        imported = 0
        skipped = 0
        for name_raw, url_raw in zip(names, urls):
            name = str(name_raw).strip()
            url = str(url_raw).strip()
            if not name or not url:
                skipped += 1
                continue
            if name in existing_names or url in existing_urls:
                skipped += 1
                continue
            self.config.rivals.append({'name': name, 'url': url, 'enabled': True})
            existing_names.add(name)
            existing_urls.add(url)
            imported += 1

        if len(names) != len(urls):
            skipped += abs(len(names) - len(urls))

        if imported <= 0:
            self._v1_settings_status_label.setText(
                f"追加なし: {skipped} 件スキップ"
            )
            QMessageBox.information(
                self,
                self.ui.message.info_title,
                "追加できるライバルはありませんでした",
            )
            return

        self.config.save_config()
        self._rival_load_del_combo()
        self._v1_settings_status_label.setText(
            f"完了: {imported} 件追加 / {skipped} 件スキップ"
        )

        if self.rival_manager is not None:
            self._rival_status_label.setText("取得中...")
            portal_fn = (self.portal_manager.get_rivals
                         if self.portal_manager and self.config.portal_token else None)
            self.rival_manager.start_fetch(self.config.rivals, portal_fetch_fn=portal_fn)
        else:
            self._update_rival_status()

        QMessageBox.information(
            self,
            self.ui.message.completed_title,
            f"ライバル一覧を取り込みました。\n"
            f"{imported} 件追加 / {skipped} 件スキップ",
        )

    # ── 設定読み書き ─────────────────────────────────────────────────────────

    def load_config_values(self):
        """設定値をUIに反映"""
        self.keep_on_top_check.setChecked(self.config.keep_on_top)
        self.include_prerelease_updates_check.setChecked(self.config.include_prerelease_updates)
        self.autoload_offset_spin.setValue(self.config.autoload_offset)
        self.websocket_data_port_edit.setText(str(self.config.websocket_data_port))
        self.mobile_score_server_enabled_check.setChecked(
            bool(getattr(self.config, 'mobile_score_server_enabled', False))
        )
        self.result_image_cache_enabled_check.setChecked(self.config.result_image_cache_enabled)
        self.mobile_score_server_port_edit.setText(
            str(getattr(self.config, 'mobile_score_server_port', 8787))
        )

        self._load_mobile_score_server_interfaces()
        self.developer_api_enabled_check.setChecked(self.config.developer_api_enabled)
        self.developer_api_port_spin.setValue(self.config.developer_api_port)

        self.image_save_path_edit.setText(self.config.image_save_path)
        if getattr(self.config, 'image_path_overridden', False):
            self.image_save_path_edit.setReadOnly(True)
            self.image_save_path_edit.setToolTip(
                'アカウント管理で設定された保存先です。' if self.config.language == 'ja'
                else 'This path is overridden by the account manager.')
        self.autosave_image_check.setChecked(self.config.autosave_image)
        self.autosave_result_info_area_only_check.setChecked(
            getattr(self.config, 'autosave_result_info_area_only', False)
        )
        self.save_result_rivals_check.setChecked(self.config.save_result_rivals)
        self.autosave_updated_score_only_check.setChecked(
            getattr(self.config, 'autosave_updated_score_only', False)
        )
        self.summary_updated_results_only_check.setChecked(
            getattr(self.config, 'summary_updated_results_only', False)
        )
        try:
            summary_min_rows = int(getattr(self.config, 'summary_min_rows', 15))
        except Exception:
            summary_min_rows = 15
        self.summary_min_rows_spin.setValue(max(0, min(1000, summary_min_rows)))
        try:
            summary_bg_alpha = int(getattr(self.config, 'summary_bg_alpha', 200))
        except Exception:
            summary_bg_alpha = 200
        self.summary_bg_alpha_spin.setValue(max(0, min(255, summary_bg_alpha)))
        save_summary_on_exit = getattr(self.config, 'save_summary_on_exit', False)
        self.save_summary_on_exit_check.setChecked(save_summary_on_exit)
        if getattr(self.config, 'summary_exit_filename', 'datetime') == 'date':
            self.summary_exit_filename_date_radio.setChecked(True)
        else:
            self.summary_exit_filename_datetime_radio.setChecked(True)
        self._update_summary_exit_filename_enabled(save_summary_on_exit)
        if getattr(self.config, 'image_save_format', 'png') == 'jpg':
            self.image_format_jpg_radio.setChecked(True)
        else:
            self.image_format_png_radio.setChecked(True)
        self.csv_export_path_edit.setText(self.config.csv_export_path)

        capture_method = getattr(self.config, 'capture_method', 'direct_window')
        method_id = {'direct_window': 0, 'obs_websocket': 1, 'spout': 2}
        self.capture_method_group.button(method_id.get(capture_method, 0)).setChecked(True)
        self.spout_sender_edit.setText(self.config.spout_sender_name)

        self.direct_capture_all_monitors_check.setChecked(
            bool(getattr(self.config, 'direct_capture_all_monitors', False))
        )
        self._update_direct_capture_option_enabled()

        orient_map = {None: 0, 'top_up': 1, 'top_right': 2, 'top_left': 3}
        btn_id = orient_map.get(self.config.screen_orientation_override, 0)
        btn = self.orientation_group.button(btn_id)
        if btn:
            btn.setChecked(True)

        self._rival_load_del_combo()
        self._update_rival_status()

        self.overlay_enabled_check.setChecked(self.config.game_overlay_enabled)
        self.overlay_song_history_check.setChecked(self.config.game_overlay_song_history)
        self.overlay_rivals_check.setChecked(self.config.game_overlay_rivals)
        self.overlay_today_results_check.setChecked(self.config.game_overlay_today_results)

        self._portal_token_edit.setText(self.config.portal_token)
        self._portal_player_name_edit.setText(self.config.player_name)

    def _load_mobile_score_server_interfaces(self):
        selected = self.config.mobile_score_server_interface
        combo = self.mobile_score_server_interface_combo
        combo.clear()
        combo.addItem(self.ui.feature.mobile_score_server_interface_auto, "")
        for nic in get_local_ipv4_interfaces():
            combo.addItem(f"{nic.label} ({nic.address})", nic.name)

        index = combo.findData(selected)
        if index < 0:
            combo.addItem(
                f"{selected} ({self.ui.feature.mobile_score_server_interface_missing})",
                selected,
            )
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def accept(self):
        """OKボタン: UIから設定値を取得して保存"""
        if self._wait_for_workers():
            return
        self.config.keep_on_top = self.keep_on_top_check.isChecked()
        self.config.include_prerelease_updates = self.include_prerelease_updates_check.isChecked()
        self.config.autoload_offset = self.autoload_offset_spin.value()
        self.config.developer_api_enabled = self.developer_api_enabled_check.isChecked()
        self.config.developer_api_port = self.developer_api_port_spin.value()

        try:
            port = int(self.websocket_data_port_edit.text())
            if 1000 <= port <= 65535:
                self.config.websocket_data_port = port
        except ValueError:
            pass

        self.config.mobile_score_server_interface = self.mobile_score_server_interface_combo.currentData() or ""
        self.config.result_image_cache_enabled = self.result_image_cache_enabled_check.isChecked()
        self.config.mobile_score_server_enabled = (
            self.mobile_score_server_enabled_check.isChecked()
        )
        try:
            port = int(self.mobile_score_server_port_edit.text())
            if 1000 <= port <= 65535:
                self.config.mobile_score_server_port = port
        except ValueError:
            pass

        if not getattr(self.config, 'image_path_overridden', False):
            self.config.image_save_path = self.image_save_path_edit.text()
        self.config.autosave_image = self.autosave_image_check.isChecked()
        self.config.autosave_result_info_area_only = (
            self.autosave_result_info_area_only_check.isChecked()
        )
        self.config.save_result_rivals = self.save_result_rivals_check.isChecked()
        self.config.autosave_updated_score_only = (
            self.autosave_updated_score_only_check.isChecked()
        )
        self.config.summary_updated_results_only = (
            self.summary_updated_results_only_check.isChecked()
        )
        self.config.summary_min_rows = self.summary_min_rows_spin.value()
        self.config.summary_bg_alpha = self.summary_bg_alpha_spin.value()
        self.config.save_summary_on_exit = (
            self.save_summary_on_exit_check.isChecked()
        )
        self.config.summary_exit_filename = (
            'date'
            if self.summary_exit_filename_group.checkedId() == 1
            else 'datetime'
        )
        self.config.image_save_format = (
            'jpg'
            if self.image_format_group.checkedId() == 1
            else 'png'
        )
        self.config.csv_export_path = self.csv_export_path_edit.text()
        self.config.capture_method = {
            0: 'direct_window', 1: 'obs_websocket', 2: 'spout',
        }.get(self.capture_method_group.checkedId(), 'direct_window')
        self.config.spout_sender_name = self.spout_sender_edit.text().strip() or 'Spout_OBS_Filter'

        self.config.direct_capture_all_monitors = self.direct_capture_all_monitors_check.isChecked()

        orient_map = {0: None, 1: 'top_up', 2: 'top_right', 3: 'top_left'}
        self.config.screen_orientation_override = orient_map.get(
            self.orientation_group.checkedId(), None
        )

        self.config.game_overlay_enabled = self.overlay_enabled_check.isChecked()
        self.config.game_overlay_song_history = self.overlay_song_history_check.isChecked()
        self.config.game_overlay_rivals = self.overlay_rivals_check.isChecked()
        self.config.game_overlay_today_results = self.overlay_today_results_check.isChecked()

        self.config.portal_token = self._portal_token_edit.text().strip()
        self.config.player_name  = self._portal_player_name_edit.text().strip()
        if self.config.save_config() is False:
            QMessageBox.warning(self, self.ui.message.warning_title,
                                "設定の保存に失敗しました。" if self.config.language == "ja"
                                else "Could not save settings.")
            return
        if self.portal_manager is not None:
            changed = self.portal_manager.token != self.config.portal_token
            excluded = self.portal_manager.update_token(
                self.config.portal_token, history_path=self.config.portal_history)
            if self.rival_manager is not None:
                self.rival_manager.bind_portal(
                    self.config.portal_rival_epoch, bool(self.config.portal_token))
            if changed and self.result_database is not None and self.result_database.ws_server is not None:
                self.result_database.ws_server.clear_portal_rivals()
            if excluded:
                QMessageBox.information(
                    self, "Portal",
                    (f"トークンを変更したため、変更前の未送信記録 {excluded} 件は終了時に送信しません。"
                     "ローカルの記録は残ります。" if self.config.language == "ja" else
                     f"Portal token changed. {excluded} pending result(s) from before the change "
                     "will not be uploaded on exit. Your local scores are unchanged."))
        logger.info("設定を保存しました")
        super().accept()
