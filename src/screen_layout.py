"""Screen-coordinate layout constants for SDVX recognition.

All rectangles use the normalized portrait coordinate space: 1080 x 1920.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Point:
    """summary 画像などの貼り付け位置を表す2次元座標。"""

    x: int
    y: int


@dataclass(frozen=True)
class Rect:
    """1080x1920 の正規化済み縦画面上にある切り出し矩形。"""

    x: int
    y: int
    w: int
    h: int

    @property
    def box(self) -> tuple[int, int, int, int]:
        """Return a PIL-compatible crop box: (left, top, right, bottom)."""
        return (self.x, self.y, self.x + self.w, self.y + self.h)


@dataclass(frozen=True)
class ScreenDetectLayout:
    """現在の画面種別を判定するためのハッシュ比較用領域。"""

    onselect: Rect
    ondetect: Rect
    onplay1: Rect
    onplay2: Rect
    onresult_val0: Rect
    onresult_val1: Rect
    onresult_head: Rect
    onresult_enable_head: bool


@dataclass(frozen=True)
class SelectLayout:
    """選曲画面からジャケット、難易度、ランプ、スコア類を読むための領域。"""

    jacket: Rect
    edit_title_left: Rect
    edit_title_right: Rect
    novice: Rect
    advanced: Rect
    exhaust: Rect
    append: Rect
    lamp: Rect
    arcade: Rect
    has_exscore: Rect
    score_large: tuple[Rect, ...]
    score_small: tuple[Rect, ...]
    exscore: tuple[Rect, ...]


@dataclass(frozen=True)
class InfoLayout:
    """楽曲情報画面から曲名、難易度、BPM、制作者情報などを切り出す領域。"""

    jacket: Rect
    title: Rect
    level: Rect
    difficulty: Rect
    bpm: Rect
    effector: Rect
    illustrator: Rect


@dataclass(frozen=True)
class PlayLayout:
    """プレー中/リザルト共通で参照するランプ、ゲージ、VF表示などの領域。"""

    lamp: Rect
    gauge: Rect
    vf: Rect
    player_class: Rect
    blastermax: Rect
    gauge_clear_threshold: int
    gauge_hard_threshold: int


@dataclass(frozen=True)
class ResultLayout:
    """通常スコアメインのリザルト画面から読み取る各パーツの領域。

    トリミングモードの有無に関わらず、1080x1920 の正規化済み縦画面に対する
    座標を指定する。
    """

    jacket: Rect
    difficulty: Rect
    lamp: Rect
    gauge: Rect
    score_large: tuple[Rect, ...]
    score_small: tuple[Rect, ...]
    exscore: tuple[Rect, ...]
    bestscore: tuple[Rect, ...]
    bestexscore: tuple[Rect, ...]
    score_mode_detect_marker: Rect


@dataclass(frozen=True)
class ResultLayoutExScoreMode:
    """EXスコアメインのリザルト画面から score / exscore などを読む領域。

    通常スコアメインとは数字の位置とフォントが異なるため、ResultLayout とは
    別に定義する。
    """

    score: tuple[Rect, ...]
    exscore: tuple[Rect, ...]
    bestscore: tuple[Rect, ...]
    bestexscore: tuple[Rect, ...]


@dataclass(frozen=True)
class SummaryLayout:
    """out/summary_*.png を生成するための切り出し領域と貼り付け先座標。

    crop_* はリザルト画像から取り出す矩形、pos_* は summary 行内で貼り付ける
    左上座標を表す。score / rate は通常スコアメインと EXスコアメインで
    別座標を持つ。
    """

    max_rows: int
    row_size: int
    margin: int
    full_width: int
    small_width: int
    crop_title: Rect
    crop_title_small: Rect
    crop_difficulty: Rect
    crop_rate: Rect
    crop_score: Rect
    crop_rate_exscore_mode: Rect
    crop_score_exscore_mode: Rect
    crop_jacket: Rect
    crop_rank: Rect
    crop_info: Rect
    pos_title: Point
    pos_title_small: Point
    pos_difficulty: Point
    pos_difficulty_small: Point
    pos_rate: Point
    pos_score: Point
    pos_score_small: Point
    pos_jacket: Point
    pos_jacket_small: Point
    pos_rank: Point
    pos_rank_small: Point
    pos_lamp: Point
    pos_lamp_small: Point
    parts: tuple[str, ...]
    small_parts: tuple[str, ...]

    def crop(self, name: str, *, is_exscore_mode: bool = False) -> Rect:
        """指定した summary パーツ名に対応する切り出し矩形を返す。

        is_exscore_mode=True の場合、score / rate は EXスコアメイン表示用の
        crop_score_exscore_mode / crop_rate_exscore_mode を返す。
        """
        if is_exscore_mode and name in ("rate", "score"):
            return getattr(self, f"crop_{name}_exscore_mode")
        return getattr(self, f"crop_{name}")


@dataclass(frozen=True)
class TimingLayout:
    """画面遷移後の認識待機時間や追加キャプチャ待ち時間。"""

    detect_wait: float
    detect_capture_delay: float


DETECT = ScreenDetectLayout(
    onselect=Rect(50, 650, 40, 150),
    ondetect=Rect(340, 250, 400, 35),
    onplay1=Rect(0, 420, 131, 88),
    onplay2=Rect(15, 876, 296, 16),
    onresult_val0=Rect(340, 1600, 200, 40),
    onresult_val1=Rect(30, 1390, 210, 40),
    onresult_head=Rect(0, 0, 1080, 150),
    onresult_enable_head=False,
)

SELECT = SelectLayout(
    jacket=Rect(94, 242, 352, 352),
    edit_title_left=Rect(148, 912, 384, 68),
    edit_title_right=Rect(648, 1002, 408, 42),
    novice=Rect(68, 1044, 62, 12),
    advanced=Rect(182, 1044, 62, 12),
    exhaust=Rect(297, 1044, 62, 12),
    append=Rect(411, 1044, 62, 12),
    lamp=Rect(344, 840, 56, 50),
    arcade=Rect(251, 808, 50, 10),
    has_exscore=Rect(440, 1148, 77, 15),
    score_large=(
        Rect(18, 823, 42, 40),
        Rect(63, 823, 42, 40),
        Rect(108, 823, 42, 40),
        Rect(153, 823, 42, 40),
    ),
    score_small=(
        Rect(199, 840, 24, 24),
        Rect(227, 840, 24, 24),
        Rect(255, 840, 24, 24),
        Rect(283, 840, 24, 24),
    ),
    exscore=(
        Rect(125, 879, 12, 14),
        Rect(138, 879, 12, 14),
        Rect(151, 879, 12, 14),
        Rect(164, 879, 12, 14),
        Rect(177, 879, 12, 14),
    ),
)

INFO = InfoLayout(
    jacket=Rect(237, 387, 607, 607),
    title=Rect(201, 1091, 678, 122),
    level=Rect(908, 1107, 91, 86),
    difficulty=Rect(917, 1172, 73, 12),
    bpm=Rect(92, 1127, 74, 46),
    effector=Rect(313, 1275, 489, 28),
    illustrator=Rect(313, 1333, 489, 28),
)

PLAY = PlayLayout(
    lamp=Rect(630, 930, 230, 50),
    gauge=Rect(730, 1200, 100, 16),
    vf=Rect(317, 1529, 96, 36),
    player_class=Rect(184, 1514, 118, 58),
    blastermax=Rect(356, 1582, 58, 19),
    gauge_clear_threshold=10,
    gauge_hard_threshold=15,
)

RESULT = ResultLayout(
    jacket=Rect(57, 916, 263, 263),
    difficulty=Rect(55, 870, 138, 30),
    lamp=PLAY.lamp,
    gauge=PLAY.gauge,
    score_large=(
        Rect(431, 1069, 52, 51),
        Rect(489, 1069, 52, 51),
        Rect(547, 1069, 52, 51),
        Rect(605, 1069, 52, 51),
    ),
    score_small=(
        Rect(662, 1089, 32, 31),
        Rect(698, 1089, 32, 31),
        Rect(734, 1089, 32, 31),
        Rect(770, 1089, 32, 31),
    ),
    exscore=(
        Rect(532, 1145, 16, 19),
        Rect(550, 1145, 16, 19),
        Rect(568, 1145, 16, 19),
        Rect(586, 1145, 16, 19),
        Rect(604, 1145, 16, 19),
    ),
    bestscore=(
        Rect(837, 1088, 14, 14),
        Rect(851, 1088, 14, 14),
        Rect(865, 1088, 14, 14),
        Rect(879, 1088, 14, 14),
        Rect(893, 1088, 14, 14),
        Rect(907, 1088, 14, 14),
        Rect(921, 1088, 14, 14),
        Rect(935, 1088, 14, 14),
    ),
    bestexscore=(
        Rect(912, 1140, 14, 14),
        Rect(926, 1140, 14, 14),
        Rect(940, 1140, 14, 14),
        Rect(954, 1140, 14, 14),
        Rect(968, 1140, 14, 14),
    ),
    # リザルト画面について通常スコアかEXスコアかを判別するのに利用
    score_mode_detect_marker=Rect(816, 1069, 107, 13),
)

# EXスコアモードのリザルト画面
RESULT_EX = ResultLayoutExScoreMode(
    score=(
        Rect(843, 1138, 16, 19),
        Rect(863, 1138, 16, 19),
        Rect(883, 1138, 16, 19),
        Rect(903, 1138, 16, 19),
        Rect(923, 1138, 16, 19),
        Rect(943, 1138, 16, 19),
        Rect(963, 1138, 16, 19),
        Rect(983, 1138, 16, 19),
    ),
    exscore=(
        Rect(439 - 1, 1069, 52, 51),
        Rect(496 - 1, 1069, 52, 51),
        Rect(553 - 1, 1069, 52, 51),
        Rect(610 - 1, 1069, 52, 51),
        Rect(667 - 1, 1069, 52, 51),
    ),
    bestscore=(
        Rect(837, 1088, 14, 14),
        Rect(851, 1088, 14, 14),
        Rect(865, 1088, 14, 14),
        Rect(879, 1088, 14, 14),
        Rect(893, 1088, 14, 14),
        Rect(907, 1088, 14, 14),
        Rect(921, 1088, 14, 14),
        Rect(935, 1088, 14, 14),
    ),
    bestexscore=(
        Rect(912, 1140, 14, 14),
        Rect(926, 1140, 14, 14),
        Rect(940, 1140, 14, 14),
        Rect(954, 1140, 14, 14),
        Rect(968, 1140, 14, 14),
    ),
)

SUMMARY = SummaryLayout(
    max_rows=30,
    row_size=40,
    margin=20,
    full_width=960,
    small_width=590,
    crop_title=Rect(389, 996, 527, 30),
    crop_title_small=Rect(389, 996, 287, 30),
    crop_difficulty=Rect(55, 870, 138, 30),
    # 通常スコアメイン表示時の summary 用切り出し座標。
    crop_rate=Rect(690, 1142, 97, 25),
    crop_score=Rect(431, 1067, 230, 55),
    # EXスコアメイン表示時の summary 用切り出し座標。
    crop_rate_exscore_mode=Rect(608, 1134, 109, 35),
    crop_score_exscore_mode=Rect(842, 1137, 77, 21),
    crop_jacket=Rect(57, 916, 263, 263),
    crop_rank=Rect(958, 1034, 88, 78),
    crop_info=Rect(379, 1001, 527, 65),
    pos_title=Point(150, 20),
    pos_title_small=Point(150, 20),
    pos_difficulty=Point(70, 28),
    pos_difficulty_small=Point(70, 28),
    pos_rate=Point(865, 25),
    pos_score=Point(682, 25),
    pos_score_small=Point(442, 25),
    pos_jacket=Point(20, 17),
    pos_jacket_small=Point(20, 17),
    pos_rank=Point(780, 22),
    pos_rank_small=Point(540, 22),
    pos_lamp=Point(830, 22),
    pos_lamp_small=Point(540, 22),
    parts=("jacket", "difficulty", "title", "score", "rank", "rate", "lamp"),
    small_parts=(
        "jacket_small",
        "difficulty_small",
        "title_small",
        "score_small",
        "lamp_small",
    ),
)

TIMING = TimingLayout(
    detect_wait=1.5,
    detect_capture_delay=0.2,
)
