"""SDVX Helper Portal 連携マネージャー。
https://sh-portal.maya2silence.com との通信を管理する。
"""
from __future__ import annotations

import bz2
import datetime
import hashlib
import hmac
import os
import pickle
import sys
import traceback
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Optional

try:
    import requests
    _REQUESTS_AVAILABLE = True
except ImportError:
    _REQUESTS_AVAILABLE = False

from src.classes import difficulty, clear_lamp
from src.konaste import effective_level, pending, portal_charts
from src.logger import get_logger
from src.portal_distribution import (read_runtime_client, runtime_resource_lock,
                                     runtime_resource_required)
from src.portal_uploaded_scores import ManageUploadedScores, OneUploadedScore

if TYPE_CHECKING:
    from src.result_database import ResultDatabase

logger = get_logger(__name__)

PORTAL_URL = 'https://sh-portal.maya2silence.com'
HMAC_KEY_ENV_NAME = 'maya2_key'
_env_loaded = False


def _load_dotenv_once(path: str | Path = '.env') -> None:
    """python-dotenvを増やさず、単純な KEY=VALUE だけ読み込む。"""
    global _env_loaded
    if _env_loaded:
        return
    _env_loaded = True

    env_path = Path(path)
    if not env_path.exists():
        return

    try:
        for raw_line in env_path.read_text(encoding='utf-8').splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip()
            if not key or key in os.environ:
                continue
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in ('"', "'")
            ):
                value = value[1:-1]
            os.environ[key] = value
    except Exception:
        logger.warning(f'.env の読み込みをスキップしました:\n{traceback.format_exc()}')


def _read_secret_text(path: Path) -> str:
    try:
        if path.is_file():
            return path.read_text(encoding='utf-8').splitlines()[0].strip()
    except Exception:
        logger.warning(f'HMAC key file read failed: {path}\n{traceback.format_exc()}')
    return ''


def _resolve_hmac_key() -> str:
    """正式配布版は旧版のファイルよりも同梱データを優先する。"""
    if getattr(sys, 'frozen', False):
        was_required = runtime_resource_required()
        try:
            value = read_runtime_client(Path(sys.executable).resolve().parent)
        except (OSError, ValueError):
            logger.warning('Portal client resource invalid; signed requests disabled')
            return ''
        if value is not None:
            if not was_required:
                logger.info('Portal client resource loaded')
            return value

    _load_dotenv_once()
    key = os.environ.get(HMAC_KEY_ENV_NAME, '').strip()
    if key:
        logger.debug(f'HMAC key loaded from .env/{HMAC_KEY_ENV_NAME}')
        return key

    candidate_paths = []
    exe_dir = Path(sys.executable).resolve().parent
    candidate_paths.append(exe_dir / 'portal_secret.txt')
    candidate_paths.append(Path.cwd() / 'portal_secret.txt')
    for path in candidate_paths:
        key = _read_secret_text(path)
        if key:
            logger.debug(f'HMAC key loaded from {path}')
            return key

    try:
        from src.portal_secret import PORTAL_HMAC_KEY
        key = str(PORTAL_HMAC_KEY).strip()
        if key:
            logger.debug('HMAC key loaded from src.portal_secret.PORTAL_HMAC_KEY')
            return key
    except Exception:
        logger.warning(f'portal_secret import failed:\n{traceback.format_exc()}')

    return ''


_HMAC_KEY = _resolve_hmac_key()


def _signing_key_for_write() -> str:
    """配布版では送信・削除の直前にもファイルの破損・消失を確認する。"""
    if getattr(sys, 'frozen', False):
        # Serialize resolution of the sticky resource requirement across workers.
        with runtime_resource_lock:
            return _resolve_hmac_key()
    return _HMAC_KEY or _resolve_hmac_key()


# v2 clear_lamp → portal ランプ文字列
_LAMP_TO_PORTAL = {
    clear_lamp.noplay:  'PLAYED',
    clear_lamp.played:  'PLAYED',
    clear_lamp.clear:   'COMP',
    clear_lamp.exc:     'EX_COMP',
    clear_lamp.maxxive: 'MAX_COMP',
    clear_lamp.uc:      'UC',
    clear_lamp.puc:     'PUC',
}

# portal ランプ優先度（インデックスが高いほど良い）
_LAMP_PRIORITY = ['PLAYED', 'COMP', 'EX_COMP', 'MAX_COMP', 'UC', 'PUC']


class PortalManager:
    """SDVX Helper Portal との連携を担当するクラス。"""

    MASTER_CACHE_PATH = os.path.join('out', 'portal_master.sdvxh')

    def __init__(self, token: str = '', *, history_path: str | Path | None = None):
        self.token = token
        # MainWindow appends only newly settled bests. Keep the list identity
        # stable and retire its contents when the destination changes.
        self.pending_results = []
        self._history_path = Path(history_path).absolute() if history_path is not None else None
        self.master_db: list = []
        self._uploaded_scores_mng: Optional[ManageUploadedScores] = None
        self._history_init_lock = RLock()
        self.last_upload_error: str = ''
        if _HMAC_KEY:
            logger.info('PortalManager initialized (HMAC key OK)')
        else:
            logger.warning('PortalManager initialized (HMAC key NOT found)')

    # ── キャッシュ ────────────────────────────────────────────────────────────

    def load_cache(self):
        """起動時に楽曲マスタキャッシュを読み込む。失敗時は無視する。"""
        try:
            with bz2.BZ2File(self.MASTER_CACHE_PATH, 'rb') as f:
                self.master_db = pickle.load(f)
            logger.info(f'Portal楽曲マスタキャッシュ読み込み完了: {len(self.master_db)} 曲')
        except FileNotFoundError:
            logger.debug('Portal楽曲マスタキャッシュが見つかりません')
        except Exception:
            logger.warning(f'Portal楽曲マスタキャッシュ読み込み失敗:\n{traceback.format_exc()}')

    def _save_cache(self):
        """楽曲マスタをキャッシュファイルに保存する。"""
        try:
            os.makedirs('out', exist_ok=True)
            with bz2.BZ2File(self.MASTER_CACHE_PATH, 'wb', compresslevel=1) as f:
                pickle.dump(self.master_db, f)
            logger.info('Portal楽曲マスタキャッシュ保存完了')
        except Exception:
            logger.error(f'Portal楽曲マスタキャッシュ保存失敗:\n{traceback.format_exc()}')

    def _get_mng(self) -> ManageUploadedScores:
        """ManageUploadedScores のキャッシュインスタンスを返す（初回のみロード）。"""
        with self._history_init_lock:
            if self._uploaded_scores_mng is None:
                self._uploaded_scores_mng = ManageUploadedScores(self._history_path)
            return self._uploaded_scores_mng

    def update_token(self, token: str, *, history_path=None) -> int:
        """Apply a persisted destination and report excluded automatic uploads."""
        with self._history_init_lock:
            if history_path is not None:
                path = Path(history_path).absolute()
                if path != self._history_path:
                    self._history_path = path
                    self._uploaded_scores_mng = None
            excluded = 0
            if token != self.token:
                excluded = len(self.pending_results)
                self.pending_results.clear()
            self.token = token
            return excluded

    def _request_context(self):
        # Keep the response bound to the same history even after a settings edit.
        with self._history_init_lock:
            return self.token, self._get_mng()

    def is_alive(self) -> bool:
        """サーバが生きているか確認。トークン未設定時は False を返す。"""
        if not _REQUESTS_AVAILABLE:
            return False
        if not self.token:
            return False
        try:
            r = requests.get(PORTAL_URL + '/', timeout=5)
            return r.status_code == 200
        except Exception:
            logger.warning('portal server unreachable')
            return False

    def get_musiclist(self) -> bool:
        """楽曲マスタを受信して self.master_db にセットする。

        Returns:
            bool: 成功した場合 True
        """
        if not _REQUESTS_AVAILABLE:
            logger.warning('requests ライブラリが未インストールのためスキップ')
            return False
        if not self.token:
            logger.info('トークン未設定のためスキップ')
            return False
        try:
            header = {'X-Auth-Token': self.token}
            r = requests.post(
                PORTAL_URL + '/api/v1/export/musics',
                headers=header,
                timeout=(3.05, 5),
            )
            r.raise_for_status()
            self.master_db = r.json().get('musics', [])
            logger.info(f'楽曲マスタ受信完了: {len(self.master_db)} 曲')
            self._save_cache()
            return True
        except Exception:
            logger.error('楽曲マスタ受信失敗')
            self.master_db = []
            return False

    def get_rivals(self) -> dict:
        """ポータルに登録されているライバルのスコアを取得する。

        master_db を使って music_id → title を解決し、
        {rival_name: [{"title":str,"difficulty":str,"score":int,
                       "exscore":int|None,"lamp":str}]} 形式で返す。
        失敗時は空 dict を返す。
        """
        if not _REQUESTS_AVAILABLE:
            return {}
        token = self.token
        if not token:
            return {}
        try:
            # master_db 未取得なら先に取得（music_id → title マップに必要）
            if not self.master_db:
                self.get_musiclist()

            if self.token != token:
                return {}
            r = requests.post(
                PORTAL_URL + '/api/v1/export/rival_scores',
                headers={'X-Auth-Token': token},
                timeout=(3.05, 5),
            )
            r.raise_for_status()
            if self.token != token:
                return {}
            raw = r.json().get('datas') or {}

            # music_id → title マップを master_db から構築
            id_to_title: dict[str, str] = {
                m['music_id']: m.get('title', '')
                for m in self.master_db
                if m.get('music_id')
            }

            # レスポンスを正規化: {rival_name: [{title,difficulty,score,...}]}
            normalized: dict[str, list] = {}
            for _key, val in raw.items():
                if not isinstance(val, dict):
                    continue
                rival_name = val.get('rival_name') or _key
                norm_scores = []
                for s in val.get('scores', []):
                    title = id_to_title.get(s.get('music_id', ''), '')
                    if not title:
                        continue
                    norm_scores.append({
                        'title':      title,
                        'difficulty': s.get('difficulty_type', ''),
                        'score':      s.get('score_value', 0),
                        'exscore':    s.get('exscore_value'),
                        'lamp':       s.get('lamp') or s.get('clear_type') or '',
                    })
                normalized[rival_name] = norm_scores

            logger.info(f'ポータルライバル取得完了: {len(normalized)} 人')
            return normalized
        except Exception:
            logger.error('ポータルライバル取得失敗')
            return {}

    def get_4th_diff_map(self) -> dict[tuple[str, int], str]:
        """(title, level) → 4th難易度名 (MXM/INF/GRV/HVN/VVD/XCD) のマップを返す。

        master_db が空の場合は空 dict を返す。
        """
        result: dict[tuple[str, int], str] = {}
        for music in self.master_db:
            title = music.get('title', '')
            if not title:
                continue
            for chart in portal_charts(music):
                cdiff = chart.get('difficulty', '')
                try:
                    lv = int(chart.get('level') or 0)
                except (TypeError, ValueError):
                    continue
                if cdiff not in ('NOV', 'ADV', 'EXH') and lv > 0:
                    result[(title, effective_level(title, difficulty.maximum, lv))] = cdiff
        return result

    def get_tier_map(self) -> dict:
        """(title, difficulty_enum) → (s_tier, p_tier) マップを返す。

        s_tier/p_tier は portal チャートオブジェクトのフィールド値（文字列）。
        master_db が空の場合は空 dict を返す。
        """
        result: dict = {}
        for music in self.master_db:
            title = music.get('title', '')
            if not title:
                continue
            for chart in portal_charts(music):
                cdiff   = chart.get('difficulty', '')
                s_tier  = str(chart.get('s_tier') or '').removeprefix('Tier ').strip()
                p_tier  = str(chart.get('p_tier') or '').removeprefix('Tier ').strip()
                if cdiff == 'NOV':
                    d = difficulty.novice
                elif cdiff == 'ADV':
                    d = difficulty.advanced
                elif cdiff == 'EXH':
                    d = difficulty.exhaust
                else:
                    d = difficulty.maximum
                result[(title, d)] = (s_tier, p_tier)
        return result

    def _find_chart(self, title: str, diff: difficulty):
        """楽曲マスタから指定の譜面を検索。

        Returns:
            (music dict, chart dict) or (None, None)
        """
        matches = []
        for music in self.master_db:
            if music.get('title') != title:
                continue
            for chart in portal_charts(music):
                name = chart.get('difficulty')
                if not name or name == 'ULT':
                    continue
                if diff == difficulty.maximum:
                    if name in ('NOV', 'ADV', 'EXH'):
                        continue
                elif name != str(diff):
                    continue
                matches.append((music, chart))
        if len(matches) != 1 or not matches[0][0].get('music_id'):
            return None, None
        return matches[0]

    def upload_scores(
        self,
        result_database: ResultDatabase,
        start_time: Optional[int] = None,
        upload_all: bool = False,
        results: Optional[list] = None,
        player_name: str = 'NONAME',
        volforce: str = '0.000',
    ) -> Optional[object]:
        """スコアをポータルに送信する。

        Args:
            result_database: ResultDatabase インスタンス
            start_time:  この時刻以降の今日のリザルトのみ送信
                         (None かつ upload_all=False の場合は何もしない)
            upload_all:  True の場合は全自己ベストを送信
            results:     明示的に指定したリザルトのみ送信（自動送信用）
            player_name: プレイヤー名（CSVヘッダー用）
            volforce:    Volforce文字列（CSVヘッダー用）

        Returns:
            requests.Response or None
        """
        self.last_upload_error = ''
        if not _REQUESTS_AVAILABLE:
            self.last_upload_error = 'requests library not installed'
            logger.warning('requests ライブラリが未インストールのためスキップ')
            return None
        token, mng = self._request_context()
        if not token:
            self.last_upload_error = 'token not set'
            logger.info('トークン未設定のためスキップ')
            return None
        if upload_all:
            bests = result_database.get_all_best_results()
            candidates = [
                (b.title, b.difficulty, b.best_score, b.best_exscore, b.best_lamp, getattr(b, "level", None))
                for b in bests.values()
                if b.best_score > 0
            ]
        elif results is not None:
            if not results:
                self.last_upload_error = 'no updated result to upload'
                logger.info('Portal送信対象の更新リザルトなし、送信スキップ')
                return None
            candidates = [
                (r.title, r.difficulty, r.score, r.exscore, r.lamp, getattr(r, "level", None))
                for r in results
                if r.score is not None and r.lamp is not None
            ]
        else:
            if start_time is None:
                self.last_upload_error = 'start_time not set'
                logger.info('start_time 未指定かつ upload_all=False のためスキップ')
                return None
            today = result_database.get_today_results(start_time)
            if not today:
                self.last_upload_error = 'no result today'
                logger.info('今日のリザルトなし、送信スキップ')
                return None
            candidates = [
                (r.title, r.difficulty, r.score, r.exscore, r.lamp, getattr(r, "level", None))
                for r in today
                if r.score is not None and r.lamp is not None
            ]

        if not candidates:
            self.last_upload_error = 'no score data'
            logger.info('送信データなし')
            return None

        if not self.master_db:
            logger.info('楽曲マスタ未取得のため取得を試みます...')
            if not self.get_musiclist() or not self.master_db:
                self.last_upload_error = 'musiclist fetch failed'
                logger.warning('楽曲マスタ取得失敗のためスキップ')
                return None

        # ── portal 楽曲マスタとマッチング ────────────────────────────────────
        tmp: dict = {}  # key: "music_id___difficulty" → dict
        cnt_ok = 0
        cnt_ng = 0
        song_database = getattr(result_database, 'song_database', None)
        for title, diff, score, exscore, lamp, level in candidates:
            canonical_title = title
            if song_database is not None and hasattr(song_database, 'convert_v1_title'):
                canonical_title = song_database.convert_v1_title(title)

            music, chart = self._find_chart(canonical_title, diff)
            # Do not infer GRV from an unknown legacy observation. Allow a
            # known revision on either side of the local/Portal comparison.
            local_level = effective_level(canonical_title, diff, level)
            try:
                remote_level = int(chart.get('level') or 0) if chart else None
            except (TypeError, ValueError):
                cnt_ng += 1
                continue
            if (chart is None or pending(canonical_title, diff, level)
                    or (local_level and remote_level and local_level !=
                        effective_level(canonical_title, diff, remote_level))):
                cnt_ng += 1
                logger.debug(f'portal DBで未発見: {title} / {diff}')
                continue

            music_id = music.get('music_id')
            cdiff    = chart.get('difficulty')
            lamp_str = _LAMP_TO_PORTAL.get(lamp, 'PLAYED')
            key = f'{music_id}___{cdiff}'

            if key not in tmp:
                tmp[key] = {
                    'music_id':   music_id,
                    'difficulty': cdiff,
                    'score':      score or 0,
                    'exscore':    exscore or 0,
                    'lamp':       lamp_str,
                }
            else:
                existing = tmp[key]
                existing['score']   = max(existing['score'],   score or 0)
                existing['exscore'] = max(existing['exscore'], exscore or 0)
                p_new = _LAMP_PRIORITY.index(lamp_str) if lamp_str in _LAMP_PRIORITY else 0
                p_old = _LAMP_PRIORITY.index(existing['lamp']) if existing['lamp'] in _LAMP_PRIORITY else 0
                if p_new > p_old:
                    existing['lamp'] = lamp_str
            cnt_ok += 1

        logger.info(f'マッチング結果: OK={cnt_ok}, NG={cnt_ng}')
        if not tmp:
            self.last_upload_error = 'all songs failed to match portal DB'
            logger.info('全曲マッチング失敗、送信スキップ')
            return None

        # Explicit "upload all" remains a full export. Automatic uploads
        # skip exact records already accepted for this store and credential.
        if not upload_all:
            fields = ("music_id", "difficulty", "score", "exscore", "lamp")
            try:
                history = mng.verified_snapshot()
                sent = {tuple(getattr(row, k, None) for k in fields) for row in history}
            except Exception:
                self.last_upload_error = 'history unavailable'
                logger.warning('Portal history unavailable; automatic upload skipped')
                return None
            tmp = {k: row for k, row in tmp.items() if tuple(row[f] for f in fields) not in sent}
            if not tmp:
                self.last_upload_error = 'no updated result to upload'
                return None

        # ── CSV 生成 ──────────────────────────────────────────────────────────
        lines = [f'{player_name},{volforce}']
        for dat in tmp.values():
            lines.append(
                f"{dat['music_id']},{dat['difficulty']},{dat['score']},{dat['exscore']},{dat['lamp']}"
            )
        payload_str = '\r\n'.join(lines)

        now = datetime.datetime.now().replace(microsecond=0)
        cnt = len(tmp)

        # HMAC チェックサム
        key = _signing_key_for_write()  # 起動後にファイルが置かれた場合も拾う
        if not key:
            self.last_upload_error = 'HMAC key not set'
            logger.warning(
                'HMAC キー未設定のため portal 送信をスキップします。' +
                ('正式配布版は portal-client.dat を含む配布ZIPを再展開してください。'
                 if getattr(sys, 'frozen', False) and runtime_resource_required() else
                 '実行時の .env、環境変数、またはポータル設定ファイルを確認してください。')
            )
            return None
        checksum = hmac.new(key.encode('utf-8'),
                            payload_str.encode('utf-8'),
                            hashlib.sha256).hexdigest()

        full_csv = payload_str + '\r\n' + f'{now},{cnt},{checksum}'

        # Each request owns immutable bytes; the multipart filename stays v1-compatible.
        csv_path = 'out/portal_payload.csv'
        file_binary = full_csv.encode('utf-8')

        # ── ポータルへ送信 ────────────────────────────────────────────────────
        try:
            header = {'X-Auth-Token': token}
            url    = PORTAL_URL + '/api/v1/import/scores'
            files = {'regist_score': (csv_path, file_binary)}
            res   = requests.post(url, files=files, headers=header, timeout=10)
            logger.info(f'portal upload: status={res.status_code}')

            # 成功時: リビジョン番号を送信済みスコアリストに記録
            if res.status_code == 200:
                try:
                    revision = res.json().get('revision', -1)
                    logger.info('Portal upload accepted')
                    mng.append_and_save([
                        OneUploadedScore(
                            revision=revision,
                            music_id=dat['music_id'],
                            difficulty=dat['difficulty'],
                            score=dat['score'],
                            exscore=dat['exscore'],
                            lamp=dat['lamp'],
                            uploaded_at=now,
                        ) for dat in tmp.values()
                    ])
                    res.portal_history_saved = True
                except Exception:
                    res.portal_history_saved = False
                    self.last_upload_error = 'Portal accepted upload; local history save failed'
                    logger.warning('Portalで送信成功、ローカルの送信履歴を保存できませんでした')

            return res
        except Exception:
            self.last_upload_error = 'portal upload request failed'
            logger.error('portal upload 失敗')
            return None

    def get_uploaded_scores(self, title: str, diff: difficulty) -> list:
        """指定譜面のportal送信済みスコアリストを返す。

        master_db が未取得またはタイトル未発見の場合は空リストを返す。
        """
        music, chart = self._find_chart(title, diff)
        if chart is None:
            return []
        music_id = music.get('music_id')
        cdiff    = chart.get('difficulty')
        mng = self._get_mng()
        return [s for s in mng.snapshot() if s.music_id == music_id and s.difficulty == cdiff]

    def delete_score(self, revision: int, music_id: str, cdiff: str) -> Optional[object]:
        """portal上のスコアを1件削除する。

        成功時は uploaded_score.pkl から該当エントリを除去して保存する。

        Returns:
            requests.Response or None
        """
        # A missing revision identifies local history only, never a Portal score.
        if revision == -1:
            return None

        if not _REQUESTS_AVAILABLE:
            logger.warning('requests ライブラリが未インストールのためスキップ')
            return None
        token, mng = self._request_context()
        if not token:
            logger.info('トークン未設定のためスキップ')
            return None

        # CSV 生成（v1 互換フォーマット）
        now = datetime.datetime.now().replace(microsecond=0)
        lines = [str(revision), f'{music_id},{cdiff},,,,1']
        payload_str = '\r\n'.join(lines)

        key = _signing_key_for_write()
        if not key:
            logger.warning(
                'HMAC キー未設定のため portal 削除送信をスキップします。' +
                ('正式配布版は portal-client.dat を含む配布ZIPを再展開してください。'
                 if getattr(sys, 'frozen', False) and runtime_resource_required() else
                 '実行時の .env、環境変数、またはポータル設定ファイルを確認してください。')
            )
            return None
        checksum = hmac.new(key.encode('utf-8'),
                            payload_str.encode('utf-8'),
                            hashlib.sha256).hexdigest()

        full_csv = payload_str + '\r\n' + f'{now},1,{checksum}'

        # Each request owns immutable bytes; the multipart filename stays v1-compatible.
        csv_path = 'out/portal_modify.csv'
        file_binary = full_csv.encode('utf-8')

        try:
            url   = PORTAL_URL + '/api/v1/import/modify'
            files = {'modify': (csv_path, file_binary)}
            res = requests.post(url, files=files,
                                headers={'X-Auth-Token': token}, timeout=5,
                                allow_redirects=False)
            logger.info(f'portal delete: status={res.status_code}')
            if res.status_code == 200:
                try:
                    mng.delete_and_save(revision, music_id, cdiff)
                    res.portal_history_saved = True
                except Exception:
                    # The remote outcome is known. Keep the history and return
                    # the original response; never retry the delete automatically.
                    res.portal_history_saved = False
                    logger.warning('Portalで削除成功、ローカルの送信履歴を保存できませんでした')

            return res
        except Exception:
            logger.error('portal delete 失敗')
            return None
