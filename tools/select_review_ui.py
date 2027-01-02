"""Local PySide6 reviewer. No network, application runtime or registration calls.

Only the current group and selected capture load images. The session owns all
approval and write validation; widgets never construct PR1 decisions directly.
"""
from __future__ import annotations

import json
from pathlib import Path
from hashlib import sha256
from html import escape
from tools.select_review_job import Jobs
from tools.select_progress import progress

from tools.select_propose import SIZES, MAX_PNG_BYTES, MAX_JSON_BYTES, safe_path, read_bytes, decode_png
from tools.select_capture import capture_digest
from tools.select_portal_text import portal_display, master_artist, portal_search_text

SLOTS = ("nov", "adv", "exh", "APPEND")
FILTERS = (
    ("すべて", ""), ("未処理", "unprocessed"), ("右欄未照合・要目視確認", "right_unverified"),
    ("保留", "review"), ("無効", "invalid"), ("矛盾", "conflict"),
    ("近似・競合", "near"), ("既知例外", "exception"), ("未登録", "unregistered"),
    ("直接", "direct"), ("推定", "inferred"), ("訂正済み", "corrected"),
    ("撮影のみ（全件）", "capture_only"), ("撮影のみ・未紐付け", "manual_unlinked"),
)


def safe_tooltip(value):
    return '<qt>' + escape(str(value)).replace('\n', '<br>') + '</qt>'


def slot_label(slot):
    return "第4枠" if slot == "APPEND" else slot.upper() if slot in SLOTS else "枠未確定"


def capture_order(rows, session=None):
    def order(row):
        slot = effective_slot(session, row) if session is not None else row.get("slot")
        return (SLOTS.index(slot) if slot in SLOTS else len(SLOTS), row["source"])
    return sorted(rows, key=order)


def manual_capture_order(rows):
    return sorted((r for r in rows if r.get("capture_only")),
                  key=lambda r: (not bool(r.get("capture_provenance")),
                                 bool(r.get("manual_order_issue")),
                                 r.get("capture_provenance", {}).get("capture_order", 0),
                                 r.get("capture_provenance", {}).get("captured_at", ""),
                                 r["source"]))


def chart_assignment_context(session, key):
    """Current confirmed captures vs actual existing slots, not inferred art."""
    chart = session.inputs.charts.get(key)
    if chart is None:
        return "譜面未確定"
    slots = {c["slot"]: k for k, c in session.inputs.charts.items() if c["song"] == chart["song"]}
    approved = {d["key"] for d in session.decisions.values() if d["status"] == "approved"
                and d.get("stable_normal") is True and not d.get("recheck")}
    return " / ".join(slot_label(slot) + ": " + (
        "譜面なし" if slot not in slots else "個別・通常承認済み"
        if slots[slot] in approved else "未確定") for slot in SLOTS)


def effective_slot(session, row):
    """Current chart assignment takes precedence over the observed crop."""
    chart = session.inputs.charts.get(session.effective_key(row["source"]))
    return chart["slot"] if chart is not None else row.get("slot")


def slot_comparison(session, full_rows, visible_rows):
    """Four-slot display model independent of Qt.

    Keep full group membership, actual catalogue slots, and filtered
    visibility separate. Unknown groups do not establish chart existence.
    Only the visible subset can be used by the thumbnail navigation.
    """
    full_rows = list(full_rows)
    visible_sources = {row["source"] for row in visible_rows}
    assigned = [session.inputs.charts.get(session.effective_key(row["source"]))
                for row in full_rows]
    songs = {chart["song"] for chart in assigned if chart is not None}
    known_song = next(iter(songs)) if len(songs) == 1 and all(assigned) else None
    real_slots = {chart["slot"] for chart in session.inputs.charts.values()
                  if known_song is not None and chart["song"] == known_song}
    result = {}
    for slot in SLOTS:
        members = [row for row in full_rows if effective_slot(session, row) == slot]
        visible = [row for row in members if row["source"] in visible_sources]
        if known_song is None:
            state = "unknown"
            label = "枠未確定"
        elif slot not in real_slots:
            state = "not_available"
            label = "譜面なし"
        elif not members:
            state = "not_captured"
            label = "未撮影"
        elif not visible:
            state = "filtered"
            label = "撮影済み・絞り込み対象外"
        else:
            state = "visible"
            label = "撮影済み"
        result[slot] = {"state": state, "label": label, "total": len(members),
                        "visible": visible}
    return result


def detail_decision_label(decision, warnings):
    names = {"approved": "承認済み", "pending": "保留", "rejected": "却下",
             "example": "追加見本", "reshoot": "再撮影"}
    state = "要再確認" if decision.get("recheck") else names.get(decision.get("status"), "未承認")
    warning = "警告: " + " / ".join(warnings) if warnings else "警告なし"
    return f"{warning}（{state}）"


def visible_checked(rows, checked):
    """Only explicitly checked rows of the current, filtered group."""
    return [r["source"] for r in rows if r["source"] in checked]


def chart_label(charts, key, master=None):
    """Readable label only. The selected chart key stays in the item model."""
    chart = charts.get(key)
    if chart is None:
        return "未割当"
    artist = master_artist(master, chart["song"])
    author = f" / {portal_display(artist)}" if artist else ""
    return f"{portal_display(chart['title'])}{author} / {slot_label(chart['slot'])} Lv.{chart['level']}"


def chart_identity(charts, key, master=None):
    """A separate explicitly labelled copyable identity, never re-decoded."""
    chart = charts.get(key)
    if chart is None:
        return "譜面キー: 未割当"
    title, song = chart["title"], chart["song"]
    artist = master_artist(master, song)
    if title == song:
        rows = [f"Portal原文（曲名・曲キー）: {title}"]
    else:
        rows = [f"Portal原文（曲名）: {title}", f"曲キー: {song}"]
    if artist:
        rows.append(f"Portal原文（アーティスト）: {artist}")
    rows.append(f"譜面キー: {key}")
    return "\n".join(rows)


def chart_search_text(charts, key, master=None):
    chart = charts[key]
    return portal_search_text(chart["title"], chart["song"], master_artist(master, chart["song"]),
                              slot_label(chart["slot"]), f"Lv.{chart['level']}", key)


def chart_search(charts, query, slot=None, master=None):
    words = str(query).casefold().split()
    result = []
    for key, chart in charts.items():
        if slot and chart["slot"] != slot:
            continue
        if words:
            text = chart_search_text(charts, key, master)
            if not all(word in text for word in words):
                continue
        result.append(key)
    return sorted(result, key=lambda key: (charts[key]["title"], charts[key]["song"],
                                           SLOTS.index(charts[key]["slot"]), key))


def group_label(rows, session):
    keys = [session.effective_key(row["source"]) for row in rows]
    master = getattr(session.inputs, "master", None)
    # Distinct raw songs remain distinct groups even when the decoded names
    # collide. An explicit song key distinguishes the different raw identities.
    labels = set()
    for key in keys:
        chart = session.inputs.charts.get(key)
        if chart is None:
            continue
        title = portal_display(chart["title"])
        artist = master_artist(master, chart["song"])
        label = title + (f" / {portal_display(artist)}" if artist else "")
        if chart["song"] != title:
            label += f" [曲キー: {chart['song']}]"
        labels.add(label)
    warning_rows = sum(bool(session.warnings(row["source"])) for row in rows)
    badges = sum(row.get("right_check", {}).get("visual_review_required") is True for row in rows)
    manual = sum(bool(row.get("capture_only")) for row in rows)
    return ((" / ".join(sorted(labels)) or "曲未確定") + f" — 撮影{len(rows)}件、警告{warning_rows}件"
            + (f"、撮影のみ{manual}件" if manual else "")
            + (f"、右欄要目視{badges}件" if badges else ""))


def ledger_search_text(key, row, master=None):
    # Preserve the prior ledger JSON field/reason/key search, but only decode
    # the title/artist fields individually. Do not unescape a JSON string.
    return (str(key) + " " + json.dumps(row, ensure_ascii=False)).casefold() + " " + portal_search_text(
        row.get("title", ""), row.get("song", ""), master_artist(master, row.get("song")))


DETAIL_FIELDS = ("status", "proposal_key", "proposal_song", "proposal_title", "slot", "levels",
                 "right_check", "candidates", "candidate_gap", "candidate_tie", "global_gap", "single_candidate_check", "reasons",
                 "evidence", "evidence_count", "exception_matches", "conflict_sources", "duplicate_of")


def detail_data(row, decision, warnings):
    """The original values accessible separately as '元データ'."""
    return {"元提案": row, "現在の判断": decision, "警告": warnings}


def review_detail_text(row, decision, warnings, charts, master=None):
    """Human-readable proposal/candidates without mutating source or decisions."""
    title = row.get("proposal_title")
    proposal = row.get("proposal_key")
    out = ["元提案: " + (chart_label(charts, proposal, master) if proposal in charts
                         else portal_display(title) if isinstance(title, str) else "未割当")]
    if proposal in charts:
        out.append("譜面キー: " + proposal)
    if row.get("capture_only"):
        out.append("撮影のみ・個別紐付け専用。候補は検索補助であり、未確認の曲・枠は未確定。")
        out.append("撮影順・取得元・理由: " + json.dumps(row.get("capture_provenance"), ensure_ascii=False))
        if row.get("manual_order_issue"):
            out.append("撮影順未確認（曲の同一性には使用しない）: " +
                       " / ".join(row["manual_order_issue"]))
    out.append("全体上位 " + json.dumps(row.get("global_candidates", []), ensure_ascii=False))
    out.append("候補:")
    for candidate in row.get("candidates") or ():
        key = candidate.get("key")
        shown = chart_label(charts, key, master) if key in charts else portal_display(
            str(candidate.get("title") or candidate.get("song") or "不明"))
        out.append(f"  {shown} / 距離: {candidate.get('distance', '不明')}")
        if key is not None:
            out.append(f"  譜面キー: {key}")
        if key in charts and charts[key]["song"] != portal_display(charts[key]["title"]):
            out.append(f"  曲キー: {charts[key]['song']}")
    remaining = {k: row.get(k) for k in DETAIL_FIELDS
                 if k not in ("proposal_key", "proposal_song", "proposal_title", "candidates", "exception_matches")}
    out.append(json.dumps(remaining, ensure_ascii=False, indent=2))
    # Exception song ids are not display titles; use the master title and
    # artist where available, while keeping the original keys in 元データ.
    for match in row.get("exception_matches") or ():
        out.append("例外: " + json.dumps({k: v for k, v in match.items() if k != "songs"},
                                    ensure_ascii=False))
        for song in match.get("songs", ()):
            title_row = (master or {}).get("titles", {}).get(song, ())
            caption = portal_display(title_row[0] if title_row else song)
            artist = master_artist(master, song)
            out.append("  " + caption + (" / " + portal_display(artist) if artist else ""))
            out.append("  曲キー: " + song)
    out.append("現在の判断: " + json.dumps(decision, ensure_ascii=False, indent=2))
    out.append("警告: " + " / ".join(warnings))
    return "\n".join(out)


def preview_selection(session, selected, imported=False):
    from tools.select_review_inputs import state_fingerprint
    progress("一括対象の照合")
    preview = session.batch_preview(selected, imported=imported)
    progress("一括対象の照合", len(selected), len(selected))
    return preview, state_fingerprint([session.state, preview])


def commit_selection(session, selected, token, imported=False):
    preview, current = preview_selection(session, selected, imported)
    if current != token or not set(preview["eligible"]) <= set(selected):
        raise ValueError("選択・判断・根拠が変わりました。再確認してください")
    session.approve_batch(preview["eligible"], imported=imported)


def batch_preview_text(preview, charts, master=None):
    # Human view only; preview and decisions retain all raw values.
    lines = [f"対象 {len(preview['eligible'])}件、除外 {len(preview['excluded'])}件"]
    for change in preview["changes"]:
        key = change["key"]
        lines.append(change["source"] + ": " + chart_label(charts, key, master))
        lines.append(chart_identity(charts, key, master))
        if change.get("single_root"):
            lines.append("推定（直接根拠1枠）: " + change["single_root"])
        lines.append(f"変更: {json.dumps(change.get('previous'), ensure_ascii=False)} → {change['status']}")
    for source, reasons in preview["excluded"].items():
        lines.append(source + " 除外: " + " / ".join(reasons))
    return "\n".join(lines)


def _capture_folder(inputs, row):
    relative = Path(row['source'])
    if relative.is_absolute() or relative.drive or '..' in relative.parts or '\\' in row['source']:
        raise ValueError('不正な撮影パス')
    folder = safe_path(inputs.root / relative)
    if inputs.root not in folder.parents or not folder.is_dir():
        raise ValueError('撮影範囲外')
    return folder


def image_bytes(inputs, row, name):
    """Return only a validated, allowed crop, not a report-controlled URI."""
    if name not in SIZES or name not in row.get("available_images", ()):
        raise ValueError("画像なし")
    # Source names are validated by the session. Recheck the path at display
    # time as well: never follow a symlink/junction to another location.
    try:
        if row.get("capture_only"):
            return approval_images(inputs, row)[name]
        path = _capture_folder(inputs, row) / name
        payload = verified_bytes(inputs, path)
        decode_png(payload, SIZES[name])
        return payload
    except (ValueError, OSError) as exc:
        invalidate(inputs, row, name, exc)


def verified_bytes(inputs, path):
    # Outside a review session, isolated path/format checks have no snapshot.
    from tools.select_review_inputs import Inputs
    if isinstance(inputs, Inputs):
        return inputs.image_bytes(path)
    return read_bytes(path, MAX_PNG_BYTES)


def invalidate(inputs, row, name, exc):
    reason = f"{row['source']}/{name}: {exc}"
    if hasattr(inputs, "mark_changed"):
        inputs.mark_changed(reason)
    raise ValueError(reason) from exc


def approval_images(inputs, row):
    try:
        return _approval_images(inputs, row)
    except (ValueError, OSError) as exc:
        invalidate(inputs, row, "承認画像", exc)


def _approval_images(inputs, row):
    """Verify the actual bytes shown in the positive confirmation dialog.

    Do not enable approval if a capture has changed since proposal verification.
    The core still revalidates ALL inputs immediately before export.
    """
    folder = _capture_folder(inputs, row)
    if row.get("capture_only"):
        from tools.select_propose import manual_record, manual_digest
        _, _, images, meta_bytes = manual_record(folder)
        if (manual_digest(images, meta_bytes) != row.get("digest")
                or sha256(meta_bytes).hexdigest() != row.get("meta_sha256")
                or set(images) != set(SIZES)):
            raise ValueError("撮影のみ原本・証拠の変更。仮提案を再生成してください")
        return images
    images = {}
    def named_bytes():
        for path in sorted(folder.glob("*.png")):
            data = verified_bytes(inputs, path)
            if path.name in SIZES:
                decode_png(data, SIZES[path.name])
                images[path.name] = data
            yield path.name, data
    if capture_digest(named_bytes()) != row.get("digest") or set(images) != set(SIZES):
        raise ValueError("撮影原本の変更または画像欠落。仮提案を再生成してください")
    meta = folder / "meta.json"
    meta_hash = sha256(read_bytes(meta, MAX_JSON_BYTES)).hexdigest() if meta.exists() or meta.is_symlink() else None
    if meta_hash != row.get("meta_sha256"):
        raise ValueError("撮影metaの変更。仮提案を再生成してください")
    return images


def run_ui(session=None, *, loader=None):
    """Windows UI entry point. Import Qt only when explicitly launched."""
    from PySide6.QtCore import Qt, QTimer, QAbstractTableModel, QModelIndex
    from PySide6.QtGui import QPixmap, QShortcut, QKeySequence
    from PySide6.QtWidgets import (
        QApplication, QAbstractItemView, QCheckBox, QComboBox, QDialog,
        QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
        QLineEdit, QListWidget, QMessageBox, QPushButton, QPlainTextEdit,
        QScrollArea, QSplitter, QTableView, QTableWidget, QTableWidgetItem,
        QTextEdit, QVBoxLayout, QWidget,
    )

    def display_error(exc):
        session.mark_changed(str(exc))
        warning.setText(f"未検証・要再確認（承認・出力停止）: {exc}")
        warning.show()

    def describe(key, *, identity=False):
        caption = chart_label(session.inputs.charts, key, session.inputs.master)
        if identity:
            caption += "\n" + chart_identity(session.inputs.charts, key, session.inputs.master)
        return caption

    def label(value="", wrap=True):
        item = QLabel(str(value))
        # Never let song titles, paths or reason text be interpreted as HTML.
        item.setTextFormat(Qt.TextFormat.PlainText)
        item.setWordWrap(wrap)
        return item

    def document(obj):
        box = QTextEdit()
        box.setReadOnly(True)
        box.setPlainText(json.dumps(obj, ensure_ascii=False, indent=2))
        return box

    def error(parent, exc):
        if session is not None and session.unverified and warning is not None:
            warning.show()
        dialog = QMessageBox(parent)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle("処理を中止しました")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(str(exc))
        dialog.exec()

    def confirmation(parent, title, body, *, checkbox=None, comparison_rows=()):
        """Require a fresh positive confirmation, never a preselected default."""
        dialog = QDialog(parent)
        dialog.setWindowTitle(title)
        dialog.resize(1260 if comparison_rows else 720, 840 if comparison_rows else 520)
        layout = QVBoxLayout(dialog)
        if comparison_rows:
            # At most four distinct chart representatives in a batch, plus
            # one-capture manual confirmation. Show exact verified bytes here.
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            panel = QWidget()
            columns = QHBoxLayout(panel)
            for row, key in comparison_rows:
                try:
                    data = approval_images(session.inputs, row)
                except (ValueError, OSError) as exc:
                    display_error(exc)
                    raise
                col = QVBoxLayout()
                col.addWidget(label(describe(key, identity=True)))
                col.addWidget(label(row["source"]))
                for name, content in data.items():
                    image = QPixmap()
                    if not image.loadFromData(content, "PNG"):
                        raise ValueError("承認対象画像の表示に失敗しました")
                    view = QLabel()
                    width = 240 if name == "jacket.png" else 290
                    view.setPixmap(image.scaledToWidth(min(width, image.width()),
                                                       Qt.TransformationMode.SmoothTransformation))
                    view.setToolTip(name)
                    col.addWidget(label(name, False))
                    col.addWidget(view)
                col.addStretch()
                columns.addLayout(col, 1)
            scroll.setWidget(panel)
            layout.addWidget(scroll, 3)
        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setPlainText(body)
        layout.addWidget(box, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        if checkbox:
            checked = QCheckBox(checkbox)
            layout.addWidget(checked)
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            checked.toggled.connect(buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled)
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def pixmap(row, name):
        result = QPixmap()
        try:
            result.loadFromData(image_bytes(session.inputs, row, name), "PNG")
        except (ValueError, OSError) as exc:
            if name in row.get("available_images", ()):
                display_error(exc)
            raise
        if result.isNull():
            raise ValueError("画像を表示できません")
        return result

    class ChartPicker(QDialog):
        def __init__(self, parent, key=None):
            super().__init__(parent)
            self.setWindowTitle("実在する曲・譜面を選択")
            self.resize(940, 580)
            self.key = None
            self.keys = []
            layout = QVBoxLayout(self)
            self.query = QLineEdit()
            self.query.setPlaceholderText("曲名 / アーティスト / 曲キー / 譜面キー（空白でAND検索）")
            self.slot = QComboBox()
            self.slot.addItem("全枠", None)
            for value in SLOTS:
                self.slot.addItem(slot_label(value), value)
            layout.addWidget(self.query)
            layout.addWidget(self.slot)
            self.table = QListWidget()
            self.table.setWordWrap(True)
            self.table.setUniformItemSizes(False)
            layout.addWidget(self.table)
            self.info = label("正しい譜面を選択してください。未撮影の別枠は承認しません。")
            layout.addWidget(self.info)
            self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                           QDialogButtonBox.StandardButton.Cancel)
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.buttons.accepted.connect(self.accept_selected)
            self.buttons.rejected.connect(self.reject)
            layout.addWidget(self.buttons)
            self.timer = QTimer(self)
            self.timer.setInterval(150)
            self.timer.setSingleShot(True)
            self.timer.timeout.connect(self.refresh)
            self.query.textChanged.connect(self.query_changed)
            self.slot.currentIndexChanged.connect(lambda _: self.refresh())
            self.table.currentRowChanged.connect(self.select)
            self.table.itemDoubleClicked.connect(lambda _: self.accept_selected())
            if key is not None:
                self.query.setText(key)
            self.refresh()

        def query_changed(self, _):
            # A debounced search must not retain a prior confirmed selection.
            self.key = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.table.setEnabled(False)
            self.timer.start()

        def refresh(self):
            self.timer.stop()
            self.key = None
            self.table.setEnabled(True)
            self.keys = chart_search(session.inputs.charts, self.query.text(), self.slot.currentData(), session.inputs.master)
            self.table.clear()
            # No image or widget per item; an explicit search over the master.
            self.table.addItems([describe(k, identity=True) for k in self.keys])
            self.info.setText(f"検索結果 {len(self.keys)}譜面。正しい曲・枠を選択してください。")
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

        def select(self, row):
            self.key = self.keys[row] if 0 <= row < len(self.keys) else None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(self.key is not None)
            if self.key:
                self.info.setText(describe(self.key, identity=True) + "\n" +
                                  chart_assignment_context(session, self.key))
                self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        def accept_selected(self):
            if self.key is not None:
                self.accept()

    class LedgerModel(QAbstractTableModel):
        fields = ("title", "artist", "song", "slot", "level", "capture_count", "proposal_count",
                  "human_checked_count", "approved_count", "exported_count", "status", "reason")

        def __init__(self, ledger, entries, parent=None):
            super().__init__(parent)
            self.ledger = ledger
            self.entries = entries

        def rowCount(self, parent=QModelIndex()):
            return 0 if parent.isValid() else len(self.entries)

        def columnCount(self, parent=QModelIndex()):
            return 0 if parent.isValid() else len(self.fields)

        def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
            if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
                return ("曲名", "アーティスト", "曲キー（原文）", "枠", "Lv", "撮影", "仮提案", "目視判断", "通常承認", "書出", "登録・対応", "理由")[section]
            return None

        def data(self, index, role=Qt.ItemDataRole.DisplayRole):
            if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
                return None
            k, row = self.entries[index.row()]
            if role == Qt.ItemDataRole.ToolTipRole:
                return safe_tooltip(describe(k, identity=True) + "\n元データ（原文）:\n" + json.dumps(row, ensure_ascii=False, indent=2))
            field = self.fields[index.column()]
            value = row.get(field, session.inputs.charts.get(k, {}).get(field, ""))
            if field == "title":
                return portal_display(str(value))
            if field == "artist":
                return portal_display(master_artist(session.inputs.master, row["song"]))
            if field == "slot":
                return slot_label(value)
            if field == "status":
                return str(row.get("coverage", value))
            if field == "reason":
                return " / ".join(row.get("missing_reasons", [])) or str(value)
            return str(value)

    class Reviewer(QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("選曲ジャケット確認・訂正 — ローカル作業のみ")
            self.resize(1450, 960)
            self.checked = set()
            self.group_rows = []
            self.groups = {}
            self.row_by_source = {row["source"]: row for row in session.inputs.rows}
            self.row = None
            self.jobs = jobs
            self.changed = False
            self.refreshing = False
            self.group = None
            root_layout = QVBoxLayout(self)
            nonlocal warning
            warning = label("未検証・要再確認（承認・出力停止）")
            warning.setVisible(session.unverified)
            root_layout.addWidget(warning)
            self.summary = label()
            root_layout.addWidget(self.summary)
            controls = QHBoxLayout()
            from tools.select_overview import create_overview
            self.overview = create_overview(self, session, pixmap, confirmation, error)
            overview_button = QPushButton("複数曲一覧・候補取込")
            overview_button.clicked.connect(self.overview)
            controls.addWidget(overview_button)
            alias = QPushButton("実機表示名")
            alias.clicked.connect(self.edit_alias)
            controls.addWidget(alias)
            self.priority = QCheckBox("要確認のみ（保留・無効・右欄要目視）")
            self.priority.setChecked(True)
            self.filter = QComboBox()
            for caption, value in FILTERS:
                self.filter.addItem(caption, value)
            self.search = QLineEdit()
            self.search.setPlaceholderText("曲名・アーティスト・曲キー・譜面キー・撮影元の検索")
            controls.addWidget(self.priority)
            controls.addWidget(self.filter)
            controls.addWidget(self.search, 1)
            next_button = QPushButton("次の未処理 (Ctrl+N)")
            next_button.clicked.connect(self.next_unprocessed)
            controls.addWidget(next_button)
            for caption, delta in (("前の撮影のみ", -1), ("次の撮影のみ", 1)):
                button = QPushButton(caption)
                button.clicked.connect(lambda _=False, d=delta: self.move_manual(d))
                controls.addWidget(button)
            root_layout.addLayout(controls)

            splitter = QSplitter()
            self.group_list = QListWidget()
            self.group_list.setWordWrap(True)
            splitter.addWidget(self.group_list)
            middle = QWidget()
            group_layout = QVBoxLayout(middle)
            self.group_title = label()
            group_layout.addWidget(self.group_title)
            # Four representative slots visible side by side. Only the current
            # group is decoded, and never more than four thumbnails here.
            self.slot_widgets = {}
            slot_strip = QHBoxLayout()
            for slot in SLOTS:
                panel = QVBoxLayout()
                caption = label(slot_label(slot))
                thumb = QPushButton("未撮影")
                thumb.setMinimumHeight(120)
                thumb.clicked.connect(lambda _=False, s=slot: self.focus_slot(s))
                panel.addWidget(caption)
                panel.addWidget(thumb)
                slot_strip.addLayout(panel, 1)
                self.slot_widgets[slot] = (caption, thumb)
            group_layout.addLayout(slot_strip)
            self.captures = QTableWidget(0, 4)
            self.captures.setHorizontalHeaderLabels(("承認対象", "撮影・枠", "現在の曲・状態", "警告"))
            self.captures.horizontalHeader().setStretchLastSection(True)
            self.captures.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.captures.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.captures.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            group_layout.addWidget(self.captures)
            group_layout.addWidget(label("一括承認の対象は、現在表示中のグループで手動チェックした撮影だけです。"
                                         "同じ枠の複数撮影は代表を選び、残りは追加見本として扱います。"))
            batch = QPushButton("チェックした通常画像を一括承認…")
            batch.clicked.connect(self.batch)
            group_layout.addWidget(batch)
            splitter.addWidget(middle)
            detail_panel = QWidget()
            detail_layout = QVBoxLayout(detail_panel)
            self.detail_title = label("撮影を選択")
            detail_layout.addWidget(self.detail_title)
            self.detail_scroll = QScrollArea()
            self.detail_scroll.setWidgetResizable(True)
            detail_layout.addWidget(self.detail_scroll, 1)
            self.details = document({})
            self.details.setMinimumHeight(180)
            detail_layout.addWidget(self.details)
            identity_button = QPushButton("Portal原文・譜面キー・元データ…")
            identity_button.clicked.connect(self.show_original_data)
            detail_layout.addWidget(identity_button)
            self.evidence = QComboBox()
            self.evidence.addItem("直接根拠なし", None)
            detail_layout.addWidget(self.evidence)
            open_evidence = QPushButton("推定元の直接撮影を原寸で確認…")
            open_evidence.clicked.connect(self.show_evidence)
            detail_layout.addWidget(open_evidence)
            actions = QGridLayout()
            buttons = [
                ("曲・枠を訂正…", self.correct), ("個別の通常承認…", self.approve_one),
                ("保留", lambda: self.mark("pending")), ("却下…", lambda: self.mark("rejected")),
                ("再撮影…", lambda: self.mark("reshoot")), ("追加見本…", lambda: self.mark("example")),
            ]
            for index, (title, callback) in enumerate(buttons):
                b = QPushButton(title)
                b.clicked.connect(callback)
                actions.addWidget(b, index // 2, index % 2)
            detail_layout.addLayout(actions)
            splitter.addWidget(detail_panel)
            splitter.setSizes([270, 580, 600])
            root_layout.addWidget(splitter, 1)

            footer = QHBoxLayout()
            for title, callback in (("原本再照合", self.verify), ("下書き保存 (Ctrl+S)", self.save),
                                    ("承認結果を書き出す…", self.export),
                                    ("難易度別台帳…", self.show_ledger)):
                b = QPushButton(title)
                b.clicked.connect(callback)
                footer.addWidget(b)
            self.status = label("未承認から開始します。登録は別操作です。")
            footer.addWidget(self.status, 1)
            root_layout.addLayout(footer)

            self.query_timer = QTimer(self)
            self.query_timer.setInterval(150)
            self.query_timer.setSingleShot(True)
            self.query_timer.timeout.connect(self.refresh)
            self.search.textChanged.connect(self.query_changed)
            self.priority.toggled.connect(lambda _: self.refresh())
            self.filter.currentIndexChanged.connect(lambda _: self.refresh())
            self.group_list.currentRowChanged.connect(self.select_group)
            self.captures.currentCellChanged.connect(lambda row, *_: self.select_capture(row))
            self.captures.itemChanged.connect(self.check_item)
            self.shortcuts = []
            for key, callback in (("Ctrl+S", self.save), ("Ctrl+N", self.next_unprocessed),
                                  ("Ctrl+Right", lambda: self.move_capture(1)),
                                  ("Ctrl+Left", lambda: self.move_capture(-1))):
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.activated.connect(callback)
                self.shortcuts.append(shortcut)
            self.autosave = QTimer(self)
            self.autosave.setInterval(60_000)
            self.autosave.timeout.connect(self.auto_save)
            self.autosave.start()
            self.refresh()

        def query_changed(self, _):
            # Invalidate the explicit selection immediately, not only when
            # the delayed filter refresh reaches the model.
            self.checked.clear()
            self.query_timer.start()

        def refresh(self):
            if jobs.running:
                self.query_timer.start()
                return
            self.query_timer.stop()
            previous_group, previous_source = self.group, self.row["source"] if self.row else None
            self.refreshing = True
            self.checked.clear()
            try:
                # Build unfiltered current groups after every reassignment;
                # the filtered rows alone cannot tell if a slot was captured.
                self.full_groups = session.groups()
                self.groups = session.groups(priority=self.priority.isChecked(),
                                             query=self.search.text(), filter_name=self.filter.currentData())
                self.group_ids = list(self.groups)
                self.group_list.clear()
                self.group_list.addItems([group_label(self.groups[group], session) for group in self.group_ids])
                if self.group_ids:
                    # Keep same group when possible; for reassignment find its
                    # newly effective group without assuming report grouping.
                    target = next((i for i, g in enumerate(self.group_ids)
                                   if any(r["source"] == previous_source for r in self.groups[g])),
                                  self.group_ids.index(previous_group) if previous_group in self.group_ids else 0)
                    self.group_list.setCurrentRow(target)
                else:
                    self.group = None
            finally:
                self.refreshing = False
            self.select_group(self.group_list.currentRow(), previous_source)
            rows = session.inputs.rows
            review = [r for r in rows if r["status"] in ("review", "invalid")]
            badges = [r for r in rows if r.get("right_check", {}).get("visual_review_required") is True]
            priority = {r["source"] for r in review + badges}
            priority_groups = {r.get("group_id") or r["source"] for r in rows if r["source"] in priority}
            manual = [r for r in rows if r.get("capture_only")]
            unresolved = sum(not r.get("invalid") and session.decisions.get(r["source"], {}).get("status") not in
                             {"approved", "rejected", "reshoot"} for r in manual)
            invalid = sum(bool(r.get("invalid")) for r in manual)
            rejected = sum(not r.get("invalid") and session.decisions.get(r["source"], {}).get("status") == "rejected" for r in manual)
            reshoot = sum(not r.get("invalid") and session.decisions.get(r["source"], {}).get("status") == "reshoot" for r in manual)
            duplicates = sum(bool(r.get("duplicate_of")) for r in manual)
            self.summary.setText(f"全撮影 {len(rows)} / 撮影のみ {len(manual)}（残 {unresolved}・無効 {invalid}・却下 {rejected}・再撮影 {reshoot}・重複 {duplicates}） / 保留・無効 {len(review)} / 右欄要目視 {len(badges)} / "
                                 f"重複なし要確認 {len(priority)}件・元提案{len(priority_groups)}グループ / "
                                 f"現在表示 {sum(map(len, self.groups.values()))}件・{len(self.groups)}グループ / "
                                 f"マスタ {len(session.inputs.master['titles'])}曲・{len(session.inputs.charts)}譜面")

        def select_group(self, index, preferred=None):
            if self.refreshing:
                return
            self.checked.clear()  # group switches never carry check marks
            self.group = self.group_ids[index] if 0 <= index < len(self.group_ids) else None
            self.group_rows = capture_order(self.groups.get(self.group, ()), session)
            full_rows = self.full_groups.get(self.group, ())
            self.group_title.setText(group_label(full_rows, session) +
                                     f" / 表示{len(self.group_rows)}件")
            self.slot_comparison = slot_comparison(session, full_rows, self.group_rows)
            self.refreshing = True
            try:
                self.captures.setRowCount(len(self.group_rows))
                for i, row in enumerate(self.group_rows):
                    source = row["source"]
                    check = QTableWidgetItem()
                    if row.get("capture_only"):
                        check.setFlags(Qt.ItemFlag.NoItemFlags)
                        check.setText("個別")
                    else:
                        check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                        check.setCheckState(Qt.CheckState.Unchecked)
                    self.captures.setItem(i, 0, check)
                    decision = session.decisions.get(source, {})
                    fields = [f"{slot_label(effective_slot(session, row))} / {source}",
                              describe(session.effective_key(source)) + "\n" +
                              str(decision.get("status", "未処理")),
                              " / ".join(session.warnings(source))]
                    for column, value in enumerate(fields, 1):
                        item = QTableWidgetItem(value)
                        item.setToolTip(safe_tooltip(value))
                        self.captures.setItem(i, column, item)
                self.captures.setColumnWidth(0, 70)
                self.captures.setColumnWidth(1, 150)
                self.captures.setColumnWidth(2, 240)
                # Four representative thumbnails, no all-capture image load.
                from PySide6.QtGui import QIcon
                from PySide6.QtCore import QSize
                for slot, (caption, thumb) in self.slot_widgets.items():
                    summary = self.slot_comparison[slot]
                    rows = summary["visible"]
                    caption.setText(f"{slot_label(slot)} (表示{len(rows)} / 撮影{summary['total']}件)")
                    thumb.setIcon(QIcon())
                    thumb.setToolTip(safe_tooltip(summary["label"]))
                    thumb.setText(summary["label"] if not rows else
                                  ("枠未確定・画像なし" if summary["state"] == "unknown" else "画像なし"))
                    if rows:
                        try:
                            image = pixmap(rows[0], "jacket.png")
                            thumb.setIcon(QIcon(image))
                            thumb.setIconSize(QSize(110, 110))
                            thumb.setText("枠未確定" if summary["state"] == "unknown" else "")
                            thumb.setToolTip(safe_tooltip(rows[0]["source"] + "\n比較用先頭撮影（未選択・未承認）"))
                        except (OSError, ValueError):
                            pass
                    thumb.setEnabled(bool(rows))
                target = next((i for i, r in enumerate(self.group_rows) if r["source"] == preferred), 0)
                if self.group_rows:
                    self.captures.setCurrentCell(target, 1)
            finally:
                self.refreshing = False
            self.select_capture(self.captures.currentRow())

        def focus_slot(self, slot):
            visible = {r["source"] for r in self.slot_comparison[slot]["visible"]}
            for i, row in enumerate(self.group_rows):
                if row["source"] in visible:
                    self.captures.setCurrentCell(i, 1)
                    return

        def check_item(self, item):
            if self.refreshing or self.query_timer.isActive() or item.column() != 0 or item.row() >= len(self.group_rows):
                return
            row = self.group_rows[item.row()]
            if row.get("capture_only"):
                return
            source = row["source"]
            if item.checkState() == Qt.CheckState.Checked:
                self.checked.add(source)
            else:
                self.checked.discard(source)

        def select_capture(self, index):
            if self.refreshing:
                return
            self.row = self.group_rows[index] if 0 <= index < len(self.group_rows) else None
            panel = QWidget()
            images = QVBoxLayout(panel)
            row = self.row
            self.evidence.clear()
            if row is None:
                self.detail_title.setText("撮影を選択")
                self.details.clear()
                self.detail_scroll.setWidget(panel)
                return
            source = row["source"]
            alias = session.state["aliases"].get(source)
            self.detail_title.setText(source + (" / 実機 " + alias if alias else "") +
                                      "\n" + describe(session.effective_key(source)) +
                                      "\n" + detail_decision_label(session.decisions.get(source, {}),
                                                                          session.warnings(source)))
            for name, caption in (("jacket.png", "ジャケット"), ("title.png", "左曲名・アーティスト"),
                                  ("title_right.png", "右曲名"), ("levels.png", "難易度一覧"),
                                  ("difficulty.png", "右難易度・レベル")):
                b = QPushButton(caption + "（クリックで原寸）")
                try:
                    from PySide6.QtGui import QIcon
                    from PySide6.QtCore import QSize
                    image = pixmap(row, name)
                    b.setIcon(QIcon(image))
                    b.setIconSize(QSize(min(image.width(), 384), min(image.height(), 260)))
                    b.clicked.connect(lambda _=False, r=row, n=name: self.original(r, n))
                except (OSError, ValueError):
                    b.setText(caption + "（画像なし・読込不可）")
                    b.setEnabled(False)
                images.addWidget(b)
            images.addStretch()
            self.detail_scroll.setWidget(panel)
            self.details.setPlainText(review_detail_text(
                row, session.decisions.get(source, {}), session.warnings(source),
                session.inputs.charts, session.inputs.master))
            for evidence in row.get("evidence", ()):
                if evidence["source"] in self.row_by_source:
                    name = evidence["source"]
                    self.evidence.addItem(name + " / " + describe(session.effective_key(name)), name)
            if self.evidence.count() == 0:
                self.evidence.addItem("直接根拠なし", None)

        def show_original_data(self):
            if self.row is None:
                return
            source = self.row["source"]
            identity = chart_identity(session.inputs.charts, session.effective_key(source), session.inputs.master)
            body = identity + "\n\n元データ（原文）:\n" + json.dumps(
                detail_data(self.row, session.decisions.get(source, {}), session.warnings(source)),
                ensure_ascii=False, indent=2)
            confirmation(self, "Portal原文・譜面キー・元データ", body)

        def original(self, row, name=None):
            dialog = QDialog(self)
            dialog.setWindowTitle("撮影原寸表示")
            dialog.resize(760, 760)
            layout = QVBoxLayout(dialog)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            panel = QWidget()
            images = QVBoxLayout(panel)
            images.addWidget(label(row["source"] + "\n" + describe(session.effective_key(row["source"]), identity=True)))
            for n in ([name] if name else SIZES):
                try:
                    image = pixmap(row, n)
                    widget = label(n, False)
                    images.addWidget(widget)
                    view = QLabel()
                    view.setPixmap(image)
                    images.addWidget(view)
                except (OSError, ValueError) as exc:
                    images.addWidget(label(f"{n}: {exc}"))
            images.addStretch()
            scroll.setWidget(panel)
            layout.addWidget(scroll)
            close = QPushButton("閉じる")
            close.clicked.connect(dialog.accept)
            layout.addWidget(close)
            dialog.exec()

        def show_evidence(self):
            source = self.evidence.currentData()
            if source in self.row_by_source:
                self.original(self.row_by_source[source])

        def move_capture(self, delta):
            next_row = self.captures.currentRow() + delta
            if 0 <= next_row < len(self.group_rows):
                self.captures.setCurrentCell(next_row, 1)

        def move_manual(self, delta):
            visible = [r for group in self.groups.values() for r in group]
            ordered = manual_capture_order(visible)
            if not ordered:
                self.status.setText("表示範囲に撮影のみの素材がありません。")
                return
            current = self.row["source"] if self.row else None
            index = next((i for i, r in enumerate(ordered) if r["source"] == current),
                         -1 if delta > 0 else len(ordered)) + delta
            if not 0 <= index < len(ordered):
                self.status.setText("撮影順の端です。")
                return
            source = ordered[index]["source"]
            group = next(g for g in self.group_ids if any(r["source"] == source for r in self.groups[g]))
            self.group_list.setCurrentRow(self.group_ids.index(group))
            self.select_group(self.group_ids.index(group), source)

        def edit_alias(self):
            if self.row:
                from PySide6.QtWidgets import QInputDialog
                aliases = session.state["aliases"]
                source = self.row["source"]
                name, ok = QInputDialog.getText(self, "この撮影だけに記録", "実機表示名", text=aliases.get(source, ""))
                if ok:
                    try:
                        jobs.run("実機表示名の照合", lambda: session.set_alias(source, name))
                    except (ValueError, OSError, KeyError, TypeError) as exc:
                        error(self, exc)
                        return
                    self.refresh()
                    self.changed = True

        def next_unprocessed(self):
            current = self.row["source"] if self.row else None
            ordered = [(g, i, r["source"]) for g in self.group_ids
                       for i, r in enumerate(capture_order(self.groups[g], session))]
            start = next((i + 1 for i, (_, _, s) in enumerate(ordered) if s == current), 0)
            for group, index, source in ordered[start:] + ordered[:start]:
                if source not in session.decisions or session.decisions[source].get("status") == "pending":
                    self.group_list.setCurrentRow(self.group_ids.index(group))
                    self.captures.setCurrentCell(index, 1)
                    return
            self.status.setText("表示範囲に次の未処理撮影はありません。")

        def choose(self):
            if self.query_timer.isActive():
                self.status.setText('検索の更新を待って対象撮影を選択してください。')
                return None
            if self.row is None:
                return None
            picker = ChartPicker(self, session.effective_key(self.row["source"]))
            return picker.key if picker.exec() == QDialog.DialogCode.Accepted else None

        def apply_decision(self, source, key, status, **kwargs):
            try:
                jobs.run("個別判断の照合", lambda: session.decide(source, key, status, **kwargs))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                error(self, exc)
                return
            self.changed = True
            self.status.setText("未保存の判断があります。")
            self.refresh()

        def correct(self):
            if self.row is None:
                return
            source = self.row["source"]
            key = self.choose()
            if key and confirmation(self, "訂正して保留にする",
                                    "訂正元: " + describe(session.effective_key(source), identity=True) +
                                    "\n訂正先: " + describe(key, identity=True) +
                                    "\nこの行だけを訂正します。他の枠への自動伝播・自動承認はありません。"):
                self.apply_decision(source, key, "pending", manual=True, corrected=True, reason="個別に曲・枠を訂正")

        def approve_one(self):
            if self.row is None:
                return
            source = self.row["source"]
            key = self.choose()
            if not key:
                return
            body = ("撮影: " + source + "\n元提案: " + describe(self.row.get("proposal_key"), identity=True) +
                    "\n承認先: " + describe(key, identity=True) +
                    "\n既対応・不足枠: " + chart_assignment_context(session, key) +
                    "\n警告: " + " / ".join(session.warnings(source)) +
                    "\nこの撮影だけ通常承認します。競合や既知例外など解決できない警告が残る場合は中止します。")
            manual_only = bool(self.row.get("capture_only"))
            try:
                resolving = session.needs_resolution(source)
                comparisons = session.resolution_rows(source, key)
                if resolving:
                    for row, target in comparisons:
                        name = row["source"]
                        body += ("\n" + name + " → " + describe(target, identity=True) +
                                 " / 実機表示名: " + (session.state["aliases"].get(name) or "なし") +
                                 " / 元警告: " + "、".join(row["reasons"]))
                accepted = confirmation(self, "撮影のみの個別紐付け" if manual_only else "個別の通常承認", body,
                    checkbox=("全画像・曲名・別名・アーティスト・警告・左右のレベルを目視確認し、共通・無効画像でなく同一曲の別枠と判断した"
                              if resolving else "確認可能な文字断片・原寸画像・実在枠・全レベル列・警告と自分の紐付け根拠を確認し、この撮影だけを確定する"
                              if manual_only else "画像・左右曲名・アーティスト・曲・実在枠・レベルを目視確認し、安定した通常画像だと判断した"),
                    comparison_rows=comparisons)
            except (OSError, ValueError) as exc:
                error(self, exc)
                return
            if accepted:
                reason = "個別に画像・曲・譜面・警告を目視確認"
                if manual_only or session.state["aliases"].get(source) or session.warnings(source):
                    from PySide6.QtWidgets import QInputDialog
                    reason, ok = QInputDialog.getText(self, "個別紐付けの根拠", "この曲・譜面に紐付けた根拠を入力してください")
                    if not ok or not reason.strip():
                        self.status.setText("根拠が未入力のため承認していません。")
                        return
                self.apply_decision(source, key, "approved", stable_normal=True, manual=True,
                                    reason=reason, confirmed_same_song=resolving)

        def mark(self, status):
            if self.query_timer.isActive():
                self.status.setText('検索の更新を待って対象撮影を選択してください。')
                return
            if self.row is None:
                return
            source = self.row["source"]
            key = session.effective_key(source)
            if status == "example":
                if key is None:
                    from tools.select_review import EXAMPLE_HINT
                    self.status.setText(source + ": " + EXAMPLE_HINT)
                    return
                from PySide6.QtWidgets import QInputDialog
                reason, ok = QInputDialog.getText(self, "通常承認にはしません", "追加見本・例外区分と確認根拠")
                if ok and reason.strip():
                    self.apply_decision(source, key, status, manual=True, reason=reason.strip())
                return
            if status == "pending" or confirmation(self, "判断を変更", f"{source}\n{status}\n通常承認にはしません。"):
                self.apply_decision(source, key, status, manual=True, reason=status)

        def batch(self):
            if self.query_timer.isActive():
                self.status.setText('検索の更新を待って対象を再チェックしてください。')
                return
            selected = visible_checked(self.group_rows, self.checked)
            if not selected:
                self.status.setText("対象撮影を明示的にチェックしてください。")
                return
            try:
                preview, token = jobs.run("一括プレビュー", lambda: preview_selection(session, selected))
                eligible = preview["eligible"]
                if not eligible:
                    confirmation(self, "一括承認対象なし", batch_preview_text(preview, session.inputs.charts, session.inputs.master))
                    return
                if not set(eligible) <= set(selected):
                    raise ValueError("非表示または未選択の対象が含まれています")
                if confirmation(self, "一括承認の確認",
                                batch_preview_text(preview, session.inputs.charts, session.inputs.master),
                                checkbox="表示した対象画像・曲・譜面を比較し、すべて安定した通常画像だと確認した",
                                comparison_rows=[(self.row_by_source[source], session.effective_key(source))
                                                 for source in eligible]):
                    # Pass only eligible rows from the user's checked set,
                    # and re-evaluate inside the core before mutation.
                    if not set(eligible) <= set(selected):
                        raise ValueError("非表示または未選択の対象が含まれています")
                    current = visible_checked(self.group_rows, self.checked)
                    jobs.run("一括承認の再確認", lambda: commit_selection(session, current, token))
                    self.changed = True
                    self.status.setText("承認しました（下書き未保存）。")
                    self.refresh()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                error(self, exc)

        def verify(self):
            try:
                jobs.run("原本再照合", session.revalidate)
                warning.setVisible(session.unverified)
                self.refresh()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                error(self, exc)

        def auto_save(self):
            if jobs.running or not self.isVisible():
                return
            modal = QApplication.activeModalWidget()
            if modal is self.overview_dialog:
                self.overview_remember()
            elif modal is not None:
                return
            if session.dirty():
                self.save()

        def save(self):
            if jobs.running:
                return False
            try:
                jobs.run("下書き保存", session.save)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.status.setText("保存失敗：未保存の変更があります。")
                error(self, exc)
                return False
            self.changed = session.dirty()
            self.status.setText("未保存の変更があります。" if self.changed else
                                "未検証の下書きを保存。要再確認。" if session.unverified else
                                "下書き保存済み。登録ファイルは変更していません。")
            return not self.changed

        def pick_new_output(self):
            parent = QFileDialog.getExistingDirectory(self, "新しい出力先の親ディレクトリを選択")
            if not parent:
                return
            from PySide6.QtWidgets import QInputDialog
            name, accepted = QInputDialog.getText(self, "新しい出力先", "存在しないディレクトリ名")
            if not accepted or not name:
                return
            if Path(name).name != name or name in (".", "..") or "/" in name or "\\" in name or ":" in name:
                error(self, ValueError("ディレクトリ名だけを入力してください"))
                return
            return Path(parent) / name

        def export(self):
            if session.dirty():
                self.status.setText("先に下書きを保存してください。")
                return
            out = self.pick_new_output()
            if out is None:
                return
            if not confirmation(self, "PR1向け書き出し",
                                str(out) + "\n書き出し時に原本を再検証します。登録は行いません。"
                                "\n過去の承認を撤回するには旧作業先を保管し、新規作業先で再構築してください。"):
                return
            try:
                jobs.run("原本・根拠の再照合と出力", lambda: session.export(out))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                error(self, exc)
                return
            self.status.setText("書き出しました。PR1の明示的な別操作が必要です。")

        def show_ledger(self):
            # The operator decides which evidence to read; merely opening
            # the ledger never locates or modifies a registration workspace.
            mode = QDialog(self)
            mode.setWindowTitle("台帳の照合範囲")
            options = QVBoxLayout(mode)
            choice = QComboBox()
            choice.addItem("現在の確認状態のみ（既存登録は未集計の場合あり）", "current")
            choice.addItem("明示的な書き出しも照合", "export")
            choice.addItem("書き出しとPR1登録結果を照合（不足分担可）", "registration")
            options.addWidget(label("書き出し・PR1登録とは別の読み取り専用検査です。"))
            options.addWidget(choice)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                       QDialogButtonBox.StandardButton.Cancel)
            options.addWidget(buttons)
            buttons.accepted.connect(mode.accept)
            buttons.rejected.connect(mode.reject)
            if mode.exec() != QDialog.DialogCode.Accepted:
                return
            export_path = registration = None
            try:
                if choice.currentData() in ("export", "registration"):
                    manifest, _ = QFileDialog.getOpenFileName(self, "PR5の確定出力 export.json を選択",
                                                            "", "JSON (*.json)")
                    if not manifest:
                        return
                    export_path = Path(manifest)
                if choice.currentData() == "registration":
                    directory = QFileDialog.getExistingDirectory(self, "隔離したPR1登録作業先を選択")
                    if not directory:
                        return
                    registration = Path(directory)
                def ledger():
                    exported = session.read_export(export_path) if export_path is not None else None
                    return session.ledger(exported=exported, registration=registration)

                data = jobs.run("原本・書き出し・登録結果の照合", ledger)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                error(self, exc)
                return
            dialog = QDialog(self)
            dialog.setWindowTitle("難易度別撮影台帳（撮影と登録は別集計）")
            dialog.resize(1120, 780)
            layout = QVBoxLayout(dialog)
            search = QLineEdit()
            search.setPlaceholderText("曲名・アーティスト・キー・理由・レベル・状態で絞り込み")
            layout.addWidget(search)
            controls = QHBoxLayout()
            slot_filter = QComboBox()
            slot_filter.addItem("全枠", None)
            for value in SLOTS:
                slot_filter.addItem(slot_label(value), value)
            lvl_filter = QComboBox()
            lvl_filter.addItem("全レベル", None)
            for lvl in range(1, 21):
                lvl_filter.addItem(str(lvl), lvl)
            reason_filter = QComboBox()
            reason_filter.addItem("全理由", None)
            for caption, value in (
                ("未撮影","not_captured"), ("旧8×8なし","legacy_missing"),
                ("別ジャケット","different_jacket"), ("確認待ち","review_pending"),
                ("競合","conflict"), ("再撮影","reshoot"), ("登録待ち","registration_pending"),
                ("無効画像","invalid_capture"), ("却下","rejected"),
                ("例外未検証","exception_unverified"), ("追加見本のみ","example_only"),
            ):
                reason_filter.addItem(caption, value)
            unhandled = QCheckBox("未対応のみ")
            unhandled.setChecked(True)
            for control in (slot_filter, lvl_filter, reason_filter, unhandled):
                controls.addWidget(control)
            layout.addLayout(controls)
            # Do not fill the summary with thousands of key strings, or
            # confuse a private unassigned capture list with chart coverage.
            summary_data = {k: v for k, v in data.items()
                            if k not in ("charts", "listing", "unassigned", "missing", "entries",
                                         "registration_missing_keys")}
            summary_data["unassigned_count"] = len(data.get("unassigned", []))
            keys = data.get("registration_missing_keys")
            summary_data["verified_PR1_missing_count"] = len(keys) if keys is not None else None
            summary = document(summary_data)
            summary.setMaximumHeight(180)
            layout.addWidget(summary)
            table = QTableView()
            table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            layout.addWidget(table, 1)
            raw = data.get("charts", data.get("listing", data.get("entries", {})))
            entries = list(raw.items()) if isinstance(raw, dict) else [(r["key"], r) for r in raw]
            # Search text is derived once per ledger snapshot, not from a
            # full JSON reserialization for every keystroke.
            haystacks = {k: ledger_search_text(k, r, session.inputs.master) for k, r in entries}
            def refresh_table():
                words = search.text().casefold().split()
                selected = [(k, r) for k, r in entries
                            if (not unhandled.isChecked() or r.get("coverage") == "unhandled")
                            and (slot_filter.currentData() is None or r["slot"] == slot_filter.currentData())
                            and (lvl_filter.currentData() is None or r["level"] == lvl_filter.currentData())
                            and (reason_filter.currentData() is None
                                 or reason_filter.currentData() in r.get("missing_reasons", ()))
                            and all(w in haystacks[k] for w in words)]
                model = LedgerModel(data, selected, table)
                old = table.model()
                table.setModel(model)
                if old:
                    old.deleteLater()
                table.setColumnWidth(0, 230)
                table.setColumnWidth(1, 180)
                table.setColumnWidth(2, 180)
                table.setColumnWidth(11, 330)
                for column in range(3, 10):
                    table.setColumnWidth(column, 75)
            timer = QTimer(dialog)
            timer.setInterval(150)
            timer.setSingleShot(True)
            timer.timeout.connect(refresh_table)
            search.textChanged.connect(lambda _: timer.start())
            for combo in (slot_filter, lvl_filter, reason_filter):
                combo.currentIndexChanged.connect(lambda _: refresh_table())
            unhandled.toggled.connect(lambda _: refresh_table())
            refresh_table()
            unassigned = QPushButton("未割当の撮影一覧…")
            unassigned.clicked.connect(lambda: confirmation(dialog, "未割当の撮影（ローカルのみ）",
                json.dumps(data.get("unassigned", []), ensure_ascii=False, indent=2)))
            layout.addWidget(unassigned)

            def show_chart_identities():
                if timer.isActive():
                    error(dialog, ValueError("絞り込みの更新を待って対象を再選択してください"))
                    return
                model = table.model()
                selected = [model.entries[i.row()][0] for i in table.selectionModel().selectedRows()]
                if not selected:
                    error(dialog, ValueError("現在表示中の譜面を選択してください"))
                    return
                confirmation(dialog, "選択譜面のPortal原文・譜面キー",
                             "\n\n".join(describe(k, identity=True) for k in selected))
            identities = QPushButton("選択譜面のPortal原文・譜面キー…")
            identities.clicked.connect(show_chart_identities)
            layout.addWidget(identities)

            def assign_selected():
                if timer.isActive():
                    error(dialog, ValueError("絞り込みの更新を待って対象を再選択してください"))
                    return
                model = table.model()
                selected = [model.entries[i.row()][0] for i in table.selectionModel().selectedRows()]
                missing = set(data.get("registration_missing_keys") or ())
                if (not selected or any(key not in missing
                                        or data["charts"][key].get("coverage") != "unhandled"
                                        for key in selected)):
                    error(dialog, ValueError("現在表示中の不足・PR1 missing.json該当行だけを選択してください"))
                    return
                body = "\n\n".join(describe(k, identity=True) for k in selected)
                if not confirmation(dialog, "協力者用の不足一覧を書き出す", f"{len(selected)}譜面\n" + body +
                                    "\n公開マスタ情報とキーのみ。画像、個人情報、撮影履歴・私用メモは含みません。"):
                    return
                out = self.pick_new_output()
                if out is None:
                    return
                try:
                    jobs.run("原本とPR1不足一覧の再照合", lambda: session.write_assignment(
                        out, export_path=export_path, registration=registration, selected=selected))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    error(dialog, exc)
                    return
                confirmation(dialog, "不足一覧の書き出し完了", str(out) +
                             "\nPR1 --assign に使うキー一覧と協力者用データ。登録や外部送信は行っていません。")
            assign = QPushButton("選択した不足譜面を協力者用に書き出す…")
            assign.setEnabled(data.get("registration_state") == "verified_registration"
                              and bool(data.get("registration_missing_keys")))
            assign.clicked.connect(assign_selected)
            layout.addWidget(assign)
            layout.addWidget(label("Ctrl/Shiftで必要な行だけを明示選択。協力依頼は検証済みPR1 missing.jsonに限定します。"
                                   "台帳の未対応は直ちに未収集や依頼可能を意味しません。"
                                   "未集計の登録状態は未登録と断定しないでください。"))
            close = QPushButton("閉じる")
            close.clicked.connect(dialog.accept)
            layout.addWidget(close)
            dialog.exec()

        def closeEvent(self, event):
            if jobs.running:
                event.ignore()
            elif not session.dirty() or confirmation(self, "未保存の判断",
                                                "未保存の変更があります。保存せず閉じますか？"):
                event.accept()
            else:
                event.ignore()

    app = QApplication.instance() or QApplication([])
    jobs = Jobs()
    warning = None
    if loader is not None:
        # Do not quit when the startup progress window is the only window.
        old = app.quitOnLastWindowClosed()
        app.setQuitOnLastWindowClosed(False)
        try:
            session = jobs.run("確認データの準備", loader)
        finally:
            app.setQuitOnLastWindowClosed(old)
    window = Reviewer()
    if example := session.example_warning():
        error(window, example)
    window.show()
    return app.exec()
