"""Owner-only offline truth editor. Never load jacket predictions or tab scores."""
from collections import defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
import os

from PIL import Image

from src.select_addon import require
from tools import select_propose as io
from tools.select_capture import capture_digest
from tools.select_collection_capture import Catalog
from tools.select_portal_text import master_artist, portal_display, portal_search_text
from tools.select_propose_image import DIGIT_X


def strip(parts):
    """Display just the title panels, level digits (no tabs), and right badge."""
    out = Image.new("RGB", (500, 190))
    out.paste(parts["title"], (0, 0))
    out.paste(parts["title_right"], (0, 70))
    out.paste(parts["difficulty"], (410, 20))
    for i,x in enumerate(DIGIT_X):
        out.paste(parts["levels"].crop((x,20,x+54,70)), (i*110,124))
    stream = BytesIO()
    out.save(stream, "PNG")
    return stream.getvalue()


def inside(root, source):
    folder = io.safe_path(root/source)
    require(folder.is_relative_to(root) and folder.name.startswith("chart_"), "Unsafe source")
    return folder


def save(path, payload, previous):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            if previous is None:
                require(not path.exists() and not path.is_symlink(), "New work required")
            else:
                require(io.read_bytes(path, io.MAX_JSON_BYTES)==previous, "Draft changed externally")
            temp.replace(path)
        finally:
            f.close()
            temp.unlink(missing_ok=True)


def review(args, plan, answer, charts, master):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit,
                                   QListWidget, QPushButton, QVBoxLayout, QWidget, QMessageBox)
    from tools.select_independent import digest, packed, valid_truth_category, validate_exception_scope
    from tools.select_truth import validate
    root, history = io.safe_path(args.root), io.safe_path(args.history)
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.setWindowTitle("独立正解表｜校正専用" if plan["practice"] else "独立正解表｜判定結果は非表示")
    window.resize(1190, 890)
    box = QVBoxLayout(window)

    def label(layout):
        widget = QLabel()
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setWordWrap(True)
        layout.addWidget(widget)
        return widget

    status = label(box)
    nav = QHBoxLayout()
    box.addLayout(nav)
    left, right = QVBoxLayout(), QVBoxLayout()
    nav.addLayout(left, 1)
    nav.addLayout(right, 4)
    sources = QListWidget()
    left.addWidget(sources)
    info = label(right)
    panels = QHBoxLayout()
    right.addLayout(panels)
    current, reference = label(panels), label(panels)
    search, options = QLineEdit(), QListWidget()
    search.setPlaceholderText("上位候補以外も検索：曲名・アーティスト・枠・Lv（空白区切り）")
    right.addWidget(search)
    right.addWidget(options)
    caption = label(right)
    actions = QHBoxLayout()
    right.addLayout(actions)
    accept, hold = QPushButton("選択した1枠を目視確定 → 次へ"), QPushButton("保留 → 次へ")
    actions.addWidget(accept)
    actions.addWidget(hold)
    scope = QComboBox()
    box.addWidget(scope)
    buttons = QHBoxLayout()
    box.addLayout(buttons)
    rows, decisions = plan["rows"], answer["rows"]
    by_key = defaultdict(list)
    for name, ref in plan["references"].items():
        by_key[ref["key"]].append(name)
    by_song = defaultdict(list)
    descriptions, queries = {}, {}
    for k,c in charts.items():
        by_song[c["song"]].append(k)
        descriptions[k] = f'{c["slot"]} Lv{c["level"]} ｜ {portal_display(c["title"])} ｜ {portal_display(master_artist(master,c["song"]))}'
        queries[k] = portal_search_text(c["song"],descriptions[k], k)
        if c["test"]=="T3":
            scope.addItem("",k)
    sources_order = sorted(rows, key=lambda s: (decisions[s]["key"] is not None, s))
    sources.addItems(sources_order)
    previous = None
    shown = []
    ready = False

    def refresh():
        nonlocal previous
        validate(plan, args.plan_sha, answer, charts)
        validate_exception_scope(charts, answer["scope"])
        raw = packed(answer)
        if previous != raw:
            save(args.out/"truth.json", raw, previous)
            previous = raw
        for i,s in enumerate(sources_order):
            sources.item(i).setText(decisions[s]["method"]+"  "+s)
        for i in range(scope.count()):
            k = scope.itemData(i)
            scope.setItemText(i, "例外候補 ｜ "+answer["scope"].get(k, "未確認")+" ｜ "+descriptions[k])
        count = sum(d["key"] is None for d in decisions.values())
        status.setText(f'保存済み：{args.out} ｜ 全{len(rows)} / 未確定 {count} / T3区分未確認 {scope.count()-len(answer["scope"])}')

    def selected():
        return sources_order[sources.currentRow()]

    @lru_cache(32)
    def preview(source, prior):
        if prior:
            folder = inside(history, source)
            raw = {p.name: io.read_bytes(p, io.MAX_PNG_BYTES) for p in sorted(folder.glob("*.png"))}
            require(capture_digest(raw.items()) == plan["references"][source]["digest"], "Reference changed")
            parts = {k:io.decode_png(raw[k+".png"], io.SIZES[k+".png"])
                     for k in ("title","title_right","difficulty","levels")}
        else:
            parts, meta = Catalog._read_record(None, inside(root, source))
            require(digest(packed(meta)+b"".join(parts[k].tobytes() for k in sorted(parts)))==rows[source]["seal"],
                    "Capture changed")
        pix = QPixmap()
        require(pix.loadFromData(strip(parts), "PNG"), "Preview failed")
        return pix

    def show_ref(i):
        accept.setEnabled(False)
        reference.clear()
        caption.clear()
        if not ready or not 0 <= i < len(shown):
            return
        k = shown[i]
        refs = by_key[k] or [name for sibling in by_song[charts[k]["song"]] for name in by_key[sibling]]
        matching = next((x["reference"] for x in rows[selected()]["evidence"]["top"]
                         if x["song"]==charts[k]["song"]), None)
        ref = matching if matching in refs else (refs[0] if refs else None)
        if ref:
            try:
                reference.setPixmap(preview(ref, True))
            except Exception as exc:
                caption.setText(str(exc))
                return
        else:
            reference.setText("旧見本なし。実機表示とマスタで照合")
        caption.setText("選択: "+descriptions[k]+" / 右の旧見本: "+
                        (ref+" "+descriptions[plan["references"][ref]["key"]] if ref else "なし"))
        accept.setEnabled(True)

    def populate():
        accept.setEnabled(False)
        options.clear()
        shown.clear()
        if not ready:
            return
        source = selected()
        e = rows[source]["evidence"]
        query = search.text().casefold().split()
        if query:
            shown.extend(k for k,text in queries.items() if all(q in text for q in query))
        else:
            for c in e["top"]:
                shown.extend(sorted(by_song[c["song"]], key=lambda k: charts[k]["slot"]!=e["right_slot"]))
            k = decisions[source]["key"]
            if k and k not in shown:
                shown.append(k)
        options.addItems([descriptions[k] for k in shown])
        options.setCurrentRow(-1)

    def show_row(i):
        nonlocal ready
        ready = False
        accept.setEnabled(False)
        search.clear()
        options.clear()
        current.clear()
        reference.clear()
        if i < 0:
            return
        source = selected()
        e = rows[source]["evidence"]
        try:
            current.setPixmap(preview(source, False))
        except Exception as exc:
            info.setText(str(exc))
            return
        top = " / ".join(f'{c["song"]} {c["cosine"]:.5f}' for c in e["top"])
        reason = ", ".join(rows[source]["hold"]) or "自動"
        info.setText(f'{source} ｜ 現在: {descriptions.get(decisions[source]["key"], "保留")}\n'
                     f'新撮影（左）と旧見本（右） ｜ 実測列 {e["levels"]} / 右欄 {e["right_slot"]} {e["right_level"]}\n'
                     f'文字候補 {top} ｜ 次点差 {e["gap"]} ｜ {reason} ｜ ALL {e["order"]}')
        ready = True
        populate()

    def commit(key=None, category=None):
        from copy import deepcopy
        before = deepcopy(answer)
        try:
            if category:
                k = scope.currentData()
                require(k is not None, "対象枠なし")
                if category == "not_physical":
                    require(not any(d["key"]==k for d in decisions.values()), "撮影済みの枠です")
                if charts[k].get("can_defer") and "not_owned" in answer["scope"].values():
                    answer["scope"] = {i:v for i,v in answer["scope"].items() if v!="not_owned"}
                answer["scope"][k] = category
            else:
                s = selected()
                if key:
                    require(ready and valid_truth_category(rows[s]["test"],key,charts,answer["scope"]),
                            "対象区分・枠が違います")
                decisions[s].update(key=key, method="manual" if key else "hold",
                                    reason="visual_text_badge_levels" if key else "deferred")
            refresh()
        except Exception as exc:
            decisions.update(before["rows"])
            answer["scope"] = before["scope"]
            QMessageBox.warning(window,"保存停止",str(exc))
            return
        if category:
            remaining = [i for i in range(scope.count()) if scope.itemData(i) not in answer["scope"]]
            if remaining:
                scope.setCurrentIndex(remaining[0])
        else:
            i = sources.currentRow()
            if i+1 < len(rows):
                sources.setCurrentRow(i+1)
            else:
                show_row(i)

    for text,kind in [("例外見本対象","exception"),("実機にある未登録","unregistered"),("実機に枠なし","not_physical")]:
        button = QPushButton(text)
        buttons.addWidget(button)
        button.clicked.connect(lambda _, k=kind: commit(category=k))
        button.setEnabled(scope.count()>0 and not plan["practice"])
    def mark_unowned():
        keys = [k for k,c in charts.items() if c.get("can_defer")]
        if any(d["key"] in keys for d in decisions.values()) or any(
                answer["scope"].get(k) == "exception" for k in keys):
            QMessageBox.warning(window, "停止", "撮影・確認済みの枠と矛盾します")
            return
        if QMessageBox.question(window, "未所持24枠を確認（JPEG補助6・未撮影18、実機合格ではありません）",
                                "\n".join(descriptions[k] for k in keys),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            before = answer["scope"].copy()
            try:
                answer["scope"].update(dict.fromkeys(keys, "not_owned"))
                refresh()
            except Exception as exc:
                answer["scope"] = before
                QMessageBox.warning(window, "保存停止", str(exc))

    if not plan["practice"] and any(c.get("can_defer") for c in charts.values()):
        unowned = QPushButton("shared_c 24枠の未所持を確認…")
        buttons.addWidget(unowned)
        unowned.clicked.connect(mark_unowned)
    accept.clicked.connect(lambda: commit(shown[options.currentRow()]) if options.currentRow() >= 0 else None)
    hold.clicked.connect(lambda: commit())
    sources.currentRowChanged.connect(show_row)
    search.textChanged.connect(populate)
    options.currentRowChanged.connect(show_ref)
    refresh()
    sources.setCurrentRow(0)
    window.show()
    return app.exec()
