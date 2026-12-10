"""Utilities for saved result screenshots."""
from __future__ import annotations

import os
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


RESULT_FULL_SIZE = (1080, 1920)
RESULT_INFO_CROP_RECT = (0, 786, 1080, 1650)
RESULT_INFO_CROP_SIZE = (1080, 864)


def crop_result_info_area(img: Image.Image) -> Image.Image:
    """Return the result information area used for compact saved images."""
    if img.size == RESULT_INFO_CROP_SIZE:
        return img.copy()
    if img.size == RESULT_FULL_SIZE:
        return img.crop(RESULT_INFO_CROP_RECT).copy()
    return img.copy()


def expand_result_info_area(img: Image.Image) -> Image.Image:
    """Restore a compact result image to the normal 1080x1920 coordinate space."""
    if img.size != RESULT_INFO_CROP_SIZE:
        return img.copy()

    mode = img.mode
    if mode == 'P':
        img = img.convert('RGB')
        mode = img.mode

    background = (0, 0, 0, 0) if mode == 'RGBA' else 0 if mode == 'L' else (0, 0, 0)
    full = Image.new(mode, RESULT_FULL_SIZE, background)
    full.paste(img, (RESULT_INFO_CROP_RECT[0], RESULT_INFO_CROP_RECT[1]))
    return full

_RIVAL_LAMPS = (
    None, "log_lamp_failed.png", "log_lamp_clear.png", "log_lamp_hard.png",
    "log_lamp_exh.png", "log_lamp_uc.png", "log_lamp_puc.png",
)


@lru_cache
def _rival_font(size: int):
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for path in (
        windows_fonts / "meiryo.ttc",
        windows_fonts / "msgothic.ttc",
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


@lru_cache
def _rival_lamp(value: int, height: int) -> Image.Image | None:
    if not 0 < value < len(_RIVAL_LAMPS):
        return None
    try:
        with Image.open(Path("resources") / _RIVAL_LAMPS[value]) as source:
            icon = source.convert("RGBA")
            icon.thumbnail((70, height), Image.Resampling.LANCZOS)
            return icon
    except OSError:
        return None


def prepare_result_image(
    screen: Image.Image, *, crop: bool, rival_rows: Sequence[dict] = (),
) -> Image.Image:
    """通常保存と一時保存に同じリザルト画像の加工を適用する。"""
    image = crop_result_info_area(screen) if crop else screen
    if not rival_rows or image.size not in (RESULT_FULL_SIZE, RESULT_INFO_CROP_SIZE):
        return image

    compact = image.size == RESULT_INFO_CROP_SIZE
    # ブラスターゲージの下。カット時も同じ位置から描画する。
    left, right = 598, 1075
    top = 1528 - RESULT_INFO_CROP_RECT[1] if compact else 1528
    bottom = 859 if compact else 1713
    width = right - left
    available = bottom - top
    row_height = max(16, min(22, available // (len(rival_rows) + 1)))
    capacity = available // row_height - 1
    overflow = len(rival_rows) > capacity
    shown = rival_rows[:capacity - int(overflow)]
    height = row_height * (1 + len(shown) + int(overflow))

    panel = Image.new("RGBA", (width, height), (12, 18, 28, 225))
    draw = ImageDraw.Draw(panel)
    font = _rival_font(row_height - 3)
    header = (208, 230, 255, 255)
    white = (255, 255, 255, 255)
    draw.rectangle((0, 0, width - 1, row_height - 1), fill=(36, 56, 78, 250))
    for x, label, anchor in ((24, "#", "mm"), (45, "PLAYER", "lm"), (252, "LAMP", "mm"),
                             (381, "SCORE", "rm"), (466, "EX SCORE", "rm")):
        draw.text((x, row_height // 2), label, font=font, fill=header, anchor=anchor)

    for row_number, row in enumerate(shown, 1):
        y = row_number * row_height
        center_y = y + row_height // 2
        if row.get("is_me"):
            draw.rectangle((0, y, width - 1, y + row_height - 1), fill=(44, 74, 96, 245))
        elif row_number % 2 == 0:
            draw.rectangle((0, y, width - 1, y + row_height - 1), fill=(24, 33, 49, 230))
        name = " ".join(str(row.get("player") or "").split())[:64]
        if draw.textlength(name, font=font) > 155:
            while name and draw.textlength(name + "…", font=font) > 155:
                name = name[:-1]
            name += "…"
        draw.text((24, center_y), str(row["rank"]), font=font, fill=white, anchor="mm")
        draw.text((45, center_y), name, font=font, fill=white, anchor="lm")
        icon = _rival_lamp(row.get("lamp") or 0, row_height - 2)
        if icon is not None:
            panel.alpha_composite(icon, (252 - icon.width // 2, center_y - icon.height // 2))
        for x, key in ((381, "score"), (466, "exscore")):
            score = row.get(key)
            draw.text((x, center_y), f"{score:,}" if score is not None else "—",
                      font=font, fill=white, anchor="rm")

    if overflow:
        draw.text((width // 2, height - row_height // 2),
                  f"+{len(rival_rows) - len(shown)}", font=font, fill=header, anchor="mm")
    output = image.convert("RGB")
    output.paste(panel, (left, top), panel)
    return output
