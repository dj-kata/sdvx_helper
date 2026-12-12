"""ゲームを止めずに確認するための補助画面。"""
from datetime import datetime
import json
from pathlib import Path
import time
from types import SimpleNamespace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QMenu,
    QMessageBox, QPushButton, QSystemTrayIcon, QVBoxLayout, QStyle, QPlainTextEdit,
)

from src.classes import detect_mode, difficulty
from src.game_overlay_panels import draw_overlay_panels, overlay_panels
from src.maintenance import portable_settings, read_settings


def create_tray(window):
    icon = QIcon("src/icon.ico")
    if icon.isNull():
        icon = window.style().standardIcon(QStyle.SP_ComputerIcon)
    tray = QSystemTrayIcon(icon, window)
    tray.setToolTip("SDVX Helper")
    menu = QMenu(window)

    def restore():
        window.showNormal()
        window.raise_()
        window.activateWindow()
        tray.hide()

    menu.addAction("SDVX Helper", restore)
    def quit_app():
        restore()
        window.close()

    menu.addAction(window.ui.menu.exit, quit_app)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: restore() if reason == QSystemTrayIcon.Trigger else None)
    return tray


def minimize(window):
    if QSystemTrayIcon.isSystemTrayAvailable():
        window.tray.show()
        window.hide()
    else:
        window.showMinimized()


def qr(window):
    import cv2
    window.update_mobile_score_url()
    if not window.mobile_url:
        return
    matrix = cv2.QRCodeEncoder_create().encode(window.mobile_url)
    matrix = cv2.copyMakeBorder(matrix, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    size = matrix.shape[0]
    image = QImage(matrix.data, size, size, matrix.strides[0], QImage.Format_Grayscale8)
    box = QMessageBox(window)
    box.setWindowTitle("QR")
    box.setText(window.mobile_url)
    box.setIconPixmap(QPixmap.fromImage(image).scaled(size * 8, size * 8))
    box.exec()


def diagnostics(window):
    dialog = QDialog(window)
    dialog.setWindowTitle("キャプチャ診断")
    layout = QVBoxLayout(dialog)
    preview = QLabel()
    preview.setFixedSize(360, 416)
    preview.setAlignment(Qt.AlignCenter)
    status = QLabel()
    status.setTextFormat(Qt.PlainText)
    status.setWordWrap(True)
    status.setFixedWidth(360)
    layout.addWidget(preview)
    layout.addWidget(status)

    def refresh():
        raw = window.obs_manager.screen
        reader = window.screen_reader
        times = window.frame_times
        if raw is None or not times or time.monotonic() - times[-1] > 2:
            preview.clear()
            status.setText(f"画面取得待ち\n{window.obs_manager.get_status()[0]}")
            return
        img = reader.corrected_screen.copy()
        img.thumbnail((360, 416))
        rgb = img.convert("RGB")
        preview.setPixmap(QPixmap.fromImage(QImage(rgb.tobytes(), *rgb.size, rgb.width * 3, QImage.Format_RGB888)))
        fps = (len(times) - 1) / max(0.001, times[-1] - times[0])
        data = window.frame_data
        overlay = window.game_overlay
        reason = "無効"
        if window.config.game_overlay_enabled:
            reason = "表示中" if overlay.isVisible() else overlay._last_hidden_reason or "表示待ち"
        status.setText(
            f"{window.config.capture_method}  {raw.width}×{raw.height}  {reader.get_orientation()}\n"
            f"取得 {window.capture_ms:.1f} ms   {fps:.1f} FPS   {window.current_mode.name}\n"
            f"{data.get('title') or '—'}  {data.get('difficulty') or ''}\n"
            f"Score {data.get('score', '—')}   EX {data.get('exscore', '—')}\n"
            f"Overlay  {reason}"
        )

    timer = QTimer(dialog)
    timer.timeout.connect(refresh)
    timer.start(250)
    refresh()
    dialog.exec()
    timer.stop()
    dialog.deleteLater()


def pending_dialog(window):
    dialog = QDialog(window)
    dialog.setWindowTitle("未認識リザルト")
    layout = QVBoxLayout(dialog)
    rows = QListWidget()
    picture = QLabel()
    picture.setAlignment(Qt.AlignCenter)
    title = QComboBox()
    title.setEditable(True)
    title.setInsertPolicy(QComboBox.NoInsert)
    title.addItems(window.song_database.titles())
    title.completer().setFilterMode(Qt.MatchContains)
    diff = QComboBox()
    diff.addItems([str(d) for d in difficulty])
    register = QPushButton("選択した譜面に登録")
    retry = QPushButton("全件を再スキャン")
    for widget in (rows, picture, title, diff, register, retry):
        layout.addWidget(widget)
    pending = window.pending
    keys = []

    def select(index):
        register.setEnabled(index >= 0)
        picture.clear()
        title.setCurrentIndex(-1)
        if index < 0:
            return
        row = pending.get(keys[index])
        if row is None:
            register.setEnabled(False)
            return
        pix = QPixmap()
        if pix.loadFromData(row["jacket"]):
            picture.setPixmap(pix.scaled(180, 180, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        diff.setCurrentIndex(difficulty[row["diff"]].value if row["diff"] else -1)

    def reload():
        stamps = pending.timestamps()
        if stamps == keys:
            return
        rows.clear()
        keys[:] = stamps
        for stamp in keys:
            row = pending.get(stamp)
            rows.addItem(f"{datetime.fromtimestamp(stamp):%Y-%m-%d %H:%M:%S}   "
                         f"{row['score']}   EX {row['exscore']}   {row['lamp']}")
        rows.setCurrentRow(0)

    def submit():
        index = rows.currentRow()
        if index < 0 or diff.currentIndex() < 0:
            return
        name = title.currentText()
        chart = difficulty(diff.currentIndex())
        if not window.song_database.has_chart(name, chart):
            QMessageBox.warning(dialog, "SDVX Helper", "曲名と難易度を確認してください。")
            return
        stamp = keys[index]
        if QMessageBox.question(dialog, "登録", f"{name} [{chart}] に登録しますか？") == QMessageBox.Yes:
            if pending.resolve(stamp, window.song_database, name, chart):
                window.refresh_pending()
            reload()

    rows.currentRowChanged.connect(select)
    register.clicked.connect(submit)
    retry.clicked.connect(window.rescan)
    register.setEnabled(False)
    timer = QTimer(dialog)
    timer.timeout.connect(reload)
    timer.start(1000)
    reload()
    dialog.exec()
    timer.stop()
    dialog.deleteLater()


def overlay_preview(parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("オーバーレイ表示例")
    layout = QHBoxLayout(dialog)
    config = SimpleNamespace(
        game_overlay_rivals=parent.overlay_rivals_check.isChecked(),
        game_overlay_song_history=parent.overlay_song_history_check.isChecked(),
        game_overlay_today_results=parent.overlay_today_results_check.isChecked(),
    )
    item = dict(title="Sample", date="12/12 12:00", score=9812345, exscore=3456, lamp=2, lv=18)
    song = dict(item, items=[item] * 4, best_score=item["score"], best_ex=item["exscore"],
                best_lamp=2, difficulty="EXH", rival_items=[
                    dict(item, player="RIVAL", rank=1, diff=17000),
                    dict(item, player="YOU", rank=2, is_me=True, diff=0)])
    for mode, label in ((detect_mode.select, "選曲"), (detect_mode.result, "リザルト")):
        canvas = QPixmap(1080, 1920)
        canvas.fill("#263143")
        with QPainter(canvas) as painter:
            draw_overlay_panels(painter, overlay_panels(mode, config, song, [item] * 3))
        view = QLabel()
        view.setPixmap(canvas.scaledToHeight(min(640, parent.screen().availableGeometry().height() - 140),
                                            Qt.SmoothTransformation))
        column = QVBoxLayout()
        column.addWidget(QLabel(label))
        column.addWidget(view)
        layout.addLayout(column)
    dialog.exec()
    dialog.deleteLater()


def transfer(window, importing):
    choose = QFileDialog.getOpenFileName if importing else QFileDialog.getSaveFileName
    filename, _ = choose(window, "設定の移行", "sdvx-settings.json", "JSON (*.json)")
    if not filename:
        return
    config = window.config
    try:
        if importing:
            changes = read_settings(filename, config)
            if QMessageBox.question(window, "設定", f"{len(changes)} 項目の設定を上書きしますか？") != QMessageBox.Yes:
                return
            vars(config).update(changes)
            config.save_config()
            window._apply_config_changes()
            QMessageBox.information(window, "設定", "一部の設定は再起動後に反映されます。")
        else:
            if Path(filename).resolve() == Path(config._config_file).resolve():
                raise ValueError("config.json 以外の場所を指定してください。")
            Path(filename).write_text(json.dumps(portable_settings(config), ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    except (OSError, ValueError, TypeError) as exc:
        QMessageBox.warning(window, "設定", str(exc))


def confirm_update(window, updater, version):
    """Qtのイベント処理を続け、確認中もプレーを記録する。"""
    dialog = QDialog(window)
    dialog.setWindowTitle("アップデート確認")
    dialog.resize(620, 440)
    layout = QVBoxLayout(dialog)
    kind = "プレリリース版" if updater.last_release_is_prerelease else "正式版"
    header = QLabel()
    header.setTextFormat(Qt.PlainText)
    header.setText(f"新しい{kind} {version} が利用可能です（現在 {updater.current_version}）")
    layout.addWidget(header)
    notes = QPlainTextEdit()
    notes.setReadOnly(True)
    notes.setPlainText(updater.last_release_notes or "リリースノートはありません。")
    layout.addWidget(notes)
    buttons = QHBoxLayout()
    layout.addLayout(buttons)
    for label, action in (("GitHubで開く", updater.open_release_page),
                          ("今すぐ更新", dialog.accept), ("キャンセル", dialog.reject)):
        button = QPushButton(label)
        button.clicked.connect(action)
        buttons.addWidget(button)
    button.setDefault(True)
    accepted = dialog.exec() == QDialog.Accepted
    dialog.deleteLater()
    return accepted
