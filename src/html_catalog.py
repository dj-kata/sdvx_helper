"""OBSブラウザソースに使う同梱HTMLを一覧表示する。"""

from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QDrag
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout

_TEMPLATES = (
    ("history_cursong.html", "単曲ログ", "Song history", 2176, 1424),
    ("rival.html", "ライバル欄", "Rival ranking", 2480, 560),
    ("today_result.html", "当日のプレーログ", "Today's results", 1200, 720),
    ("nowplaying_v2.html", "曲情報", "Now playing", 1200, 500),
    ("nowplaying_v1.html", "曲情報 (v1)", "Now playing (v1)", 1200, 500),
    ("sdvx_stats.html", "統計", "Statistics", 1920, 1080),
    ("total_vf_v2.html", "VOLFORCE", "VOLFORCE", 1200, 500),
    ("left_extra.html", "配信用サイドパネル", "Stream side panel", 656, 1080),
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
        self.resize(690, 420)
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
        self.templates.setCurrentItem(self.templates.topLevelItem(0))
        for column in range(3):
            self.templates.resizeColumnToContents(column)
        self.templates.itemDoubleClicked.connect(self.open_template)
        layout.addWidget(self.templates)

        copy_button = QPushButton("ファイルパスをコピー" if japanese else "Copy file path")
        copy_button.clicked.connect(self.copy_path)
        layout.addWidget(copy_button)

    def open_template(self):
        if path := self.templates.selected_path():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def copy_path(self):
        if path := self.templates.selected_path():
            QApplication.clipboard().setText(path)
