"""SDVX楽曲データベース。resources/musiclistv3.sdvxh をラップする。

musiclistv3.sdvxhの構造:
  jacket[diff][title]  = hash_hex  # ジャケット画像のaverage_hashヘックス文字列
  info[diff][title]    = hash_hex  # 曲名表示部分のhash（補助照合用）
  titles[title]        = [title, artist, bpm, nov_lv, adv_lv, exh_lv, mxm_lv, title_v1?]
  gradeS_lv{N}         = {title: '1', ...}  # グレードS対象曲リスト(lv17/18/19)

diffキー: 'nov' / 'adv' / 'exh' / 'APPEND'  (MXM/INF両方ともAPPEND)
"""
from __future__ import annotations

import bz2
import io
import os
import sys
import pickle
import traceback
from pathlib import Path
from time import perf_counter_ns
from typing import Dict, NamedTuple, Optional

import imagehash

from src.select_hybrid import Decision
from src.select_shadow import Shadow, load_shadow

try:
    import requests
    _REQUESTS_AVAILABLE = True
except ImportError:
    _REQUESTS_AVAILABLE = False

from src.classes import difficulty
from src.konaste import correct_titles
from src.logger import get_logger

logger = get_logger(__name__)

# Source and frozen packages must never select a master from an unrelated cwd.
_APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
_MUSICLIST_V3_PATH = _APP_ROOT / 'resources' / 'musiclistv3.sdvxh'
_MUSICLIST_V3_URL = os.environ.get(
    'SDVXH_MUSICLIST_V3_URL',
    'https://raw.githubusercontent.com/dj-kata/sdvx_helper/main/resources/musiclistv3.sdvxh',
)
_MUSICLIST_V3_TIMEOUT = (3.05, 10)

# ジャケット照合でこの距離以上なら「未登録曲」とみなす
JACKET_MATCH_THRESHOLD = 10


def _load_musiclist_payload(payload: bytes) -> dict:
    """bz2圧縮pickleの楽曲DBを読み込み、最低限の構造を検証する。"""
    with bz2.BZ2File(io.BytesIO(payload), 'rb') as f:
        data = pickle.load(f)

    if not isinstance(data, dict):
        raise ValueError('musiclistv3.sdvxh のルートが dict ではありません')
    titles = data.get('titles')
    if not isinstance(titles, dict) or not titles:
        raise ValueError('musiclistv3.sdvxh に titles がありません')
    if not isinstance(data.get('jacket'), dict):
        raise ValueError('musiclistv3.sdvxh に jacket がありません')

    for title, row in titles.items():
        if not isinstance(title, str) or not isinstance(row, (list, tuple)) or len(row) < 7:
            raise ValueError(f'musiclistv3.sdvxh の titles 形式が不正です: {title!r}')
    return data


def update_musiclist_from_remote() -> bool:
    """GitHub 上の resources/musiclistv3.sdvxh を取得し、更新があれば置き換える。

    壊れたDBで既存ファイルを上書きしないよう、ダウンロード内容は展開と構造確認を
    通過した場合だけ原子的に置き換える。
    """
    if not _REQUESTS_AVAILABLE:
        logger.warning('requests ライブラリが未インストールのため musiclistv3.sdvxh 更新をスキップします')
        return False

    try:
        logger.info(f'musiclistv3.sdvxh 更新確認: {_MUSICLIST_V3_URL}')
        response = requests.get(_MUSICLIST_V3_URL, timeout=_MUSICLIST_V3_TIMEOUT)
        response.raise_for_status()
        payload = response.content
        _load_musiclist_payload(payload)

        try:
            current_payload = _MUSICLIST_V3_PATH.read_bytes()
        except FileNotFoundError:
            current_payload = b''

        if payload == current_payload:
            logger.info('musiclistv3.sdvxh は最新です')
            return False

        _MUSICLIST_V3_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = _MUSICLIST_V3_PATH.with_suffix(_MUSICLIST_V3_PATH.suffix + '.tmp')
        tmp_path.write_bytes(payload)
        tmp_path.replace(_MUSICLIST_V3_PATH)
        logger.info(f'musiclistv3.sdvxh 更新完了: {len(payload)} bytes')
        return True
    except Exception:
        logger.warning(f'musiclistv3.sdvxh 更新失敗:\n{traceback.format_exc()}')
        return False


class OneSongInfo:
    """1曲分の楽曲情報"""
    def __init__(self,
                 title:  str,
                 artist: str,
                 bpm:    str,
                 nov_lv: int,
                 adv_lv: int,
                 exh_lv: int,
                 mxm_lv: int,
                 title_v1: str | None = None,
                 jacket_hashes: Dict[difficulty, str] | None = None,
                 info_hashes: Dict[difficulty, str] | None = None,
                 ):
        self.title    = title
        self.title_v1 = title_v1 or None
        self.artist   = artist
        self.bpm      = bpm   # "5-315" のような文字列
        self.jacket_hashes: Dict[difficulty, str] = jacket_hashes or {}
        self.info_hashes: Dict[difficulty, str] = info_hashes or {}

        # 難易度別レベル（0は未収録を示す）
        self._levels: Dict[difficulty, int] = {
            difficulty.novice:   nov_lv,
            difficulty.advanced: adv_lv,
            difficulty.exhaust:  exh_lv,
            difficulty.maximum:  mxm_lv,  # MXM/INF/GRV/HVN/VVD/XCD は全て maximum
        }

    def get_level(self, diff: difficulty) -> Optional[int]:
        """指定難易度のレベルを返す。未収録（0）はNoneを返す。"""
        lv = self._levels.get(diff)
        return lv if lv else None

    @property
    def levels(self) -> Dict[difficulty, int]:
        return self._levels

    def get_jacket_hash(self, diff: difficulty) -> Optional[str]:
        return self.jacket_hashes.get(diff)

    def get_info_hash(self, diff: difficulty) -> Optional[str]:
        return self.info_hashes.get(diff)

    def __str__(self):
        diffs = ' / '.join(
            f"{d}:{lv}" for d, lv in self._levels.items()
            if lv and d in (difficulty.novice, difficulty.advanced, difficulty.exhaust, difficulty.maximum)
        )
        return f"{self.title} [{self.artist}] BPM:{self.bpm} ({diffs})"


class _Snapshot(NamedTuple):
    master: dict
    songs: dict[str, OneSongInfo]
    aliases: dict[str, str]
    shadow: Shadow | None


class SongDatabase:
    """楽曲DBをロードし、ジャケット照合・楽曲情報提供を行うクラス"""

    def __init__(self):
        self.revision = 0
        self._snapshot = _Snapshot({}, {}, {}, None)
        self.load()

    @property
    def _songs(self):
        return self._snapshot.songs

    def load(self):
        """Build the master and optional select index from the same bytes."""
        try:
            payload = _MUSICLIST_V3_PATH.read_bytes()
            master = pickle.loads(bz2.decompress(payload))
            correct_titles(master["titles"])
            songs, aliases = self._build_song_cache(master)
            shadow = load_shadow(payload, master.get('titles', {}), self._snapshot.shadow)
            self._snapshot = _Snapshot(master, songs, aliases, shadow)
            self.revision += 1
            logger.info(f"{_MUSICLIST_V3_PATH} 読み込み完了: {len(songs)} 曲")
        except Exception:
            logger.error(f"楽曲DBの読み込みに失敗しました:\n{traceback.format_exc()}")

    def _build_song_cache(self, master):
        songs = {}
        aliases = {}
        for title, data in master.get('titles', {}).items():
            if len(data) < 7:
                continue
            title_v1 = data[7] if len(data) > 7 else None
            jacket_hashes = self._collect_hashes(master, 'jacket', title)
            info_hashes = self._collect_hashes(master, 'info', title)
            info = OneSongInfo(
                title=data[0], artist=data[1], bpm=data[2],
                nov_lv=data[3], adv_lv=data[4], exh_lv=data[5], mxm_lv=data[6],
                title_v1=title_v1,
                jacket_hashes=jacket_hashes,
                info_hashes=info_hashes,
            )
            songs[title] = info
            if info.title_v1 and info.title_v1 != info.title:
                aliases[info.title_v1] = info.title
        return songs, aliases

    def _collect_hashes(self, master, section: str, title: str) -> Dict[difficulty, str]:
        """musiclistのhash辞書から指定曲の難易度別hashをコピーする。"""
        result: Dict[difficulty, str] = {}
        section_data = master.get(section, {})
        for diff in difficulty:
            h = section_data.get(diff.to_db_key(), {}).get(title)
            if h:
                result[diff] = h
        return result

    def get_song_info(self, title: str) -> Optional[OneSongInfo]:
        """曲名から楽曲情報を返す。未登録ならNone。"""
        return self._songs.get(title)

    def has_chart(self, title: str, diff: difficulty) -> bool:
        """指定譜面がmaya2/portalマスタに存在するかを返す。"""
        info = self.get_song_info(title)
        return bool(info and info.get_level(diff))

    def convert_v1_title(self, title: str) -> str:
        """v1表記の曲名をv2(portal)表記へ変換する。対応がなければ元の曲名を返す。"""
        if title in self._songs:
            return title
        return self._snapshot.aliases.get(title, title)

    def identify_jacket(self, jacket_img, diff: difficulty) -> Optional[str]:
        """ジャケット画像のaverage_hashで最近傍の曲名を返す。

        Args:
            jacket_img: PIL.Image — ジャケット領域の切り出し画像
            diff: difficulty — 現在の難易度（DBキー選択に使用）

        Returns:
            str: 曲名。JACKET_MATCH_THRESHOLD以上離れていればNone。
        """
        return self._match(self._songs, jacket_img, diff)

    def set_select_source(self, *, spout, japanese):
        self._select_source_ok = spout is True and japanese is True

    def select_frame_failed(self):
        shadow = self._snapshot.shadow
        if shadow and shadow.hybrid and shadow.hybrid.limits and getattr(self, "_select_source_ok", False):
            shadow.last = dict(held=True, decision="frame_error", selected_key=None)
            return True
        return False

    def identify_select(self, screen, jacket_img, diff, margin) -> Decision:
        snapshot = self._snapshot
        shadow = snapshot.shadow
        if shadow is None:
            return Decision(self.identify_jacket(jacket_img, diff), "legacy")

        shadow.last = None
        if shadow.hybrid and shadow.hybrid.limits and getattr(self, "_select_source_ok", False):
            try:
                if shadow.hybrid.use_priority(True, diff.to_db_key(), margin):
                    return shadow.compare(screen, diff, margin, None, (), 0, priority=True)
            except Exception as exc:
                shadow.last_error = type(exc).__name__
                shadow.last = dict(held=True, decision="frame_error", selected_key=None)
                return Decision(None, "frame_error", True)
        scores = []
        start = perf_counter_ns()
        title = self._match(snapshot.songs, jacket_img, diff, scores)
        try:
            shadow.last = None
            return shadow.compare(screen, diff, margin, title, scores, perf_counter_ns() - start)
        except Exception as exc:  # noqa: BLE001 - optional diagnostic boundary
            # Comparison or diagnostic I/O must not suppress a legacy result.
            error = type(exc).__name__
            if shadow.log and shadow.last_error != error:
                logger.warning("select shadow: comparison unavailable (%s)", error)
            shadow.last_error = error
        return Decision(title, "legacy_unavailable")

    @staticmethod
    def _match(songs, jacket_img, diff, scores=None):
        hash_jacket = imagehash.average_hash(jacket_img)
        min_dist = JACKET_MATCH_THRESHOLD
        best_title = None

        for info in songs.values():
            hash_hex = info.get_jacket_hash(diff)
            if not hash_hex:
                continue
            try:
                dist = abs(imagehash.hex_to_hash(hash_hex) - hash_jacket)
            except Exception:
                continue
            if scores is not None:
                scores.append((dist, info.title))
            if dist < min_dist:
                min_dist = dist
                best_title = info.title

        return best_title

    def get_gradeS_titles(self, level: int) -> list[str]:
        """指定レベルのグレードS対象曲タイトルのリストを返す（lv17/18/19のみ収録）。"""
        key = f'gradeS_lv{level}'
        raw: dict = self._snapshot.master.get(key, {})
        return [title for title, val in raw.items() if val == '1']

    def __len__(self):
        return len(self._songs)
