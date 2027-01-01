"""SDVX ライバルスコアデータの取得・管理モジュール

sdvx_helper の out/sdvx_score.csv 形式、および SDVX Helper Portal API を扱う。
CSV ヘッダー: LV, Title, Difficulty, Lamp, Score, EXScore, Grade, VF, Last Played
"""
import bz2
import csv
import io
import os
import pickle
import re
import traceback
import datetime
import threading
import unicodedata
from contextlib import contextmanager, nullcontext
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable, Dict, List, Tuple, Optional

from PySide6.QtCore import QObject, QThread, Signal, Qt

from src.konaste import ambiguous_append
from src.classes import clear_lamp
from src.funcs import convert_lamp, convert_difficulty
from src.logger import get_logger
from src.database_sqlite import SQLiteDatabase

logger = get_logger(__name__)

_TITLE_SPACE_TRANSLATION = str.maketrans({
    '\u00a0': ' ',  # no-break space used in arcade CSV exports
    '\u202f': ' ',  # narrow no-break space
    '\u3000': ' ',  # ideographic space
})


def _normalize_title(title: str) -> str:
    """CSVなど外部データ由来の曲名をDB照合用に軽く正規化する。"""
    return title.translate(_TITLE_SPACE_TRANSLATION)


def _normalize_header(header: str) -> str:
    """CSVヘッダーを表記ゆれに強い比較キーへ変換する。"""
    normalized = unicodedata.normalize('NFKC', header or '').strip().lower()
    return re.sub(r'[\s_\-()（）]+', '', normalized)


def _parse_positive_int(value: str) -> Optional[int]:
    """カンマ入り数値などを int に変換し、0/空欄は未記録として None を返す。"""
    normalized = unicodedata.normalize('NFKC', value or '').strip()
    if not normalized:
        return None
    digits = re.sub(r'[,\s]', '', normalized)
    if not digits.isdigit():
        return None
    parsed = int(digits)
    return parsed if parsed > 0 else None


def _normalize_token(value: str) -> str:
    """ランプ/難易度などの短い識別子を比較用に正規化する。"""
    return unicodedata.normalize('NFKC', value or '').strip().upper()


class RivalScoreEntry:
    """1譜面分のライバルスコア"""
    __slots__ = ('lamp', 'score', 'exscore')

    def __init__(self):
        self.lamp:    clear_lamp    = clear_lamp.noplay
        self.score:   int           = 0
        self.exscore: Optional[int] = None


class RivalData:
    """1ライバルの全スコアデータ"""

    def __init__(self, name: str, source: str = 'csv'):
        self.name:   str                               = name
        self.source: str                               = source
        self.scores: Dict[Tuple[str, str], RivalScoreEntry] = {}
        # キー: (title, diff_str)  diff_str = "NOV"/"ADV"/"EXH"/"MXM"
        self.error:  Optional[str]                    = None


class RivalFetchWorker(QThread):
    """バックグラウンドでライバルデータを取得するワーカー

    CSV ライバルは ThreadPoolExecutor で並列取得。
    portal_fetch_fn が渡された場合はポータル登録ライバルも並列で取得し、
    同名ライバルは CSV 側が優先される（CSV が上書き）。
    """

    finished = Signal(list, int)   # results and request generation

    def __init__(
        self,
        rival_configs: List[Dict[str, str]],
        portal_fetch_fn: Optional[Callable[[], list]] = None,
    ):
        super().__init__()
        self.rival_configs   = rival_configs
        self.portal_fetch_fn = portal_fetch_fn
        self.generation = 0
        self._is_cancelled   = False
        self._cancel_event   = threading.Event()
        self._sessions_lock  = threading.Lock()
        self._sessions: List[object] = []

    def cancel(self):
        self._is_cancelled = True
        self._cancel_event.set()
        with self._sessions_lock:
            sessions = list(self._sessions)
        for session in sessions:
            try:
                session.close()
            except Exception:
                pass

    def run(self):
        executor = None
        try:
            results_by_name: Dict[str, RivalData] = {}

            executor = ThreadPoolExecutor(max_workers=8)
            csv_futures = {
                executor.submit(self._fetch_one_csv, cfg): cfg
                for cfg in self.rival_configs
            }
            future_kinds = {future: 'csv' for future in csv_futures}
            portal_future = None
            if self.portal_fetch_fn and not self._cancel_event.is_set():
                portal_future = executor.submit(self.portal_fetch_fn)
                future_kinds[portal_future] = 'portal'

            pending = set(future_kinds)
            while pending and not self._cancel_event.is_set():
                done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in done:
                    if self._cancel_event.is_set():
                        break
                    if future is portal_future:
                        try:
                            for rd in self._parse_portal_rivals(future.result()):
                                results_by_name.setdefault(rd.name, rd)
                        except Exception:
                            logger.warning("ポータルライバル取得エラー")
                        continue

                    cfg = csv_futures[future]
                    try:
                        rd = future.result()
                        results_by_name[rd.name] = rd
                    except Exception as e:
                        name = cfg.get('name', '?')
                        logger.warning(f"ライバル '{name}' 取得エラー: {type(e).__name__}")
                        rd = RivalData(name)
                        rd.error = type(e).__name__
                        results_by_name[rd.name] = rd

            if self._cancel_event.is_set():
                for future in pending:
                    future.cancel()
                logger.info("ライバル取得スレッドをキャンセルしました")
                return

            self.finished.emit(list(results_by_name.values()), self.generation)
        except Exception:
            logger.error(traceback.format_exc())
        finally:
            if executor is not None:
                executor.shutdown(wait=False, cancel_futures=True)

    # ── CSV 取得 ──────────────────────────────────────────────────────────────

    def _fetch_one_csv(self, cfg: Dict[str, str]) -> RivalData:
        """1ライバルの CSV を取得してパース（スレッドプールから呼ばれる）"""
        rival = RivalData(cfg['name'])
        session = None
        try:
            import requests
            session = requests.Session()
            with self._sessions_lock:
                self._sessions.append(session)
            # User-Agent を設定してブラウザを装う（警告画面の解析精度を上げるため）
            session.headers.update({
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
            })

            if self._cancel_event.is_set():
                return rival
            
            url = self._convert_to_direct_url(cfg.get('url', ''))
            
            # 1回目試行
            resp = session.get(url, timeout=(3.05, 5))
            resp.raise_for_status()
            if self._cancel_event.is_set():
                return rival
            
            # Google Drive の「ウイルススキャン実行不可」警告画面チェック
            content_text = resp.content.decode('utf-8', errors='replace')
            if 'confirm=' in content_text:
                # 複数のクォート形式やエスケープに対応した正規表現
                confirm_m = re.search(r'confirm=([a-zA-Z0-9_-]+)', content_text)
                if confirm_m:
                    confirm_token = confirm_m.group(1)
                    # URLを再構築（export=download を確実に含める）
                    file_id_m = re.search(r'id=([\w-]+)', url)
                    if file_id_m:
                        file_id = file_id_m.group(1)
                        download_url = f"https://drive.google.com/uc?export=download&id={file_id}&confirm={confirm_token}"
                        resp = session.get(download_url, timeout=(3.05, 5))
                        resp.raise_for_status()
                        if self._cancel_event.is_set():
                            return rival
            
            # エンコーディング判定とデコード
            try:
                # まず utf-8-sig (BOMあり) を試す
                text = resp.content.decode('utf-8-sig')
            except UnicodeDecodeError:
                # 失敗したら cp932 (Windows-31J / Shift-JIS) を試す
                try:
                    text = resp.content.decode('cp932')
                except UnicodeDecodeError:
                    # それでもダメなら utf-8 でエラーを置換しながらデコード
                    text = resp.content.decode('utf-8', errors='replace')
            
            self._parse_csv(text, rival)
            logger.info(f"ライバル '{rival.name}' CSV取得完了 ({len(rival.scores)} 件)")
        except Exception as e:
            rival.error = type(e).__name__
            logger.warning(f"ライバル '{cfg['name']}' CSV取得失敗: {type(e).__name__}")
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
                with self._sessions_lock:
                    if session in self._sessions:
                        self._sessions.remove(session)
        return rival

    @staticmethod
    def _convert_to_direct_url(url: str) -> str:
        """Google Drive 共有 URL / ファイル ID を直接ダウンロード URL に変換"""
        # /file/d/ID/view や open?id=ID などの形式から ID を抽出
        m = re.search(r'(?:/file/d/|[\?&]id=)([\w-]+)', url)
        if m:
            return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
        if re.fullmatch(r'[\w-]+', url):
            return f"https://drive.google.com/uc?export=download&id={url}"
        return url

    @staticmethod
    def _parse_csv(csv_text: str, rival: RivalData):
        """sdvx_score.csv 形式をパースして RivalData に格納

        ヘッダーは大文字小文字どちらでも受け入れる。
        必須列: Title(title), Difficulty(difficulty), Score(score)
        任意列: Lamp(lamp), ExScore(exscore)
        """
        if re.search(r'<html\b', csv_text[:4096], re.IGNORECASE):
            if 'accounts.google.com' in csv_text or 'ServiceLogin' in csv_text:
                raise ValueError('Google Driveのログインページが返されました。共有設定を確認してください。')
            raise ValueError('CSVではなくHTMLが返されました。共有URL/ダウンロードURLを確認してください。')

        sample = csv_text[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',\t;')
        except csv.Error:
            dialect = csv.excel

        reader = csv.DictReader(io.StringIO(csv_text), dialect=dialect)
        if reader.fieldnames is None:
            return

        header_map: Dict[str, str] = {
            _normalize_header(fn): fn for fn in reader.fieldnames
        }
        if _normalize_header('楽曲名') in header_map:
            rival.source = 'arcade_csv'

        def _get(row: dict, *keys: str) -> str:
            for k in keys:
                v = row.get(header_map.get(_normalize_header(k), ''), '')
                if v:
                    return v
            return ''

        for row in reader:
            title    = _normalize_title(_get(row, 'title', 'music', 'song', '楽曲名', '曲名'))
            diff_raw = _normalize_token(_get(row, 'difficulty', 'diff', '難易度'))
            score_s  = _get(row, 'score', 'highscore', 'high_score', 'ハイスコア', 'スコア')
            lamp_s   = _get(row, 'lamp', 'clear_lamp', 'clear', 'クリアランク', 'クリア')
            ex_s     = _get(row, 'exscore', 'ex_score', 'ex-score', 'ex score', 'exスコア')

            level = _parse_positive_int(_get(row, 'lv', 'level', '楽曲レベル'))
            if ambiguous_append(title, diff_raw, level):
                continue
            if not title or not score_s:
                continue
            score = _parse_positive_int(score_s)
            if score is None:
                continue

            # INF/GRV/HVN/VVD/XCD(EXD) はすべて "MXM" に正規化してキーを統一
            # sdvx_helper旧CSVは4th枠(MXM/INF/...)の difficulty が空欄になるためMXM扱いにする
            diff_enum = convert_difficulty(diff_raw) if diff_raw else None
            diff_key = (
                str(diff_enum)
                if diff_enum
                else (str(convert_difficulty('MXM')) if not diff_raw else diff_raw)
            )

            entry         = RivalScoreEntry()
            entry.score   = score
            entry.lamp    = convert_lamp(_normalize_token(lamp_s)) if lamp_s else clear_lamp.noplay
            entry.exscore = _parse_positive_int(ex_s)
            rival.scores[(title, diff_key)] = entry

    # ── ポータルライバルパース ────────────────────────────────────────────────

    @staticmethod
    def _parse_portal_rivals(rival_data: dict) -> List[RivalData]:
        """portal_manager.get_rivals() の正規化済みレスポンスを RivalData リストに変換。

        フォーマット: {rival_name: [{"title":str,"difficulty":str,
                                      "score":int,"exscore":int|None,"lamp":str}]}
        """
        results: List[RivalData] = []
        for name, scores in rival_data.items():
            if not name:
                continue
            rd = RivalData(name, source='portal')
            for s in scores:
                if not isinstance(s, dict):
                    continue
                title    = _normalize_title(s.get('title', ''))
                diff_raw = s.get('difficulty', '').upper()
                score    = s.get('score', 0)
                if ambiguous_append(title, diff_raw):
                    continue
                if not title or not diff_raw:
                    continue
                # INF/GRV/HVN/VVD/XCD(EXD) はすべて "MXM" に正規化してキーを統一
                diff_enum = convert_difficulty(diff_raw)
                diff_key  = str(diff_enum) if diff_enum else diff_raw
                entry         = RivalScoreEntry()
                entry.score   = int(score) if score else 0
                raw_ex        = s.get('exscore')
                entry.exscore = int(raw_ex) if raw_ex is not None else None
                lamp_s        = s.get('lamp', '')
                entry.lamp    = convert_lamp(lamp_s) if lamp_s else clear_lamp.noplay
                rd.scores[(title, diff_key)] = entry
            logger.info(f"ポータルライバル '{name}' パース完了 ({len(rd.scores)} 件)")
            results.append(rd)
        return results


class RivalManager(QObject):
    """ライバルデータの取得・保持を管理するクラス"""

    CACHE_PATH = os.path.join('out', 'rival_scores.sdvxh')

    rivals_loaded = Signal()
    storage_recovery_failed = Signal()

    def __init__(self, parent=None, *, db_path=None, legacy_cache_path=None):
        super().__init__(parent)
        # The default store also holds personal scores. Other stores use a separate cache.
        self._legacy_cache_path = os.path.abspath(legacy_cache_path if legacy_cache_path is not None
            else self.CACHE_PATH) if (db_path is None or legacy_cache_path is not None) else None
        if db_path is None:
            self.db = SQLiteDatabase()
        else:
            db_path = os.path.abspath(db_path)
            os.makedirs(os.path.dirname(db_path), exist_ok=True)
            self.db = SQLiteDatabase(db_path)
        self._closing = False
        self._closed = False
        self._storage_unsafe = False
        self._personal_storage_lock = None
        self._personal_storage_busy = None
        self.rivals:            List[RivalData]         = []
        self._worker:           Optional[RivalFetchWorker] = None
        self.last_fetch_time:   Optional[str]           = None
        self._configured_csv_names: Optional[set[str]]   = None
        self._active_csv_names: Optional[set[str]]       = None
        self._include_portal_cache: bool                 = True
        self._portal_epoch = None
        self._fetch_generation = 0

    def bind_portal(self, epoch: str, enabled: bool):
        """Invalidate memory and queued signals before touching SQLite."""
        if epoch == self._portal_epoch and enabled == self._include_portal_cache:
            return
        self._fetch_generation += 1
        self._portal_epoch = epoch
        self._include_portal_cache = enabled
        self.rivals = [rd for rd in self.rivals if rd.source != 'portal']
        self.last_fetch_time = None
        self.rivals_loaded.emit()
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
        self._delete_stale_cache_rows()

    def shutdown(self):
        """Stop accepting old callbacks; close the bound DB after the worker exits."""
        if self._closed:
            return not self._storage_unsafe
        self._closing = True
        if self._worker and self._worker.isRunning():
            logger.info("ライバル取得スレッドをキャンセル中...")
            self._worker.cancel()
            if not self._worker.wait(1000):
                return False
        self.db.close()
        self._closed = True
        return not self._storage_unsafe

    # ── キャッシュ ────────────────────────────────────────────────────────

    # portal内部IDパターン (rival_1, rival_2, ...) → 古いキャッシュと判定
    _PORTAL_ID_PATTERN = re.compile(r'^rival_\d+$')

    def _set_active_rivals(
        self,
        rival_configs: Optional[List[Dict[str, str]]] = None,
        include_portal: bool = True,
    ):
        """現在の設定に残っている CSV ライバル名と有効ライバル名を記録する。"""
        if rival_configs is not None:
            configured_names = set()
            active_names = set()
            for cfg in rival_configs:
                name = cfg.get('name', '').strip()
                if not name:
                    continue
                configured_names.add(name)
                if cfg.get('enabled', True) is not False:
                    active_names.add(name)
            self._configured_csv_names = configured_names
            self._active_csv_names = active_names
        self._include_portal_cache = include_portal

    def _active_rival_configs(
        self,
        rival_configs: List[Dict[str, str]],
    ) -> List[Dict[str, str]]:
        return [
            cfg for cfg in rival_configs
            if cfg.get('name', '').strip() and cfg.get('enabled', True) is not False
        ]

    def _is_active_rival(self, rival: RivalData) -> bool:
        if rival.source == 'portal':
            return self._include_portal_cache
        if self._active_csv_names is None:
            return True
        return rival.name in self._active_csv_names

    @property
    def storage_is_unsafe(self):
        return self._storage_unsafe

    @property
    def storage_is_busy(self):
        return not self._closed and self.db.in_transaction

    def bind_personal_storage_lock(self, lock, is_busy):
        """Serialize shared-file mutations with personal SQL and final COMMIT."""
        self._personal_storage_lock = lock
        self._personal_storage_busy = is_busy

    @contextmanager
    def _cache_transaction(self):
        # Serialize only when both connections refer to the same file.
        # This makes the personal precommit poison check and the rival
        # failure transition mutually exclusive, even on import threads.
        # Check the Qt owner before taking a lock held by a worker.
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Rival cache storage is not available")
        with self._personal_storage_lock or nullcontext():
            # Never take over pending work on this separate SQLite connection.
            if (self._closing or self._storage_unsafe or self.storage_is_busy):
                raise RuntimeError("Rival cache storage is not available")
            # A shared personal batch may have staged rows while releasing
            # its mutex between inserts. Do not wait for a SQLite writer
            # lock while holding the mutex the importing worker needs.
            if self._personal_storage_busy is not None and self._personal_storage_busy():
                raise RuntimeError("Personal result transaction is active; retry rival cache update later")
            try:
                yield
                self.db.commit()
            except BaseException:
                try:
                    self.db.rollback()
                    if self.db.in_transaction:
                        raise RuntimeError("Rival transaction remains after rollback")
                except BaseException:
                    self._storage_unsafe = True
                    logger.exception("Rival cache rollback failed; writes and account changes are disabled")
                    self.storage_recovery_failed.emit()
                    raise
                raise

    def _delete_stale_cache_rows(self):
        """設定から消えた CSV ライバル、および無効時の Portal キャッシュを削除する。"""
        try:
            with self._cache_transaction():
                if self._configured_csv_names is not None:
                    if self._configured_csv_names:
                        placeholders = ','.join('?' for _ in self._configured_csv_names)
                        self.db.execute(
                            f"DELETE FROM rival_scores "
                            f"WHERE source != 'portal' AND rival_name NOT IN ({placeholders})",
                            tuple(self._configured_csv_names),
                        )
                    else:
                        self.db.execute("DELETE FROM rival_scores WHERE source != 'portal'")
                if not self._include_portal_cache:
                    self.db.execute("DELETE FROM rival_scores WHERE source = 'portal'")
                elif self._portal_epoch is not None:
                    self.db.execute(
                        "DELETE FROM rival_scores WHERE source = 'portal' AND portal_epoch IS NOT ?",
                        (self._portal_epoch,))
            return True
        except Exception as e:
            logger.error(f"古いライバルDB削除失敗: {e}")
            return False

    def load_cache(
        self,
        rival_configs: Optional[List[Dict[str, str]]] = None,
        include_portal: bool = True,
        *, portal_epoch=None,
    ):
        """SQLite からライバルデータを読み込む。初回は旧キャッシュからの移行。"""
        if self._storage_unsafe:
            return
        if portal_epoch is not None:
            if self._portal_epoch is None and self._worker is None and not self.rivals:
                self._portal_epoch = portal_epoch
            else:
                self.bind_portal(portal_epoch, include_portal)
        self._set_active_rivals(rival_configs, include_portal)
        # 1. 移行チェック
        if self._legacy_cache_path is not None and os.path.exists(self._legacy_cache_path):
            self._migrate_from_bz2pkl()
        self._delete_stale_cache_rows()
        if self._storage_unsafe:
            return

        # 2. SQLite から読み込み
        try:
            rival_names = [r['rival_name'] for r in self.db.execute("SELECT DISTINCT rival_name FROM rival_scores").fetchall()]
            new_rivals = []
            for name in rival_names:
                # Cleanup may have failed or been deferred by a personal
                # transaction. Check each row before grouping by display name.
                rows = [row for row in self.db.get_rival_scores(name)
                        if row['source'] != 'portal' or
                        (self._include_portal_cache and row['portal_epoch'] == self._portal_epoch)]
                if not rows:
                    continue
                source = rows[0]['source']
                rd = RivalData(name, source=source)
                for r in rows:
                    entry = RivalScoreEntry()
                    entry.lamp = clear_lamp(r['lamp'])
                    entry.score = r['score']
                    entry.exscore = r['exscore']
                    rd.scores[(_normalize_title(r['title']), r['difficulty'])] = entry
                if self._is_active_rival(rd):
                    new_rivals.append(rd)
            
            self.rivals = new_rivals
            logger.info(f"ライバルDB読み込み完了 ({len(self.rivals)} 人)")
            self.rivals_loaded.emit()
        except Exception as e:
            logger.error(f"ライバルDBロード失敗: {e}")

    def _migrate_from_bz2pkl(self):
        """旧 rival_scores.sdvxh (bz2pkl) から SQLite へデータを移行する"""
        logger.info(f"ライバルキャッシュの移行を開始します: {self._legacy_cache_path}")
        try:
            with bz2.BZ2File(self._legacy_cache_path, 'rb') as f:
                old_rivals = pickle.load(f)

            with self._cache_transaction():
                for rd in old_rivals:
                    if getattr(rd, 'source', 'csv') == 'portal':
                        continue
                    for (title, diff_str), entry in rd.scores.items():
                        self.db.upsert_rival_score(
                            rd.name, _normalize_title(title), diff_str,
                            entry.score, entry.lamp.value, entry.exscore,
                            getattr(rd, 'source', 'csv')
                        )

            backup_path = self._legacy_cache_path + '.bak'
            if os.path.exists(backup_path):
                os.remove(backup_path)
            os.rename(self._legacy_cache_path, backup_path)
            logger.info(f"ライバルキャッシュ移行完了: {len(old_rivals)} 人分。")
        except Exception as e:
            logger.error(f"ライバルキャッシュ移行失敗: {e}\n{traceback.format_exc()}")

    def _save_cache(self):
        """SQLite への保存 (逐次 upsert するため、fetch 完了時の一括保存のみ担当)"""
        try:
            if not self._delete_stale_cache_rows():
                return
            with self._cache_transaction():
                if self._include_portal_cache:
                    self.db.execute("DELETE FROM rival_scores WHERE source = 'portal'")
                for rd in self.rivals:
                    if rd.error:
                        continue
                    self.db.delete_rival(rd.name)
                    for (title, diff_str), entry in rd.scores.items():
                        self.db.upsert_rival_score(
                            rd.name, _normalize_title(title), diff_str,
                            entry.score, entry.lamp.value, entry.exscore,
                            rd.source, portal_epoch=self._portal_epoch if rd.source == 'portal' else None
                        )
            logger.debug("ライバルDB保存完了")
        except Exception as e:
            logger.error(f"ライバルDB保存失敗: {e}")

    def delete_cached_rival(self, rival_name: str):
        """指定ライバルをメモリとSQLiteキャッシュから削除する。"""
        if self._storage_unsafe or QThread.currentThread() != self.thread():
            return
        if self._active_csv_names is not None:
            self._active_csv_names.discard(rival_name)
        self.rivals = [r for r in self.rivals if r.name != rival_name]
        try:
            with self._cache_transaction():
                self.db.delete_rival(rival_name)
            logger.info(f"ライバルDB削除完了: {rival_name}")
        except Exception as e:
            logger.error(f"ライバルDB削除失敗 ({rival_name}): {e}")
        self.rivals_loaded.emit()

    # ── フェッチ ──────────────────────────────────────────────────────────

    def start_fetch(
        self,
        rival_configs: List[Dict[str, str]],
        portal_fetch_fn: Optional[Callable[[], list]] = None,
    ):
        """全ライバルのデータをバックグラウンドで取得開始。

        Args:
            rival_configs:  CSV ライバル設定リスト [{'name': str, 'url': str}]
            portal_fetch_fn: ポータル API からライバルリストを返す callable。
                             None の場合はポータル取得をスキップ。
        """
        if self._closing or self._storage_unsafe:
            return
        self._fetch_generation += 1
        self._set_active_rivals(rival_configs, portal_fetch_fn is not None)
        active_configs = self._active_rival_configs(rival_configs)
        if not active_configs and portal_fetch_fn is None:
            self.rivals = []
            self.last_fetch_time = None
            self._save_cache()
            self.rivals_loaded.emit()
            return

        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            if not self._worker.wait(2000):
                return

        self._worker = RivalFetchWorker(active_configs, portal_fetch_fn=portal_fetch_fn)
        # QThread.run() 内の emit は QThread のスレッドアフィニティ(=メインスレッド)と
        # 同じに見えるため AutoConnection では DirectConnection になり、UI 操作がバック
        # グラウンドスレッドで実行される。QueuedConnection を明示してメインスレッドに
        # デリバリーされるよう強制する。
        self._worker.generation = self._fetch_generation
        self._worker.finished.connect(self._on_fetch_finished, Qt.QueuedConnection)
        self._worker.start()

    def _on_fetch_finished(self, results: List[RivalData], generation=None):
        if generation is not None and generation != self._fetch_generation:
            return
        if self._closing or self._storage_unsafe:
            return
        # An offline refresh must not displace a usable Drive cache with
        # an error placeholder. Never fall back to a Portal row by name.
        drive = {rd.name: rd for rd in self.rivals if rd.source != 'portal' and not rd.error}
        self.rivals = [
            drive.get(rd.name, rd) if rd.error and rd.source != 'portal' else rd
            for rd in results if self._is_active_rival(rd)
        ]
        self.last_fetch_time = datetime.datetime.now().strftime('%H:%M')
        self._save_cache()
        self.rivals_loaded.emit()

    # ── スコア参照 ────────────────────────────────────────────────────────

    def get_score(self, name: str, title: str, diff_str: str
                  ) -> Optional[RivalScoreEntry]:
        """指定ライバルの指定譜面スコアを返す（未登録なら None）"""
        for rd in self.rivals:
            if rd.name == name:
                return rd.scores.get((_normalize_title(title), diff_str))
        return None

    def get_all_scores(self, title: str, diff_str: str
                       ) -> List[Tuple[str, RivalScoreEntry]]:
        """全ライバルの指定譜面スコアを (name, entry) リストで返す"""
        result = []
        for rd in self.rivals:
            if rd.error:
                continue
            entry = rd.scores.get((_normalize_title(title), diff_str))
            if entry:
                result.append((rd.name, entry))
        return result

    @property
    def rival_names(self) -> List[str]:
        """登録済みライバル名一覧"""
        return [rd.name for rd in self.rivals]
