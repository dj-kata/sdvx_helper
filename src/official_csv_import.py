"""AC公式CSVとsdvx_helperの自己ベストCSVを読み込む。"""

import csv
import io
from decimal import Decimal, InvalidOperation
from pathlib import Path

from src.classes import clear_lamp, detect_mode
from src.funcs import convert_difficulty, convert_lamp
from src.result import OneResult

_ARCADE_FIELDS = ("楽曲名", "難易度", "クリアランク", "ハイスコア", "楽曲レベル", "exスコア")
_HELPER_FIELDS = ("title", "difficulty", "lamp", "score", "lv", "exscore")


def read_score_csv(path: str) -> tuple[list[OneResult], int, bool]:
    """自己ベスト、読み飛ばした行数、AC形式かどうかを返す。"""
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932")

    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    reader.fieldnames = [name.strip().casefold() for name in reader.fieldnames or []]
    header = set(reader.fieldnames)
    if set(_ARCADE_FIELDS[:4]) <= header:
        fields = _ARCADE_FIELDS
    elif set(_HELPER_FIELDS[:4]) <= header:
        fields = _HELPER_FIELDS
    else:
        raise ValueError("対応するスコアCSVの列が見つかりません。")

    results = []
    skipped = 0
    for row in reader:
        title = row.get(fields[0]) or ""
        chart, lamp_text, score_text, level_text, ex_text = (
            (row.get(field) or "").strip() for field in fields[1:]
        )
        chart_type = convert_difficulty(chart)
        lamp = convert_lamp(lamp_text.upper())
        try:
            score = int(score_text.replace(",", ""))
            level = int(Decimal(level_text)) if level_text else None
            exscore = int(ex_text.replace(",", "")) if ex_text else None
        except (ValueError, InvalidOperation, OverflowError):
            skipped += 1
            continue
        if (
            not title.strip() or chart_type is None or lamp == clear_lamp.noplay
            or not 0 <= score <= 10_000_000
            or (level is not None and not 1 <= level <= 20)
            or (exscore is not None and exscore < 0)
        ):
            skipped += 1
            continue
        results.append(OneResult(
            title=title, difficulty=chart_type, lamp=lamp, score=score,
            exscore=exscore or None, level=level, detect_mode=detect_mode.csv_best,
        ))
    return results, skipped, fields == _ARCADE_FIELDS
