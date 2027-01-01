"""Multi-song review. Selection is transient and never a decision."""
from hashlib import sha256
from collections import Counter
from pathlib import Path

from src.select_addon import parse, SLOTS
from tools import select_candidates
from tools.select_levels import observed_levels
from tools.select_portal_text import master_artist, portal_display
from tools.select_propose import read_bytes, MAX_JSON_BYTES

FILTERS = ("すべて", "全枠Direct", "推定2枠以上", "推定1枠", "手動案", "部分未解決",
           "全枠未解決", "共通・無効", "重複・競合", "承認済み")


def overview(session):
    for name, rows in session.groups().items():
        sources = [r["source"] for r in rows]
        keys = [session.effective_key(s) for s in sources]
        chart = session.inputs.charts.get(keys[0])
        song = chart["song"] if chart else None
        slots = {slot: [r for r in rows if r["slot"] == slot] for slot in SLOTS}
        tags = set()
        sizes = {len(observed_levels(r) or ()) for r in rows}
        complete = len(sizes) == 1 and sizes in ({3}, {4}) and all(
            slots[k] for k in list(SLOTS)[:next(iter(sizes))])
        roots = [len(session.evidence(s)) for s in sources if session.rows[s]["status"] == "inferred"]
        warnings = set(w for s in sources for w in session.warnings(s))
        if not song:
            tags.add("全枠未解決")
        elif not complete:
            tags.add("部分未解決")
        elif all(r["status"] == "direct" and session.effective_key(r["source"]) == r["proposal_key"]
                 for r in rows):
            tags.add("全枠Direct")
        if roots:
            tags.add("推定2枠以上" if min(roots) >= 2 else "推定1枠")
        if any(s in session.state["imports"] for s in sources):
            tags.add("手動案")
        if any(r.get("invalid") or r.get("exception_matches") or "batch_near_other_song" in r["reasons"]
               for r in rows):
            tags.add("共通・無効")
        if (any(len(v) > 1 for v in slots.values()) or any(r.get("duplicate_of") for r in rows)
                or any("競合" in w or "conflict" in w or "near_other" in w for w in warnings)):
            tags.add("重複・競合")
        if all(session.decisions.get(s, {}).get("status") == "approved" for s in sources):
            tags.add("承認済み")
        title = (portal_display(chart["title"]) + "\n" + portal_display(master_artist(session.inputs.master, song))
                 + "\n" + song) if song else "未確定\n" + sources[0]
        yield dict(name=name, song=song, title=title, slots=slots, sources=sources, tags=tags,
                   sizes=sizes, warnings=warnings, roots=roots, keys=keys)


def visible_sources(groups, checked):
    return [s for g in groups for s in g["sources"] if s in checked]


def create_overview(parent, session, pixmap, confirmation, error):
    from PySide6.QtCore import Qt, QTimer, QAbstractTableModel, QSize
    from PySide6.QtGui import QShortcut, QKeySequence
    from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLineEdit,
                                   QTableView, QComboBox, QSpinBox, QLabel, QFileDialog, QAbstractItemView)
    from tools.select_review_ui import batch_preview_text, safe_tooltip, preview_selection, commit_selection

    from tools.select_review_job import Jobs
    jobs = getattr(parent, "jobs", Jobs())

    class OverviewDialog(QDialog):
        restoring = False

        def showEvent(self, event):
            super().showEvent(event)
            # Until the viewport is laid out its scroll range can still be zero.
            if self.restoring:
                self.restoring = False
                table.doItemsLayout()
                restore_position()

    dialog = OverviewDialog(parent)
    dialog.resize(1480, 850)
    dialog.setWindowTitle("複数曲の確認 • ダブルクリックで詳細 / 枠クリックで対象切替")
    layout = QVBoxLayout(dialog)
    bar = QHBoxLayout()
    layout.addLayout(bar)
    kind, query, speed = QComboBox(), QLineEdit(), QSpinBox()
    kind.addItems(FILTERS)
    view = session.state.get("overview", {})
    kind.setCurrentText(view.get("filter", FILTERS[0]))
    query.setText(view.get("query", ""))
    query.setPlaceholderText("曲名・曲キー・アーティスト・撮影元")
    speed.setRange(1, 600)
    speed.setValue(45)
    speed.setSuffix(" px/s")
    for widget in (kind, query, speed):
        bar.addWidget(widget)
    table = QTableView()
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.verticalHeader().setDefaultSectionSize(104)
    layout.addWidget(table)
    stats = QLabel()
    layout.addWidget(stats)
    actions = QHBoxLayout()
    layout.addLayout(actions)
    checked = set()
    timer = QTimer(dialog)
    scroll = table.verticalScrollBar()

    image_warning = QLabel()
    image_warning.setTextFormat(Qt.TextFormat.PlainText)
    image_warning.setWordWrap(True)
    layout.addWidget(image_warning)

    def thumb(source, name):
        if jobs.running:
            return None
        try:
            width = 300 if name == "title.png" else 74
            return pixmap(session.rows[source], name).scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
        except (ValueError, OSError) as exc:
            if name in session.rows[source].get("available_images", ()):
                image_warning.setText(f"未検証・要再確認: {source}/{name}: {exc}")
            return None

    class Model(QAbstractTableModel):
        groups = []
        headers = ["選択", "DB曲名 / アーティスト / キー", "実機曲名 / アーティスト",
                   *SLOTS, "判定 / 根拠数 / 警告"]

        def rowCount(self, parent=None):
            return len(self.groups)

        def columnCount(self, parent=None):
            return len(self.headers)

        def headerData(self, section, orientation, role):
            if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
                return self.headers[section]

        def data(self, index, role):
            if not index.isValid():
                return
            g, col = self.groups[index.row()], index.column()
            if role == Qt.ItemDataRole.ToolTipRole:
                return safe_tooltip("\n".join(sorted(g["warnings"]) + g["sources"]))
            if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.DecorationRole):
                return
            icon = role == Qt.ItemDataRole.DecorationRole
            if col == 2:
                return thumb(g["sources"][0], "title.png") if icon else None
            if 3 <= col <= 6:
                slot = list(SLOTS)[col-3]
                rows = g["slots"][slot]
                if icon:
                    return thumb(rows[0]["source"], "jacket.png") if rows else None
                if not rows:
                    if col == 6 and g["sizes"] == {3}:
                        return "実機なし"
                    if g["song"] and (g["song"], slot) not in session.chart_keys:
                        return "DBなし"
                    return "未撮影" if g["song"] else "未確定"
                if len(rows) > 1:
                    return f"重複×{len(rows)}"
                r = rows[0]
                return ("☑" if r["source"] in checked else "☐") + f' Lv{(r["levels"] or [None]*4)[col-3]}'
            if icon:
                return
            if col == 0:
                return f'{len(checked.intersection(g["sources"]))}/{len(g["sources"])}'
            if col == 1:
                return g["title"]
            return (" / ".join(sorted(g["tags"])) + "\n推定根拠 " + str(g["roots"]) +
                    "\n" + " / ".join(sorted(g["warnings"])))

    model = Model(table)
    table.setModel(model)
    table.setIconSize(QSize(300, 76))
    for i, width in enumerate((60, 235, 310, 145, 145, 145, 145, 280)):
        table.setColumnWidth(i, width)

    def update():
        selected = visible_sources(model.groups, checked)
        keys = {session.effective_key(s) for s in selected} - {None}
        songs = {session.inputs.charts[k]["song"] for k in keys}
        stats.setText(f"表示 {len(model.groups)} グループ / 選択 {len(songs)} 曲・{len(selected)} 撮影・{len(keys)} 譜面")
        table.viewport().update()

    def refresh(*_, reset=False):
        pos = scroll.value()
        timer.stop()
        if reset:
            checked.clear()
        model.beginResetModel()
        model.groups = [g for g in overview(session)
                        if (not kind.currentIndex() or kind.currentText() in g["tags"])
                        and query.text().casefold() in (g["title"] + " ".join(g["sources"])).casefold()]
        model.endResetModel()
        scroll.setValue(0 if reset else pos)
        update()

    def toggle(index):
        g = model.groups[index.row()]
        if index.column() == 0:
            members = g["sources"]
        elif 3 <= index.column() <= 6:
            members = [r["source"] for r in g["slots"][list(SLOTS)[index.column()-3]]]
        else:
            return
        if checked.issuperset(members):
            checked.difference_update(members)
        else:
            checked.update(members)
        update()

    def detail(index):
        dialog.resume_scroll = timer.isActive()
        timer.stop()
        g = model.groups[index.row()]
        parent.priority.setChecked(False)
        parent.filter.setCurrentIndex(0)
        parent.search.clear()
        parent.refresh()
        parent.group_list.setCurrentRow(parent.group_ids.index(g["name"]))
        if 3 <= index.column() <= 6:
            parent.focus_slot(list(SLOTS)[index.column()-3])
        dialog.accept()

    def choose(mode):
        if mode == "clear":
            checked.clear()
        elif mode == "range":
            for i in table.selectionModel().selectedRows():
                checked.update(model.groups[i.row()]["sources"])
        else:
            checked.update(s for g in model.groups for s in g["sources"])
        update()

    def change():
        parent.changed = True
        parent.refresh()
        refresh()

    def approve():
        selected = visible_sources(model.groups, checked)
        manual = kind.currentText() == "手動案"
        p, token = jobs.run("一括プレビュー", lambda: preview_selection(session, selected, manual))
        counts = Counter("手動" if manual else session.rows[s]["status"] for s in p["eligible"])
        keys = {c["key"] for c in p["changes"]}
        songs = {session.inputs.charts[k]["song"] for k in keys}
        summary = (f"{kind.currentText()} / {query.text()}（画面外を含む）\n"
                   f'{len(songs)} 曲・{len(p["eligible"])} 撮影・{len(keys)} 譜面 {dict(counts)}\n'
                   f'選択内除外 {len(p["excluded"])} / 未選択 {sum(len(g["sources"]) for g in model.groups)-len(selected)}\n')
        if confirmation(dialog, "一括承認の確認", summary + batch_preview_text(p, session.inputs.charts, session.inputs.master),
                        checkbox="対象の対応と通常画像の安定性を確認しました") and p["eligible"]:
            current = visible_sources(model.groups, checked)
            jobs.run("一括承認の再確認", lambda: commit_selection(session, current, token, manual))
            checked.difference_update(p["eligible"])
            change()

    def load():
        path, _ = QFileDialog.getOpenFileName(dialog, "ローカル候補表", "", "JSON (*.json)")
        if not path:
            return
        def preview():
            raw = read_bytes(Path(path), MAX_JSON_BYTES)
            data = parse(raw)
            return data, select_candidates.preview(session, data), sha256(raw).hexdigest()

        data, result, digest = jobs.run("候補表プレビュー", preview)
        old, new = data["origin_master_sha256"], session.inputs.header["master"]
        lines = [f"調査元 {old}\n現在 {new}\n" + ("一致" if old == new else "変更あり・現マスタで再照合"),
                 str(dict(Counter(v for v, _ in result)))]
        for item, (v, key) in zip(data["rows"], result):
            lines.append(f"{v} {item.get('source')} {item.get('song')} {item.get('slot')} {key}"
                         if isinstance(item, dict) else "無効")
        if confirmation(dialog, "未承認で反映・一致済みの個別確認指定も保持", "\n".join(lines)):
            jobs.run("候補表取込", lambda: session.apply_candidates(data, result, path=Path(path), expected_digest=digest))
            checked.clear()
            change()

    def toggle_timer():
        if timer.isActive():
            timer.stop()
        else:
            timer.start(40)

    def advance():
        if jobs.running:
            return
        dialog.fraction += speed.value()/25
        scroll.setValue(scroll.value() + int(dialog.fraction))
        dialog.fraction %= 1
        if scroll.value() == scroll.maximum():
            timer.stop()

    dialog.fraction = 0
    dialog.resume_scroll = False
    timer.timeout.connect(advance)
    shortcut = QShortcut(QKeySequence("Space"), dialog)
    shortcut.activated.connect(toggle_timer)
    table.clicked.connect(toggle)
    table.doubleClicked.connect(detail)
    kind.currentIndexChanged.connect(lambda _: refresh(reset=True))
    query.textChanged.connect(lambda _: refresh(reset=True))

    def guarded(action):
        timer.stop()
        try:
            action()
        except (ValueError, OSError, KeyError, TypeError) as exc:
            error(dialog, exc)

    def remember():
        row = table.rowAt(0)
        view = dict(filter=kind.currentText(), query=query.text(),
                    source=model.groups[row]["sources"][0] if row >= 0 else None,
                    offset=max(0, -table.rowViewportPosition(row)) if row >= 0 else 0)
        if ("overview" not in session.state and kind.currentIndex() == 0 and not query.text()
                and not scroll.value() and not session.state["position"]):
            return
        if session.state.get("overview") != view or session.state["position"] != scroll.value():
            session.state.update(overview=view, position=scroll.value())
            parent.changed = True

    def restore_position():
        view = session.state.get("overview", {})
        source = view.get("source")
        pos = session.state["position"]
        if source is not None:
            for row, group in enumerate(model.groups):
                if source in group["sources"]:
                    pos = table.verticalHeader().sectionPosition(row) + min(
                        view["offset"], table.rowHeight(row) - 1)
                    break
        scroll.setValue(min(pos, scroll.maximum()))

    def save():
        remember()
        if parent.save():
            stats.setText(parent.status.text() if hasattr(parent, "status") else "途中保存しました")

    for caption, action in (("Space 自動 / 停止", toggle_timer), ("全選択", lambda: choose("all")),
                            ("解除", lambda: choose("clear")), ("選択範囲を追加", lambda: choose("range")),
                            ("候補表を読む", load), ("一括承認…", approve),
                            ("直前の一括を取消", lambda: (jobs.run("一括承認の取消", session.undo_batch), change())),
                            ("途中保存", save), ("詳細に戻る", dialog.reject)):
        button = QPushButton(caption)
        button.setAutoDefault(False)
        button.clicked.connect(lambda _, a=action: a() if a is toggle_timer else guarded(a))
        actions.addWidget(button)

    def show():
        image_warning.clear()
        refresh()
        if dialog.resume_scroll:
            toggle_timer()
        dialog.resume_scroll = False
        dialog.restoring = True
        dialog.exec()
        timer.stop()
        remember()

    parent.overview_dialog = dialog
    parent.overview_remember = remember
    save_shortcut = QShortcut(QKeySequence("Ctrl+S"), dialog)
    save_shortcut.activated.connect(save)
    return show
