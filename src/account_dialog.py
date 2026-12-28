"""Staged account editor: this module never opens or changes score data."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.accounts import AccountError, DEFAULT_ID


def restart_prompt(name, japanese):
    return (f"アカウント『{name}』の設定を適用します。\n設定を保存してアプリケーションを自動で再起動します。よろしいですか？"
            if japanese else
            f"Apply the settings for account “{name}”?\nThe application will save settings and restart automatically.")


def confirm_restart(parent, name, japanese):
    box = QMessageBox(parent)
    box.setWindowTitle("アカウント" if japanese else "Account")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(restart_prompt(name, japanese))
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


class _Localized:
    def tr_text(self, japanese, english):
        return japanese if self.japanese else english

    def _message(self, text, confirmation=False):
        # Account names are user supplied, not HTML.
        box = QMessageBox(self)
        box.setWindowTitle(self.windowTitle())
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        if confirmation:
            box.setIcon(QMessageBox.Icon.Question)
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.setDefaultButton(QMessageBox.StandardButton.No)
            return box.exec() == QMessageBox.StandardButton.Yes
        box.setIcon(QMessageBox.Icon.Warning)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def _warning(self, text):
        self._message(text)

    def _confirm(self, text):
        return self._message(text, confirmation=True)

    def _label(self, text):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label


class _AccountEditor(QDialog, _Localized):
    def __init__(self, accounts, account_id, japanese, parent=None):
        super().__init__(parent)
        self.japanese = japanese
        self.accounts = accounts
        self.account_id = account_id
        self.profile = accounts.profiles.get(account_id)
        self.result_profile = None
        t = self.tr_text
        self.setWindowTitle(t("アカウント登録・編集", "Add / edit account"))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.name = QLineEdit(self.profile.name if self.profile else "")
        self.name.setMaxLength(100)
        form.addRow(t("表示名", "Display name"), self.name)

        self.color = self.profile.color if self.profile else "#3976ad"
        self.color_button = QPushButton()
        self._display_color()
        self.color_button.clicked.connect(self._choose_color)
        form.addRow(t("表示色", "Display color"), self.color_button)

        self.image_path = QLineEdit(self.profile.image_path if self.profile else "")
        self.image_path.setPlaceholderText(t("未指定：共通設定", "Blank: common setting"))
        browse = QPushButton(t("参照", "Browse"))
        browse.clicked.connect(self._browse)
        path_row = QHBoxLayout()
        path_row.addWidget(self.image_path, 1)
        path_row.addWidget(browse)
        path_container = QWidget()
        path_container.setLayout(path_row)
        form.addRow(t("画像保存先", "Image save directory"), path_container)

        self.store = QComboBox()
        self.store.addItem(t("専用のスコアデータ", "Own score data"), None)
        # Pick one representative of each distinct actual store. If the
        # owner borrows another store, its own store may still have peers.
        representatives = {}
        for peer in accounts.profiles.values():
            if peer.id == account_id or peer.store_id == account_id:
                continue
            if peer.store_id not in representatives or peer.id == peer.store_id:
                representatives[peer.store_id] = peer
        for store_id, peer in representatives.items():
            owner = accounts.profiles[store_id]
            names = ", ".join(p.name for p in accounts.profiles.values()
                              if p.store_id == store_id and p.id != account_id)
            label = t("共有：", "Shared: ") + owner.name
            if peer.id != store_id or names != owner.name:
                label += t("（使用中：", " (used by: ") + names + t("）", ")")
            self.store.addItem(label, peer.id)
        if self.profile and self.profile.store_id != account_id:
            peer = representatives.get(self.profile.store_id)
            if peer is None:
                # Sole borrower of a retained store; its owner now uses a
                # different store. Preserve the existing relationship on
                # metadata-only edits without accidentally following owner.
                owner = accounts.profiles[self.profile.store_id]
                self.store.addItem(t("現在の共有先を維持：", "Keep current shared store: ")
                                   + owner.name, account_id)
            peer_id = peer.id if peer else account_id
            self.store.setCurrentIndex(self.store.findData(peer_id, Qt.ItemDataRole.UserRole))
        if account_id == DEFAULT_ID:
            self.store.setEnabled(False)
        form.addRow(t("スコア保存先", "Score storage"), self.store)
        layout.addWidget(self._label(t(
            "共有先のアカウントとはスコアの登録・編集・削除が相互に反映されます。"
            "ライバル情報・プレイヤー名・Portal認証情報と送信履歴も共有されます。",
            "Adding, editing or deleting scores affects all accounts using the same "
            "store. Rival data, player name, Portal credentials and upload history are also shared."
        )))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _display_color(self):
        self.color_button.setText(self.color)
        color = QColor(self.color)
        foreground = "#000000" if color.lightness() >= 128 else "#ffffff"
        self.color_button.setStyleSheet(f"background-color: {color.name()}; color: {foreground};")

    def _choose_color(self):
        value = QColorDialog.getColor(QColor(self.color), self)
        if value.isValid():
            self.color = value.name()
            self._display_color()

    def _browse(self):
        directory = QFileDialog.getExistingDirectory(self, self.tr_text(
            "画像保存先の選択", "Choose image directory"), self.image_path.text())
        if directory:
            self.image_path.setText(directory)

    def accept(self):
        t = self.tr_text
        staged = self.accounts.copy()
        share_with = self.store.currentData()
        if self.account_id == DEFAULT_ID:
            share_with = None
        args = (self.name.text(), self.color, self.image_path.text(), share_with)
        try:
            result = staged.add(*args) if self.profile is None else staged.edit(self.account_id, *args)
        except AccountError as exc:
            self._warning(t("設定を登録できません：", "Cannot register account: ") + str(exc))
            return
        if self.profile and result.store_id != self.profile.store_id:
            if not self._confirm(t(
                "スコア保存先を変更しますか？元のデータは保持されますが、"
                "変更後の画面には表示されなくなります。自動コピーや統合は行いません。",
                "Change score storage? Previous data is retained but will no longer "
                "be shown by this account. Scores will not be copied or merged."
            )):
                return
        self.accounts = staged
        self.result_profile = result
        super().accept()


class AccountDialog(QDialog, _Localized):
    """Edit an isolated copy of the registry and nominate the next active ID.

    Only the caller can persist the accepted snapshot and restart.
    """
    def __init__(self, accounts, japanese=True, parent=None):
        super().__init__(parent)
        self.japanese = japanese
        self.accounts = accounts.copy()
        self._original_active_id = accounts.active_id
        self._original_active = accounts.active
        t = self.tr_text
        self.setWindowTitle(t("アカウント管理", "Manage accounts"))
        self.resize(680, 360)
        layout = QVBoxLayout(self)
        layout.addWidget(self._label(t(
            "編集内容はOKで確定します。使用中のアカウントの変更・切替時は自動で再起動します。",
            "Apply changes with OK. Changing or switching the active account automatically restarts the app."
        )))
        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels([
            t("表示名", "Display name"), t("スコア保存先", "Score storage"),
            t("画像保存先", "Image directory"), t("選択中", "Active"),
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemDoubleClicked.connect(lambda _item: self.edit_selected())
        layout.addWidget(self.table)
        row = QHBoxLayout()
        self.add_button = QPushButton(t("追加", "Add"))
        self.edit_button = QPushButton(t("編集", "Edit"))
        self.delete_button = QPushButton(t("削除", "Delete"))
        self.switch_button = QPushButton(t("このアカウントに切替", "Switch to this account"))
        for widget, slot in ((self.add_button, self.add_account),
                             (self.edit_button, self.edit_selected),
                             (self.delete_button, self.delete_selected),
                             (self.switch_button, self.switch_selected)):
            row.addWidget(widget)
            widget.clicked.connect(slot)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh(self.accounts.active_id)

    @property
    def selected_id(self):
        return self.accounts.active_id

    @property
    def selected_account_id(self):
        return self.selected_id

    @property
    def result_accounts(self):
        return self.accounts

    def _highlighted_id(self):
        item = self.table.item(self.table.currentRow(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _refresh(self, selected=None):
        t = self.tr_text
        self.table.setRowCount(0)
        for row, p in enumerate(self.accounts.profiles.values()):
            self.table.insertRow(row)
            name = QTableWidgetItem(p.name)
            name.setData(Qt.ItemDataRole.UserRole, p.id)
            color = QColor(p.color)
            name.setBackground(color)
            name.setForeground(QColor("#000000" if color.lightness() >= 128 else "#ffffff"))
            self.table.setItem(row, 0, name)
            store = (t("専用", "Own") if p.store_id == p.id else
                     t("共有：", "Shared: ") + self.accounts.profiles[p.store_id].name)
            for col, value in enumerate((store,
                    p.image_path or t("共通設定", "Common setting"),
                    t("✓", "✓") if p.id == self.accounts.active_id else ""), 1):
                self.table.setItem(row, col, QTableWidgetItem(value))
            if p.id == selected:
                self.table.selectRow(row)
        self.table.resizeColumnsToContents()

    def _open_editor(self, account_id):
        editor = _AccountEditor(self.accounts, account_id, self.japanese, self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self.accounts = editor.accounts
            self._refresh(editor.result_profile.id)

    def add_account(self):
        self._open_editor(None)

    def edit_selected(self):
        account_id = self._highlighted_id()
        if account_id is not None:
            self._open_editor(account_id)

    def delete_selected(self):
        account_id = self._highlighted_id()
        if account_id is None:
            return
        t = self.tr_text
        if account_id in (DEFAULT_ID, self._original_active_id, self.accounts.active_id):
            self._warning(t("default と使用中のアカウントは削除できません。",
                            "The default and active accounts cannot be deleted."))
            return
        blocked_by = [p.name for p in self.accounts.profiles.values()
                      if p.store_id == account_id and p.id != account_id]
        if blocked_by:
            self._warning(t("このスコア保存先を使用中のアカウント：",
                            "Accounts using this score store: ") + ", ".join(blocked_by))
            return
        if not self._confirm(t(
            "アカウント登録を削除しますか？スコア・画像などの実データは保持され、"
            "登録情報のみ削除されます。",
            "Delete this account registration? Actual data, including score data and "
            "images, is retained; only the registration is removed."
        )):
            return
        try:
            self.accounts.delete(account_id)
        except AccountError as exc:
            self._warning(str(exc))
            return
        self._refresh(self.accounts.active_id)

    def switch_selected(self):
        account_id = self._highlighted_id()
        if account_id is not None:
            self.accounts.select(account_id)
            self._refresh(account_id)

    def accept(self):
        if (self.accounts.active_id != self._original_active_id or
                self.accounts.active != self._original_active):
            if not self._confirm(restart_prompt(self.accounts.active.name, self.japanese)):
                return
        super().accept()
