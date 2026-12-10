"""スマホ向けHTTPサーバから開くv2レシート画像を生成する。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


WIDTH = 1200
PADDING = 18
ROW_HEIGHT = 82
JACKET_SIZE = 64

_DIFF_COLORS = {
    "NOV": (116, 199, 255),
    "ADV": (255, 227, 110),
    "EXH": (255, 119, 119),
    "MXM": (224, 224, 224),
    "INF": (210, 130, 255),
    "GRV": (255, 145, 200),
    "HVN": (255, 240, 170),
    "VVD": (255, 145, 145),
    "XCD": (150, 255, 230),
    "ULT": (255, 180, 100),
}

_LAMP_FILES = {
    1: "log_lamp_failed.png",
    2: "log_lamp_clear.png",
    3: "log_lamp_hard.png",
    4: "log_lamp_exh.png",
    5: "log_lamp_uc.png",
    6: "log_lamp_puc.png",
}


def _font(size: int, *, bold: bool = False) -> ImageFont.ImageFont:
    windows_fonts = Path("C:/Windows/Fonts")
    candidates = (
        windows_fonts / ("meiryob.ttc" if bold else "meiryo.ttc"),
        Path("/mnt/c/Windows/Fonts") / ("meiryob.ttc" if bold else "meiryo.ttc"),
        Path(
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
            if bold
            else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
        ),
        Path(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ),
    )
    for path in candidates:
        try:
            if path.is_file():
                return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    suffix = "…"
    while text and draw.textlength(text + suffix, font=font) > width:
        text = text[:-1]
    return text + suffix


def _open_asset(path: str | Path, size: tuple[int, int]) -> Image.Image | None:
    try:
        with Image.open(path) as source:
            image = source.convert("RGBA")
            image.thumbnail(size, Image.Resampling.LANCZOS)
            return image.copy()
    except (OSError, ValueError):
        return None


def _draw_gradient(image: Image.Image) -> None:
    draw = ImageDraw.Draw(image)
    for y in range(image.height):
        ratio = y / max(1, image.height - 1)
        color = (
            int(10 + 10 * ratio),
            int(10 + 5 * ratio),
            int(31 + 18 * ratio),
            255,
        )
        draw.line((0, y, image.width, y), fill=color)


def generate_v2_receipt_image(items: list[dict]) -> bytes:
    """today_result.html相当の行レイアウトをPNGとして返す。"""
    row_count = max(1, len(items))
    height = PADDING * 2 + row_count * ROW_HEIGHT
    image = Image.new("RGBA", (WIDTH, height), (10, 10, 31, 255))
    _draw_gradient(image)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (10, 8, WIDTH - 10, height - 8),
        radius=12,
        fill=(24, 16, 43, 235),
        outline=(160, 80, 220, 100),
        width=2,
    )

    fonts = {
        "level": _font(30, bold=True),
        "title": _font(25, bold=True),
        "score": _font(27, bold=True),
        "grade": _font(24, bold=True),
        "ex": _font(20),
        "empty": _font(28, bold=True),
    }
    if not items:
        message = "NO RESULTS"
        box = draw.textbbox((0, 0), message, font=fonts["empty"])
        draw.text(
            ((WIDTH - (box[2] - box[0])) / 2, (height - (box[3] - box[1])) / 2),
            message,
            font=fonts["empty"],
            fill=(170, 170, 190),
        )

    for index, item in enumerate(items):
        y = PADDING + index * ROW_HEIGHT
        if index:
            draw.line((20, y, WIDTH - 20, y), fill=(255, 255, 255, 18), width=1)
        if item.get("is_score_updated"):
            draw.rectangle(
                (16, y + 1, WIDTH - 16, y + ROW_HEIGHT - 1),
                fill=(180, 80, 255, 20),
            )

        jacket = _open_asset(
            item.get("jacket_path") or "resources/no_jacket.png",
            (JACKET_SIZE, JACKET_SIZE),
        )
        if jacket is not None:
            image.alpha_composite(jacket, (24, y + 9))

        level = str(item.get("lv") or "")
        draw.text((104, y + 22), level, font=fonts["level"], fill=(255, 235, 59))

        lamp_value = int(item.get("lamp") or 0)
        lamp_file = _LAMP_FILES.get(lamp_value)
        if lamp_file:
            lamp = _open_asset(Path("resources") / lamp_file, (68, 48))
            if lamp is not None:
                image.alpha_composite(lamp, (166 + (68 - lamp.width) // 2, y + 17))

        diff = str(item.get("difficulty") or "").upper()
        title = _fit_text(draw, str(item.get("title") or ""), fonts["title"], 500)
        draw.text((250, y + 24), title, font=fonts["title"], fill=_DIFF_COLORS.get(diff, (255, 255, 255)))

        score = int(item.get("score") or 0)
        score_text = str(score // 10_000) if score else "0"
        score_color = (255, 204, 255) if item.get("is_score_updated") else (170, 170, 180)
        draw.text((850, y + 23), score_text, font=fonts["score"], fill=score_color, anchor="ra")

        grade = str(item.get("grade") or "")
        grade_color = (255, 221, 0) if grade == "S" else (238, 238, 238)
        draw.text((925, y + 25), grade, font=fonts["grade"], fill=grade_color, anchor="ma")

        exscore = int(item.get("exscore") or 0)
        max_exscore = int(item.get("max_exscore") or 0)
        if max_exscore:
            diff_from_max = max(max_exscore - exscore, 0)
            ex_text = "MAX" if not diff_from_max else (
                f"MAX-{diff_from_max:,}" if exscore / max_exscore >= 0.98
                else f"{exscore / max_exscore * 100:.1f}%"
            )
        else:
            ex_text = f"{exscore:,}" if exscore else ""
        draw.text((1170, y + 29), ex_text, font=fonts["ex"], fill=(170, 170, 255), anchor="ra")

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
