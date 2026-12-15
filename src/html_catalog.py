"""OBSブラウザソースに使う同梱HTMLを一覧表示する。"""

from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QDrag, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

_TEMPLATES = (
    ("history_cursong.html", "単曲ログ", "Song history", 2176, 1424),
    ("rival.html", "ライバル欄", "Rival ranking", 2480, 560),
    ("today_result.html", "当日のプレーログ", "Today's results", 1200, 720),
    ("nowplaying_v2.html", "曲情報", "Now playing", 1200, 500),
    ("nowplaying_v1.html", "曲情報 (v1)", "Now playing (v1)", 780, 950),
    ("sdvx_stats.html", "統計", "Statistics", 1920, 1080),
    ("total_vf_v2.html", "VOLFORCE", "VOLFORCE", 1200, 1000),
    ("left_extra.html", "配信用サイドパネル", "Stream side panel", 1200, 500),
    ("whole_layout_1.html", "配信レイアウト 1", "Stream layout 1", 1920, 1080),
    ("whole_layout_2.html", "配信レイアウト 2", "Stream layout 2", 1920, 1080),
)


class TemplateList(QTreeWidget):
    def selected_path(self):
        item = self.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def startDrag(self, supported_actions):
        path = self.selected_path()
        if path:
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(path)])
            drag = QDrag(self)
            drag.setMimeData(mime)
            drag.exec(Qt.CopyAction)


class HtmlCatalog(QDialog):
    def __init__(self, parent=None, *, japanese=True):
        super().__init__(parent)
        self.setWindowTitle("OBSテンプレート" if japanese else "OBS templates")
        self.resize(960, 460)
        self.japanese = japanese
        layout = QVBoxLayout(self)
        hint = QLabel(
            "OBSのシーンに行をドラッグするか、ブラウザソースのローカルファイルにパスを指定してください。"
            if japanese else
            "Drag a row onto an OBS scene, or set the path as a browser source local file."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.templates = TemplateList()
        self.templates.setDragEnabled(True)
        self.templates.setRootIsDecorated(False)
        self.templates.setHeaderLabels(
            ["表示内容", "ファイル", "推奨サイズ"] if japanese
            else ["View", "File", "Suggested size"]
        )
        for filename, ja, en, width, height in _TEMPLATES:
            path = Path("template", filename).resolve()
            if path.is_file():
                item = QTreeWidgetItem([ja if japanese else en, filename, f"{width} × {height}"])
                item.setData(0, Qt.UserRole, str(path))
                self.templates.addTopLevelItem(item)
        for column in range(3):
            self.templates.resizeColumnToContents(column)
        self.templates.itemDoubleClicked.connect(self.open_template)
        content = QHBoxLayout()
        content.addWidget(self.templates, 1)
        preview_panel = QVBoxLayout()
        heading = QLabel("プレビュー（サンプル）" if japanese else "Preview (sample)")
        preview_panel.addWidget(heading)
        self.preview = QLabel()
        self.preview.setFixedSize(400, 300)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setWordWrap(True)
        self.preview.setStyleSheet("background: #181b23; color: #f4f6fa; border-radius: 5px;")
        preview_panel.addWidget(self.preview)
        preview_panel.addStretch(1)
        content.addLayout(preview_panel)
        layout.addLayout(content, 1)

        self.templates.currentItemChanged.connect(self.update_preview)
        self.templates.setCurrentItem(self.templates.topLevelItem(0))
        if self.templates.currentItem() is None:
            self.update_preview()

        copy_button = QPushButton("ファイルパスをコピー" if japanese else "Copy file path")
        copy_button.clicked.connect(self.copy_path)
        layout.addWidget(copy_button)

    def update_preview(self):
        self.preview.clear()
        path = self.templates.selected_path()
        if path:
            html_path = Path(path)
            preview_path = html_path.parent / "thumbnails" / f"{html_path.stem}.png"
            if preview_path.is_file():
                pixmap = QPixmap(str(preview_path))
                if not pixmap.isNull():
                    self.preview.setPixmap(pixmap.scaled(
                        self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    ))
                    self.preview.setAccessibleName(
                        self.templates.currentItem().text(0) + " — " +
                        ("サンプル画像" if self.japanese else "sample image")
                    )
                    return
        text = "プレビュー画像はありません" if self.japanese else "No preview image available"
        self.preview.setText(text)
        self.preview.setAccessibleName(text)

    def open_template(self):
        if path := self.templates.selected_path():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def copy_path(self):
        if path := self.templates.selected_path():
            QApplication.clipboard().setText(path)
