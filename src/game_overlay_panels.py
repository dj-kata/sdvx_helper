"""OBSテンプレートをベースにした、ゲーム画面用のコンパクトな表示。"""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient

from src.classes import detect_mode, screen_orientation
from src.funcs import calc_grade
from src.result_image import RESULT_FULL_SIZE, RIVAL_LAMP_FILES

# 添付画像と同じ正立1080×1920座標。選曲のBLASTERゲージを挟んで赤枠を分ける。
_SELECT_RECTS = {
    "rivals": (7, 615, 304, 134),
    "history": (8, 1177, 526, 377),
    "today": (8, 1620, 526, 155),
}
_RESULT_RECTS = {
    "rivals": (622, 777, 444, 122),
    "history": (556, 1536, 513, 240),
}
_WHITE = "#ffffff"
_SCORE = "#ffffcc"
_EX = "#ccffff"
_GRADE_COLORS = {"S": "#ffdc65", "AAA+": "#ffba70", "AAA": "#ff99c7"}


def overlay_panels(mode, config, song, today):
    """画面種別・設定に対応する描画対象を返す。"""
    if mode == detect_mode.select:
        rects = _SELECT_RECTS
    elif detect_mode.is_result(mode):
        rects = _RESULT_RECTS
    else:
        return ()

    panels = []
    if config.game_overlay_rivals and song.get("rival_items"):
        if any(not row.get("is_me") for row in song["rival_items"]):
            panels.append(("rivals", rects["rivals"], song["rival_items"]))
    if config.game_overlay_song_history and song.get("title"):
        panels.append(("history", rects["history"], song))
    if mode == detect_mode.select and config.game_overlay_today_results and today:
        panels.append(("today", rects["today"], today))
    return tuple(panels)


def overlay_viewport(width, height, source_size, orientation, content):
    """正立座標を描くための回転と、回転前の座標系でのビューポート。"""
    source_width, source_height = source_size
    same_shape = (source_width > source_height) == (width > height)
    if not same_shape:
        # OBS側でソースだけが回転している場合は、クライアントを優先する。
        scale = min(width / RESULT_FULL_SIZE[0], height / RESULT_FULL_SIZE[1])
        w, h = (dimension * scale for dimension in RESULT_FULL_SIZE)
        return 0, ((width - w) / 2, (height - h) / 2, w, h)

    angle = 0
    if orientation == screen_orientation.top_right:
        angle = 90
    elif orientation == screen_orientation.top_left:
        angle = -90
    w, h = (height, width) if angle else (width, height)
    x1, y1, x2, y2 = content
    return angle, (x1 * w, y1 * h, (x2 - x1) * w, (y2 - y1) * h)


@lru_cache(maxsize=32)
def _font(size, bold):
    font = QFont("RocknRoll One")
    font.setFamilies(["RocknRoll One", "Meiryo", "Noto Sans CJK JP"])
    font.setPixelSize(size)
    font.setBold(bold)
    return font


@lru_cache(maxsize=96)
def _image(path, version=0):
    return QImage(str(path))


def _text(painter, x, y, width, height, value, *, size=19, color=_WHITE,
          align=Qt.AlignLeft, bold=False, fit=False):
    value = str(value)
    painter.setFont(_font(size, bold))
    if fit:
        while size > 8 and painter.fontMetrics().horizontalAdvance(value) > width:
            size -= 1
            painter.setFont(_font(size, bold))
    painter.setPen(QColor(color))
    text = painter.fontMetrics().elidedText(value, Qt.ElideRight, max(0, int(width)))
    painter.drawText(QRectF(x, y, width, height), int(align | Qt.AlignVCenter), text)


def _icon(painter, image, x, y, width, height):
    if image.isNull():
        return
    scale = min(width / image.width(), height / image.height())
    w, h = image.width() * scale, image.height() * scale
    painter.drawImage(QRectF(x + (width - w) / 2, y + (height - h) / 2, w, h), image)


def _lamp(painter, value, x, y, width, height):
    if value and 0 < value < len(RIVAL_LAMP_FILES):
        _icon(painter, _image(Path("resources") / RIVAL_LAMP_FILES[value]), x, y, width, height)


def _number(value):
    return f"{value:,}" if value is not None else "—"


def _band(painter, width, y, height, start, end):
    gradient = QLinearGradient(0, y, 0, y + height)
    gradient.setColorAt(0, QColor(start))
    gradient.setColorAt(1, QColor(end))
    painter.fillRect(QRectF(3, y, width - 6, height), gradient)


def _background(painter, width, height, border, fill):
    painter.fillRect(QRectF(0, 0, width, height), QColor(border))
    painter.fillRect(QRectF(3, 3, width - 6, height - 6), QColor(fill))


def _history(painter, width, height, song):
    row_height = 25 if height < 260 else 30
    items = song.get("items", ())[: min(8, (height - 106) // row_height)]
    _background(painter, width, 106 + len(items) * row_height, "#000077", "#ee070910")
    _band(painter, width, 3, 43, "#070840", "#23559b")
    chart = f'{song.get("display_difficulty") or song.get("difficulty", "")} {song.get("lv") or ""}'
    tier_s = song.get("gradeS_tier") or "—"
    tier_puc = song.get("PUC_tier") or "—"
    _text(painter, 12, 3, 96, 43, chart.strip(), size=20, bold=True, fit=True)
    _text(painter, 114, 3, width * .40 - 12, 43, f"S-Tier  {tier_s}",
          size=20, color=_SCORE, bold=True, fit=True)
    _text(painter, width * .62, 3, width * .38 - 12, 43, f"PUC  {tier_puc}",
          size=20, color=_EX, bold=True, fit=True)

    painter.fillRect(QRectF(3, 47, width - 6, 54), QColor("#883a4058"))
    best = song.get("best_score") or None
    _text(painter, 13, 47, 54, 54, "BEST", size=16, bold=True)
    _lamp(painter, song.get("best_lamp"), 67, 50, 42, 46)
    _text(painter, 115, 47, width * .55 - 115, 54, _number(best),
          size=24, color=_SCORE, align=Qt.AlignRight, bold=True, fit=True)
    _text(painter, width * .57, 47, width * .17, 54, _number(song.get("best_ex") or None),
          size=20, color=_EX, align=Qt.AlignRight, fit=True)
    _text(painter, width * .76, 47, width * .24 - 12, 54, f'VF {song.get("vf", 0) / 1000:.3f}',
          size=17, align=Qt.AlignRight, fit=True)

    for idx, item in enumerate(items):
        y = 103 + idx * row_height
        if idx % 2 == 0:
            painter.fillRect(QRectF(3, y, width - 6, row_height), QColor("#99202940"))
        _text(painter, 13, y, 120, row_height, item["date"], size=18)
        _lamp(painter, item.get("lamp"), 139, y + 1, 49, row_height - 2)
        grade = item.get("grade") or ""
        _text(painter, 192, y, 64, row_height, grade, color=_GRADE_COLORS.get(grade, _WHITE))
        _text(painter, 259, y, 130, row_height, _number(item.get("score")),
              align=Qt.AlignRight, size=20)
        _text(painter, 396, y, width - 408, row_height, _number(item.get("exscore")),
              color=_EX, align=Qt.AlignRight)


def _score_in_thousands(value, *, signed=False):
    if value is None:
        return "—"
    if abs(value) < 1000:
        return f"{value:+d}" if signed and value else str(value)
    sign = "-" if value < 0 else "+" if signed else ""
    return f"{sign}{abs(value) // 1000}k"


def _rivals(painter, width, height, rivals):
    row_height = 22
    shown = rivals[: (height - 25) // row_height]
    _background(painter, width, 25 + len(shown) * row_height, "#000077", "#ee05060c")
    narrow = width < 350
    if narrow:
        edges = (7, 29, width * .48, width * .60, width * .80, width - 7)
        labels = ("#", "PLAYER", "LAMP", "SCORE", "EX")
    else:
        edges = (7, 34, width * .38, width * .49, width * .72, width * .85, width - 7)
        labels = ("#", "PLAYER", "LAMP", "SCORE", "DIFF", "EX")
    for col, label in enumerate(labels):
        _text(painter, edges[col], 3, edges[col + 1] - edges[col] - 2, 19, label,
              size=10 if narrow else 13, align=Qt.AlignLeft if col == 1 else Qt.AlignHCenter, bold=True)
    for idx, row in enumerate(shown):
        y = 22 + idx * row_height
        if row.get("is_me"):
            painter.fillRect(QRectF(3, y, width - 6, row_height), QColor("#993c50b4"))
        rank = row.get("rank", "")
        _text(painter, edges[0], y, edges[1] - edges[0], row_height, rank,
              size=15 if narrow else 17, color="#ffdd44" if rank == 1 else "#aaaaff", bold=True)
        _text(painter, edges[1], y, edges[2] - edges[1] - 3, row_height, row["player"], size=15 if narrow else 16)
        _lamp(painter, row.get("lamp"), edges[2], y + 1, edges[3] - edges[2], row_height - 2)
        score = row.get("score")
        values = [(_score_in_thousands(score) if narrow else _number(score), _SCORE)]
        if not narrow:
            values.append((_score_in_thousands(row.get("diff"), signed=True), "#ccffcc"))
        values.append((_number(row.get("exscore")), _EX))
        for col, (value, color) in enumerate(values, 3):
            _text(painter, edges[col], y, edges[col + 1] - edges[col] - 3, row_height,
                  value, size=13 if narrow else 16, color=color, align=Qt.AlignRight, fit=True)


def _today(painter, width, height, items):
    _background(painter, width, height, "#654393", "#ed161024")
    _band(painter, width, 3, 25, "#372353", "#221735")
    _text(painter, 10, 3, width - 20, 25, f"TODAY'S RESULTS  ·  {len(items)}", size=16, bold=True)
    row_height = 29
    for idx, item in enumerate(items[: (height - 31) // row_height]):
        y = 28 + idx * row_height
        if item.get("is_score_updated"):
            painter.fillRect(QRectF(3, y, width - 6, row_height), QColor("#665b347c"))
        jacket_url = item.get("jacket_img", "")
        folder = "jackets" if jacket_url.startswith("../jackets/") else "resources"
        if jacket_url:
            _icon(painter, _image(Path(folder) / Path(jacket_url).name, item.get("jacket_version", 0)),
                  7, y + 1, 30, 27)
        _text(painter, 39, y, 35, row_height, item.get("lv", ""), color="#ffeb3b", size=17)
        _lamp(painter, item.get("lamp"), 75, y + 1, 41, row_height - 2)
        _text(painter, 119, y, 188, row_height, item["title"], size=19)
        score = item.get("score")
        _text(painter, 309, y, 100, row_height, _number(score), size=19, align=Qt.AlignRight, bold=True)
        grade = item.get("grade") or (calc_grade(score) if score is not None else "")
        _text(painter, 414, y, 47, row_height, grade, color=_GRADE_COLORS.get(grade, _WHITE), size=17)
        _text(painter, 463, y, width - 470, row_height, _number(item.get("exscore")),
              color=_EX, align=Qt.AlignRight, size=17)


_RENDERERS = {"history": _history, "rivals": _rivals, "today": _today}


def draw_overlay_panels(painter, panels):
    for name, (x, y, width, height), data in panels:
        painter.save()
        painter.translate(x, y)
        painter.setClipRect(QRectF(0, 0, width, height))
        _RENDERERS[name](painter, width, height, data)
        painter.restore()
