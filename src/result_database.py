"""SDVX向けリザルトDB。リザルトの永続化・検索・集計・WebSocket配信を担当。"""

from __future__ import annotations

import bz2
from contextlib import contextmanager
import csv
import datetime
import functools
import json
import math
import os
import pickle
import sqlite3
import threading
import traceback
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from typing import Dict, List, Optional, Tuple

from src.classes import difficulty, clear_lamp, detect_mode
from src.funcs import (
    calc_chart_id,
    get_chart_name,
    escape_for_csv,
    convert_lamp,
    convert_difficulty,
)
from src.result import OneResult, OneBestData
from src.volforce import calc_total_vf, calc_vf, VF_TOP_N
from src.songinfo import SongDatabase
from src.logger import get_logger
from PIL import Image
from src.result_image import expand_result_info_area
from src.database_sqlite import SQLiteDatabase
from src.accounts import AccountPaths, DEFAULT_ID

logger = get_logger(__name__)

_DB_PATH = "sdvx_helper.db"

_PLAYLOG_PATH = Path("playlog.sdvxh")
_RIVAL_PATH = Path("rival.sdvxh")
_JACKET_EXT = ".jpg"
_JACKET_FALLBACK_EXTS = (_JACKET_EXT, ".png")
_NON_PC_APPEND_DIFFS = {"ULT"}
_LOCAL_APPEND_DIFF_OVERRIDES = {
    # musiclistv2 は4th枠を1つしか持てないため、Everlasting Message は
    # ULT(Lv20)で上書きされた状態になりうる。portalマスタ取得前でも
    # PC版のGRVだけを自己べ/VF集計に残す。
    ("Everlasting Message", 19): "GRV",
    ("Everlasting Message", 20): "ULT",
}


# ─── WebSocket配信デコレータ ────────────────────────────────────────────────


def _ws_broadcast(ws_method_name: str):
    """WebSocket配信用デコレータ。ws_server が None なら何もしない。"""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, *args, **kwargs):
            try:
                data = func(self, *args, **kwargs)
                if self.ws_server is not None and data is not None:
                    getattr(self.ws_server, ws_method_name)(data)
            except Exception:
                logger.error(f"{func.__name__} エラー:\n{traceback.format_exc()}")

        return wrapper

    return decorator


class BatchRecoveryError(RuntimeError):
    """The result store cannot be used safely until the app is restarted."""


class ResultDatabase:
    """全リザルトを保存・検索するクラス。SQLite3 をバックエンドに使用。"""

    def __init__(self, config=None, *, account_paths: AccountPaths | None = None, start_services=True):
        self.song_database = SongDatabase()
        self.account_paths = account_paths
        self._legacy_store = account_paths is None or account_paths.account.store_id == DEFAULT_ID
        self._strict_load = account_paths is not None
        db_path = account_paths.score_db if account_paths else _DB_PATH
        if account_paths:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = SQLiteDatabase(str(db_path))
        self.results: List[OneResult] = []  # メモリ上のキャッシュ
        self._bests_cache: Dict[Tuple[str, difficulty], OneBestData] = {}
        self._display_bests_cache: dict = {}
        self._bests_cache_signature = None
        self._display_bests_cache_signature = None
        self._append_diff_map_cache_signature = None
        self._append_diff_map_cache: dict[tuple[str, int], str] = {}
        self._append_diff_norm_map_cache: dict[tuple[str, int], str] = {}
        self._results_revision = 0
        self._results_by_chart: Dict[str, List[OneResult]] = {}

        self.config = config
        self.ws_server = None
        self.ws_loop = None
        self._mobile_api_lock = threading.RLock()
        self._result_batch_owner = None
        self._result_batch_explicit = False
        self._result_batch_failed = False
        # A row ID can be reused after rollback. Tokens are session-local
        # capabilities, never inferred from ID/content alone. Pending ones
        # become committed only after the owning transaction really commits.
        self._committed_row_identities = {}
        self._pending_row_identities = {}
        self._storage_unsafe = False
        self._session_image_dir: TemporaryDirectory | None = None
        self._session_images: dict[str, OneResult] = {}
        self.mobile_receipt_start_time: int | None = None

        self.portal_manager = None  # メインウィンドウからセットされる
        self._bests_cache_portal_signature = None
        self.ws_thread = None
        self.mobile_http_server = None
        # 新方式: RivalManager (起動後に外部から設定される)
        self._rival_manager = None
        self._shares_rival_storage = False
        self.jacket_dir = Path("jackets")
        self.jacket_dir.mkdir(exist_ok=True)
        self._jacket_status_path = self.jacket_dir / "_status.json"
        self._result_jacket_chart_ids = self._load_jacket_status()
        try:
            self.load()
        except Exception:
            self.db.close()
            raise

        if config is not None and start_services:
            self.start_services()

    def start_services(self):
        if self.config is not None:
            self._init_websocket_server()
            self._write_websocket_config()
            self._init_mobile_http_server()
            # 初期データ配信
            self.broadcast_stats_data()
            self.broadcast_vf_data()

    # ─── WebSocket ────────────────────────────────────────────────────────────

    def _write_websocket_config(self):
        """HTMLから読むWebSocketポート設定を書き出す。"""
        try:
            Path("template").mkdir(exist_ok=True)
            css_path = Path("template") / "websocket.css"
            css_path.write_text(
                "/* SDVX Helper auto-generated websocket settings. */\n"
                ":root {\n"
                f"    --websocket-port: {getattr(self.config, 'websocket_data_port', 8767)};\n"
                "}\n",
                encoding="utf-8",
            )
            logger.info(f"WebSocket設定を書き込みました: {css_path}")
        except Exception as e:
            logger.error(f"WebSocket設定ファイル書き込みエラー: {e}")

    def _init_websocket_server(self):
        import asyncio
        import threading
        from src.websocket_server import DataWebSocketServer

        self.ws_loop = asyncio.new_event_loop()
        self.ws_thread = threading.Thread(
            target=lambda: (
                asyncio.set_event_loop(self.ws_loop),
                self.ws_loop.run_forever(),
            ),
            daemon=True,
        )
        self.ws_thread.start()

        port = getattr(self.config, "websocket_data_port", 8767)
        self.ws_server = DataWebSocketServer(port)
        if self.account_paths is not None:
            self.ws_server.initialize_empty_account()
        self.ws_server.start(self.ws_loop)
        logger.info(f"WebSocketサーバー起動: ポート {port}")

    def _init_mobile_http_server(self):
        if not getattr(self.config, "mobile_score_server_enabled", False):
            return
        from src.mobile_http_server import MobileScoreHTTPServer

        host = getattr(self.config, "mobile_score_server_host", "0.0.0.0")
        port = getattr(self.config, "mobile_score_server_port", 8787)
        self.mobile_http_server = MobileScoreHTTPServer(self, host=host, port=port)
        self.mobile_http_server.start()

    def restart_mobile_http_server(self):
        """設定変更後にスマホ向けHTTPサーバを再起動する。"""
        if self.mobile_http_server:
            self.mobile_http_server.stop()
            self.mobile_http_server = None
        if self.config is not None:
            self._init_mobile_http_server()

    def clear_account_broadcasts(self):
        return self.ws_server.clear_account() if self.ws_server is not None else True

    def shutdown(self):
        """サーバーを停止（アプリケーション終了時に呼び出す）。"""
        if self.ws_server:
            self.ws_server.stop()
        if self.mobile_http_server:
            self.mobile_http_server.stop()
        if self.ws_loop:
            self.ws_loop.call_soon_threadsafe(self.ws_loop.stop)
        self.clear_session_result_images()
        self.db.close()
        logger.info("WebSocketサーバーを停止しました")

    def _load_jacket_status(self) -> set[str]:
        """リザルト画面由来で確定保存済みのchart_idを読み込む。"""
        try:
            if not self._jacket_status_path.exists():
                return set()
            data = json.loads(self._jacket_status_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                ids = data.get("result_saved_chart_ids", [])
            else:
                ids = data
            return {str(chart_id) for chart_id in ids if chart_id}
        except Exception:
            logger.warning(
                f"ジャケット保存状態の読み込みに失敗: {self._jacket_status_path}"
            )
            return set()

    def _write_jacket_status(self):
        """リザルト画面由来で確定保存済みのchart_idを書き出す。"""
        try:
            self.jacket_dir.mkdir(exist_ok=True)
            data = {
                "result_saved_chart_ids": sorted(self._result_jacket_chart_ids),
            }
            self._jacket_status_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            logger.error(
                f"ジャケット保存状態の書き込みに失敗:\n{traceback.format_exc()}"
            )

    # ─── WebSocket 配信 ──────────────────────────────────────────────────────

    @_ws_broadcast("update_cursong_data")
    def broadcast_cursong_data(self, title: str, diff: difficulty):
        return self.get_cursong_data(title, diff)

    @_ws_broadcast("update_today_results_data")
    def broadcast_today_results_data(self, start_time: int):
        return self.get_today_results_data(start_time)

    @_ws_broadcast("update_vf_data")
    def broadcast_vf_data(self):
        return self.get_vf_data()

    @_ws_broadcast("update_stats_data")
    def broadcast_stats_data(self):
        return self.get_stats_data()

    @_ws_broadcast("update_nowplaying_data")
    def broadcast_nowplaying_data(self, data: dict):
        return data

    @_ws_broadcast("update_session_stats_data")
    def broadcast_session_stats_data(self, data: dict):
        return data

    # ─── 登録 ─────────────────────────────────────────────────────────────────

    @property
    def rival_manager(self):
        return self._rival_manager

    @rival_manager.setter
    def rival_manager(self, manager):
        # Bind once, using the actual SQLite file identities (including
        # aliases), not the account label. Neither connection is replaced.
        with self._mobile_api_lock:
            shared = False
            if manager is not None:
                rival_path = manager.db.db_path
                personal_path = self.db.db_path
                if os.path.normcase(os.path.realpath(personal_path)) == os.path.normcase(os.path.realpath(rival_path)):
                    shared = True
                else:
                    try:
                        shared = os.path.samefile(personal_path, rival_path)
                    except OSError:
                        pass
                if shared:
                    manager.bind_personal_storage_lock(
                        self._mobile_api_lock, lambda: self.storage_is_busy)
            self._rival_manager = manager
            self._shares_rival_storage = shared

    @property
    def rival_storage_blocks_results(self):
        return (self._shares_rival_storage
                and self._rival_manager.storage_is_unsafe is True)

    @property
    def storage_is_unsafe(self):
        return self._storage_unsafe or self.rival_storage_blocks_results

    @property
    def storage_is_busy(self):
        with self._mobile_api_lock:
            return self._result_batch_owner is not None or self.db.in_transaction

    def _require_storage(self):
        if self.rival_storage_blocks_results:
            raise BatchRecoveryError(
                "共有DBのライバル処理の復旧に失敗しました。書込みを停止しました。再起動してください。 / "
                "Shared database rival recovery failed. Result writes stopped; restart the app."
            )
        if self._storage_unsafe:
            raise BatchRecoveryError(
                "スコアDBの復旧に失敗しました。書込み・アカウント切替を停止しました。再起動してください。 / "
                "Score DB recovery failed. Writes and account changes are disabled; restart the app."
            )

    def _require_idle_storage(self):
        self._require_storage()
        if self._result_batch_owner is not None or self.db.in_transaction:
            raise sqlite3.OperationalError("Another result transaction is active")

    def _rollback_owned_write(self):
        """Recover only a transaction started after the idle-storage guard."""
        try:
            self.db.rollback()
            if self.db.in_transaction:
                raise RuntimeError("SQLite transaction remains after rollback")
        except BaseException as exc:
            self._storage_unsafe = True
            logger.exception("Result transaction rollback failed; writes are disabled")
            raise BatchRecoveryError(
                "スコアDBの復旧に失敗しました。再起動してください。 / "
                "Score DB rollback failed. Do not retry; restart the app."
            ) from exc

    @staticmethod
    def _row_signature(row):
        # image_path is deliberately mutable. The remaining persisted
        # fields identify the play, independently of in-memory enrichment.
        return tuple(row[key] for key in (
            "title", "difficulty", "lamp", "score", "exscore", "level",
            "timestamp", "detect_mode", "bestscore", "bestexscore",
        ))

    def _require_result_identity(self, result):
        row_id = getattr(result, "id", None)
        identity = self._committed_row_identities.get(row_id)
        if identity is None or getattr(result, "_row_identity", None) is not identity[0]:
            raise sqlite3.OperationalError("This result reference is stale or belongs to another store/session")
        return row_id, identity

    def _mutate_identified_result(self, result, write):
        """Validate and mutate under the owned mutex and one SQLite writer lock."""
        row_id, identity = self._require_result_identity(result)
        def identified_write():
            # Prevent another SQLite connection from changing this row
            # between the identity check and DELETE/UPDATE.
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT * FROM personal_results WHERE id=?", (row_id,)).fetchone()
            if row is None or self._row_signature(row) != identity[1]:
                raise sqlite3.OperationalError("The persisted result changed; reload before editing")
            return write(row_id)
        return self._commit_owned_write(identified_write)

    def _commit_owned_write(self, write):
        """Run SQL and COMMIT while the caller owns the idle connection lock."""
        try:
            value = write()
            self._require_storage()
            self.db.commit()
            return value
        except BaseException:
            self._rollback_owned_write()
            raise

    def _repair_committed_cache(self, *, committed=True):
        """A successful COMMIT cannot be undone by a cache update failure."""
        logger.exception("Result cache update failed; rebuilding from SQLite")
        try:
            self._reload_result_cache()
        except BaseException as exc:
            self._storage_unsafe = True
            logger.exception("Result cache recovery failed; writes are disabled")
            message = (
                "DBへの書込みは確定しましたが表示の復旧に失敗しました。再試行せず再起動してください。 / "
                "Database write committed, but cache recovery failed. Do not retry; restart the app."
                if committed else
                "表示の復旧に失敗しました。再起動してください。 / Cache recovery failed. Restart the app."
            )
            raise BatchRecoveryError(message) from exc

    def _begin_result_batch(self, *, explicit):
        self._require_idle_storage()
        self._result_batch_owner = threading.current_thread()
        self._result_batch_explicit = explicit
        self._result_batch_failed = False

    def _clear_result_batch(self):
        self._result_batch_owner = None
        self._result_batch_explicit = False
        self._result_batch_failed = False
        self._pending_row_identities.clear()

    def _recover_result_batch(self):
        """Only the owning batch can call this. Re-read durable SQLite rows."""
        # Revoke rolled-back handles even if cache recovery fails.
        self._pending_row_identities.clear()
        try:
            self.db.rollback()
            if self.db.in_transaction:
                raise RuntimeError("SQLite transaction remains after rollback")
            self._reload_result_cache()
        except Exception as exc:
            self._storage_unsafe = True
            logger.exception("Result batch recovery failed; writes are disabled")
            raise BatchRecoveryError(
                "スコアDBの復旧に失敗しました。書込み・アカウント切替を停止しました。再起動してください。 / "
                "Score DB recovery failed. Writes and account changes are disabled; restart the app."
            ) from exc
        finally:
            self._clear_result_batch()

    def _finish_result_batch(self):
        if self._result_batch_owner is not threading.current_thread():
            raise sqlite3.OperationalError("Another result transaction is active")
        try:
            self._require_storage()
            if self._result_batch_failed:
                raise sqlite3.OperationalError("Result batch has a failed write")
            self.db.commit()
        except BaseException:
            self._recover_result_batch()
            raise
        else:
            self._committed_row_identities.update(self._pending_row_identities)
            self._clear_result_batch()

    @contextmanager
    def result_batch(self):
        """Reserve one owner without holding UI/read locks through long imports.

        On cancellation the caller exits normally and commits completed rows.
        On exception, rollback only this batch and reconstruct durable caches.
        """
        with self._mobile_api_lock:
            self._begin_result_batch(explicit=True)
        try:
            yield
        except BaseException:
            with self._mobile_api_lock:
                self._recover_result_batch()
            raise
        else:
            with self._mobile_api_lock:
                self._finish_result_batch()

    def add(self, result: OneResult, commit: bool = True) -> bool:
        with self._mobile_api_lock:
            try:
                self._require_storage()
            except BatchRecoveryError:
                # An implicit batch has no context manager to unwind it.
                # Abort only our own; a foreign caller must not touch it.
                if (not commit and not self._result_batch_explicit
                        and self._result_batch_owner is threading.current_thread()):
                    self._recover_result_batch()
                raise
            if commit:
                self._require_idle_storage()
                return self._add_result_locked(result, commit=True)
            # Retain the legacy same-thread add(commit=False)/commit() API.
            created = self._result_batch_owner is None
            if created:
                self._begin_result_batch(explicit=False)
            elif self._result_batch_owner is not threading.current_thread():
                raise sqlite3.OperationalError("Another result transaction is active")
            if self._result_batch_failed:
                raise sqlite3.OperationalError("Result batch has a failed write")
            if self._result_batch_explicit:
                try:
                    return self._add_result_locked(result, commit=False)
                except BaseException:
                    self._result_batch_failed = True
                    raise
            # The legacy API preserves earlier staged rows on a failed add.
            # A savepoint cannot be the outer transaction (RELEASE would commit).
            try:
                if not self.db.in_transaction:
                    self.db.execute("BEGIN")
                self.db.execute("SAVEPOINT result_batch_row")
            except BaseException:
                # Without an established savepoint we cannot safely keep
                # using the batch; all preceding data belongs to this owner.
                self._recover_result_batch()
                raise
            before_row = dict(self._pending_row_identities)
            try:
                added = self._add_result_locked(result, commit=False)
                self.db.execute("RELEASE result_batch_row")
            except BaseException:
                # Preserve preceding rows for this implicit caller only.
                try:
                    self.db.execute("ROLLBACK TO result_batch_row")
                    self.db.execute("RELEASE result_batch_row")
                    self._pending_row_identities = before_row
                    self._reload_result_cache()
                except Exception:
                    self._recover_result_batch()
                    raise
                if created:
                    self._recover_result_batch()
                raise
            if created and not added:
                self._recover_result_batch()
            return added

    def _add_result_locked(self, result: OneResult, commit: bool) -> bool:
        """リザルトを DB に追加する。

        Args:
            result: 登録するリザルト
            commit: SQLite へ即座に commit するかどうか（大量投入時は False を推奨）
        Returns:
            bool: 実際に登録された場合 True
        """
        if result.detect_mode in (
            detect_mode.play,
            detect_mode.detect,
            detect_mode.init,
        ):
            return False
        if result.score is None or result.lamp is None:
            logger.warning(f"result rejected (score or lamp missing): {result}")
            return False
        if result.title is None:
            logger.warning(f"result rejected (title unknown)")
            return False
        if result.detect_mode != detect_mode.csv_best and result in self.results:
            return False

        # DB から自己ベストを補完（リザルト画面読み取りが失敗していた場合のフォールバック）
        #
        # chart_id だけで引くと、MXM/INF/GRV/HVN/VVD/XCD/ULT を統合した
        # difficulty.maximum 内の別レベル譜面まで候補になる。title/diff を渡して
        # マスタ/レベル判定を必ず通す。
        if result.detect_mode == detect_mode.csv_best and not self._is_master_chart_result(result):
            same_level = [
                old for old in self.search(title=result.title, diff=result.difficulty)
                if old.level == result.level
            ]
            db_score = max((old.score for old in same_level if old.score is not None), default=None)
            db_exscore = max((old.exscore for old in same_level if old.exscore is not None), default=None)
            db_lamp = max((old.lamp for old in same_level), default=clear_lamp.noplay)
        else:
            db_score, db_exscore, db_lamp = self.get_best(
                title=result.title,
                diff=result.difficulty,
            )
        if result.bestscore is None:
            result.bestscore = db_score
        if result.bestexscore is None:
            result.bestexscore = db_exscore

        # 自己ベストのスナップショットは更新があるときのみ登録
        if result.detect_mode in (detect_mode.select, detect_mode.csv_best) and db_score is not None:
            is_score_updated = result.score > db_score
            is_exscore_updated = result.exscore is not None and (
                db_exscore is None or result.exscore > db_exscore
            )
            is_lamp_updated = result.lamp.value > db_lamp.value
            if not (is_score_updated or is_exscore_updated or is_lamp_updated):
                logger.info(f"select result skipped (no update): {result}")
                return False

        # レベル情報が欠損している場合はSongDatabaseから補完
        if result.level is None:
            info = self.song_database.get_song_info(result.title)
            if info:
                result.level = info.get_level(result.difficulty)

        # SQLite へ保存
        data = {
            "title": result.title,
            "difficulty": result.difficulty.value,
            "lamp": result.lamp.value,
            "score": result.score,
            "exscore": result.exscore,
            "level": result.level,
            "timestamp": result.timestamp,
            "detect_mode": result.detect_mode.value if result.detect_mode else None,
            "bestscore": result.bestscore,
            "bestexscore": result.bestexscore,
            "image_path": getattr(result, "image_path", None),
        }
        with self._mobile_api_lock:
            if commit and self.db.in_transaction:
                # A batch import owns its uncommitted rows. Do not commit or
                # roll back that transaction from an unrelated live result.
                raise sqlite3.OperationalError("Another result transaction is active")
            def insert():
                self.db.insert_personal_result(data)
                # Get the inserted ID before commit so a lookup failure rolls back.
                row_id = self.db.execute("SELECT last_insert_rowid()").fetchone()[0]
                row = self.db.execute("SELECT * FROM personal_results WHERE id=?", (row_id,)).fetchone()
                return row_id, (object(), self._row_signature(row))

            last_id, identity = self._commit_owned_write(insert) if commit else insert()
            identities = self._committed_row_identities if commit else self._pending_row_identities
            identities[last_id] = identity
            try:
                result.id = last_id
                result._row_identity = identity[0]
                self.results.append(result)
                self._add_to_result_index(result)
                self._invalidate_best_caches()

                if self._is_master_chart_result(result):
                    key = (result.title, result.difficulty)
                    if key not in self._bests_cache:
                        self._bests_cache[key] = OneBestData()
                    self._bests_cache[key].update(result)
            except BaseException as exc:
                if not commit:
                    raise
                self._repair_committed_cache()
                if not isinstance(exc, Exception):
                    raise

        logger.debug(f"result added! len:{len(self.results)} {result}")
        return True

    def import_score_bests(self, results: list[OneResult]) -> int:
        """CSVのベストを選曲画面で取得したベストと同じルールで取り込む。"""
        with self.result_batch():
            return sum(self.add(result, commit=False) for result in results)

    def delete(self, result: OneResult) -> bool:
        """Delete a stored result; never roll back another caller's transaction."""
        with self._mobile_api_lock:
            try:
                self._require_idle_storage()
            except Exception as exc:
                logger.error(f"削除失敗: {exc}")
                return False
            try:
                row_id, _ = self._require_result_identity(result)
                self._mutate_identified_result(result, self.db.delete_personal_result)
            except Exception as exc:
                logger.error(f"削除失敗: {exc}")
                return False
            # The DELETE was durable. Revoke the identity before updating
            # caches so even an interrupted rebuild cannot target a new row.
            self._committed_row_identities.pop(row_id, None)
            try:
                cached = result
                for index, row in enumerate(self.results):
                    if getattr(row, "id", None) == row_id:
                        cached = self.results.pop(index)
                        break
                self._remove_from_result_index(cached)
                self._session_images = {
                    key: row for key, row in self._session_images.items()
                    if getattr(row, "id", None) != row_id
                }
                self._invalidate_best_caches()
                self._refresh_best_cache(cached.title, cached.difficulty)
            except BaseException as exc:
                self._repair_committed_cache()
                if not isinstance(exc, Exception):
                    raise
            return True

    def _refresh_best_cache(self, title: str, diff: difficulty):
        """特定の譜面のベスト情報を再集計してキャッシュを更新する。"""
        results = self.search(title=title, diff=diff)
        target = [
            r
            for r in results
            if r.detect_mode
            not in (detect_mode.play, detect_mode.detect, detect_mode.init)
        ]
        target = [r for r in target if self._is_master_chart_result(r)]

        key = (title, diff)
        if not target:
            self._bests_cache.pop(key, None)
            return

        best_data = OneBestData()
        for r in target:
            best_data.update(r)
        self._bests_cache[key] = best_data

    def _invalidate_best_caches(self):
        """リザルト変更時にベスト集計キャッシュを無効化する。"""
        self._results_revision += 1
        self._bests_cache_signature = None
        self._display_bests_cache_signature = None

    def commit(self):
        """Commit only the current thread's implicit batch, never another's."""
        with self._mobile_api_lock:
            if self._result_batch_owner is not None:
                if self._result_batch_explicit:
                    raise sqlite3.OperationalError("Explicit result batch owns commit")
                self._finish_result_batch()
            else:
                self._require_idle_storage()
                self._commit_owned_write(lambda: None)

    # ─── 永続化 ────────────────────────────────────────────────────────────────

    def load(self):
        """SQLite からリザルトをロードする。初回は playlog.sdvxh からの移行。"""
        with self._mobile_api_lock:
            self._require_idle_storage()
            if self._legacy_store and os.path.exists(_PLAYLOG_PATH):
                self._migrate_from_bz2pkl()
            self._normalize_v1_titles_in_sqlite()
            try:
                self._reload_result_cache()
            except Exception as e:
                logger.error(f"DBロード失敗: {e}\n{traceback.format_exc()}")
                if self._strict_load:
                    raise

    def _reload_result_cache(self):
        """Strict, read-only reconstruction, also used after batch rollback.

        Build all replacements before publishing; no migration or title writes.
        """
        rows = self.db.get_all_personal_results()
        results = []
        by_chart = {}
        previous = {getattr(r, "id", None): r for r in self.results if getattr(r, "id", None) is not None}
        by_id = {}
        committed_identities = {}
        pending_identities = {}
        for r in rows:
            res = OneResult(
                title=r["title"], difficulty=difficulty(r["difficulty"]),
                lamp=clear_lamp(r["lamp"]), score=r["score"], exscore=r["exscore"],
                level=r["level"], timestamp=r["timestamp"],
                detect_mode=detect_mode(r["detect_mode"]) if r["detect_mode"] is not None else None,
                bestscore=r["bestscore"], bestexscore=r["bestexscore"],
                image_path=r["image_path"] if "image_path" in r.keys() else None,
            )
            res.id = r["id"]
            pending = self._pending_row_identities.get(res.id)
            identity = pending or self._committed_row_identities.get(res.id)
            signature = self._row_signature(r)
            # A changed or missing persisted row is not the old logical play.
            if identity is None or identity[1] != signature:
                identity = (object(), signature)
            res._row_identity = identity[0]
            (pending_identities if pending is not None else committed_identities)[res.id] = identity
            old = previous.get(res.id)
            # Keep an unchanged committed object and its live session-image
            # identity, not objects from rolled-back rows.
            if old is not None and all(
                    getattr(res, k) == getattr(old, k, None) for k in vars(res)
                    if k != "session_image_id"):
                res = old
            results.append(res)
            by_id[res.id] = res
            if res.chart_id:
                by_chart.setdefault(res.chart_id, []).append(res)
        bests = self._build_best_results(results, False)
        display = self._build_best_results(results, True)
        session_images = {}
        for image_id, old in self._session_images.items():
            row_id = getattr(old, "id", None)
            # A live image without a DB row has independent session meaning.
            if row_id is None:
                session_images[image_id] = old
            elif (row_id in by_id and by_id[row_id] == old
                    and getattr(old, "_row_identity", None) is by_id[row_id]._row_identity):
                row = by_id[row_id]
                row.session_image_id = image_id
                session_images[image_id] = row
        self._committed_row_identities = committed_identities
        self._pending_row_identities = pending_identities
        self.results = results
        self._results_by_chart = by_chart
        self._session_images = session_images
        self._invalidate_best_caches()
        self._bests_cache = bests
        self._display_bests_cache = display
        self._bests_cache_signature = self._best_cache_signature(False)
        self._display_bests_cache_signature = self._best_cache_signature(True)
        logger.info(f"DBロード完了: {len(self.results)} 件 (ベストキャッシュ: {len(bests)} 譜面)")

    def _migrate_from_bz2pkl(self):
        """旧 playlog.sdvxh (bz2pkl) から SQLite へデータを移行する"""
        logger.info(f"旧データ形式からの移行を開始します: {_PLAYLOG_PATH}")
        committed = False
        try:
            with bz2.BZ2File(_PLAYLOG_PATH, "rb") as f:
                old_results = pickle.load(f)

            # トランザクションで一括投入
            for res in old_results:
                title = self.song_database.convert_v1_title(res.title)
                data = {
                    "title": title,
                    "difficulty": res.difficulty.value,
                    "lamp": res.lamp.value,
                    "score": res.score,
                    "exscore": res.exscore,
                    "level": res.level,
                    "timestamp": res.timestamp,
                    "detect_mode": res.detect_mode.value if res.detect_mode else None,
                    "bestscore": res.bestscore,
                    "bestexscore": res.bestexscore,
                    "image_path": getattr(res, "image_path", None),
                }
                self.db.insert_personal_result(data)
            self._require_storage()
            self.db.commit()
            committed = True

            # 移行済みファイルをリネーム
            backup_path = _PLAYLOG_PATH.with_suffix(".sdvxh.bak")
            if os.path.exists(backup_path):
                os.remove(backup_path)
            os.rename(_PLAYLOG_PATH, backup_path)
            logger.info(
                f"移行完了: {len(old_results)} 件をSQLiteへ。旧ファイルは .bak に退避しました。"
            )
        except BaseException as e:
            if not committed:
                self._rollback_owned_write()
            else:
                logger.error("Legacy migration committed; backup rename failed")
            logger.error(f"移行失敗: {e}\n{traceback.format_exc()}")
            if self._strict_load or not isinstance(e, Exception):
                raise

    def _normalize_v1_titles_in_sqlite(self):
        """v1表記で残っている曲名をv2/portal表記へ寄せる。"""
        try:
            rows = self.db.execute("SELECT id, title FROM personal_results").fetchall()
            updated = 0
            for row in rows:
                title = row["title"]
                normalized = self.song_database.convert_v1_title(title)
                if normalized != title:
                    self.db.execute(
                        "UPDATE personal_results SET title = ? WHERE id = ?",
                        (normalized, row["id"]),
                    )
                    updated += 1
            if updated:
                self._require_storage()
                self.db.commit()
                logger.info(f"v1曲名表記をv2/portal表記へ更新: {updated} 件")
        except BaseException as exc:
            self._rollback_owned_write()
            logger.warning(f"v1曲名表記の正規化に失敗:\n{traceback.format_exc()}")
            if self._strict_load or not isinstance(exc, Exception):
                raise

    def _is_master_chart_result(self, result: OneResult) -> bool:
        """VF/ベスト集計へ入れてよいmaya2/portalマスタ収録譜面かを判定する。"""
        if result.title is None or result.difficulty is None:
            return False
        info = self.song_database.get_song_info(result.title)
        master_level = info.get_level(result.difficulty) if info else None
        cdiff = self._get_append_cdiff(result.title, result.level)
        if cdiff:
            if cdiff in _NON_PC_APPEND_DIFFS:
                return False
            return True
        if master_level and (result.level is None or result.level == master_level):
            return True
        return False

    def _get_append_cdiff(self, title: str, level: int | None) -> str | None:
        """portalマスタから4th枠の実難易度名を返す。"""
        if not title or not level or self.portal_manager is None:
            return _LOCAL_APPEND_DIFF_OVERRIDES.get((title, level))
        diff_map = self._get_append_diff_map()
        cdiff = diff_map.get((title, level))
        if cdiff is not None:
            return cdiff
        return self._append_diff_norm_map_cache.get(
            (title.strip().lower(), level)
        ) or _LOCAL_APPEND_DIFF_OVERRIDES.get((title, level))

    def _get_append_diff_map(self) -> dict[tuple[str, int], str]:
        """portalの4th難易度マップをマスタ更新単位でキャッシュして返す。"""
        signature = self._portal_signature()
        if self._append_diff_map_cache_signature == signature:
            return self._append_diff_map_cache
        if self.portal_manager is None:
            self._append_diff_map_cache = {}
        else:
            try:
                self._append_diff_map_cache = self.portal_manager.get_4th_diff_map()
            except Exception:
                self._append_diff_map_cache = {}
        self._append_diff_norm_map_cache = {
            (title.strip().lower(), level): cdiff
            for (title, level), cdiff in self._append_diff_map_cache.items()
        }
        self._append_diff_map_cache_signature = signature
        return self._append_diff_map_cache

    def _portal_signature(self):
        """portalマスタ反映に応じてベストキャッシュを作り直すための軽量指紋。"""
        if self.portal_manager is None:
            return None
        master_db = getattr(self.portal_manager, "master_db", None)
        if not master_db:
            return None
        return id(master_db), len(master_db)

    def _best_cache_signature(self, include_unlisted: bool) -> tuple:
        return (self._results_revision, self._portal_signature(), include_unlisted)

    def save(self):
        """全リザルトを保存（SQLite化後は逐次保存のため、互換性のために維持）。"""
        with self._mobile_api_lock:
            self._require_idle_storage()
            self._commit_owned_write(lambda: None)

    def _update_result_image_path_cache(self, result, row_id, image_path):
        # A successful cache reconstruction may have replaced a caller's row
        # object. Update the canonical same-ID row as well as the reference.
        rows = self._results_by_chart.get(result.chart_id, ())
        cached = next((row for row in rows if getattr(row, "id", None) == row_id), None)
        if cached is None:
            cached = next((row for row in self.results if getattr(row, "id", None) == row_id), None)
        if cached is not None:
            cached.image_path = image_path
        result.image_path = image_path

    def update_result_image_path(self, result: OneResult, image_path: str) -> bool:
        """Update image path only after SQL COMMIT succeeds."""
        with self._mobile_api_lock:
            try:
                self._require_idle_storage()
                row_id, _ = self._require_result_identity(result)
                self._mutate_identified_result(
                    result, lambda row_id: self.db.update_personal_result_image_path(row_id, image_path))
            except Exception:
                logger.error(f"リザルト画像パス更新失敗:\n{traceback.format_exc()}")
                return False
            try:
                self._update_result_image_path_cache(result, row_id, image_path)
            except BaseException as exc:
                self._repair_committed_cache()
                # The rebuilt cache is authoritative. Synchronize the
                # ordinary caller object too, even if it was superseded.
                try:
                    result.image_path = image_path
                except Exception:
                    logger.exception("Committed image path could not be copied to old caller object")
                if not isinstance(exc, Exception):
                    raise
            return True

    def load_rivals(self):
        """以前のライバルデータロードロジックを統合 (SQLite化に伴い不要だが互換性のため維持)"""
        pass

    def save_rivals(self):
        """以前のライバルデータ保存ロジックを統合 (SQLite化に伴い不要だが互換性のため維持)"""
        pass

    def import_rival_csv(self, name: str, source: str) -> int:
        """指定ライバルのデータをCSVからインポートする（そのライバルの既存データは全て置き換え）。

        Args:
            name:   ライバル名
            source: ローカルCSVファイルパス or Google Drive URL
                    (https://drive.google.com/open?id=FILEID... 形式)

        Returns:
            int: インポートされた件数（失敗時は -1）
        """
        import io
        import re

        # CSV テキストを取得
        if source.startswith("http"):
            import requests

            # ?id=FILEID 形式または /file/d/FILEID/ 形式に対応
            m = re.search(r"[?&]id=([^&]+)", source) or re.search(
                r"/file/d/([^/?]+)", source
            )
            file_id = m.group(1) if m else None
            url = (
                f"https://drive.google.com/uc?export=download&id={file_id}"
                if file_id
                else source
            )
            try:
                resp = requests.get(url, timeout=30)
                resp.raise_for_status()
                text = resp.content.decode("utf-8-sig")
            except Exception:
                logger.error(f"CSV ダウンロード失敗:\n{traceback.format_exc()}")
                return -1
        else:
            try:
                with open(source, encoding="utf-8-sig", newline="") as f:
                    text = f.read()
            except Exception:
                logger.error(f"CSV ファイル読み込み失敗:\n{traceback.format_exc()}")
                return -1

        reader = csv.DictReader(io.StringIO(text))
        fieldnames = reader.fieldnames or []
        is_arcade = "楽曲名" in fieldnames  # アーケード公式CSVか判定

        results = []
        for row in reader:
            if is_arcade:
                title = row.get("楽曲名", "").strip()
                diff_str = row.get("難易度", "").strip()
                lv_str = row.get("楽曲レベル", "").strip()
                score_str = row.get("ハイスコア", "").strip()
                lamp_str = row.get("クリアランク", "").strip()
                exscore_str = row.get("EXスコア", "").strip()
            else:
                title = row.get("title", "").strip()
                diff_str = row.get("difficulty", "").strip()
                lv_str = row.get("Lv", "").strip()
                score_str = row.get("score", "").strip()
                lamp_str = row.get("lamp", "").strip()
                exscore_str = ""

            if not title or not score_str:
                continue

            diff = (
                convert_difficulty(diff_str) if diff_str else None
            ) or difficulty.maximum
            lamp = convert_lamp(lamp_str)

            try:
                score = int(score_str)
            except ValueError:
                continue

            # レベル: アーケードCSVは小数(18.1等)なので整数部を使う
            try:
                lv = int(float(lv_str)) if lv_str else None
            except ValueError:
                lv = None
            if lv is None:
                info = self.song_database.get_song_info(title)
                if info:
                    lv = info.get_level(diff)

            # EXスコア: 0は未記録扱い
            exscore = None
            try:
                ex = int(exscore_str)
                if ex > 0:
                    exscore = ex
            except (ValueError, TypeError):
                pass

            results.append(
                OneResult(
                    title=title,
                    difficulty=diff,
                    lamp=lamp,
                    score=score,
                    exscore=exscore,
                    level=lv,
                    detect_mode=detect_mode.select,
                )
            )

        self.rival_results[name] = results
        self.save_rivals()
        logger.info(f"ライバルデータインポート完了: {name} {len(results)} 件")
        return len(results)

    def delete_rival(self, name: str):
        """指定ライバルのデータを削除する。"""
        self.rival_results.pop(name, None)
        self.save_rivals()
        logger.info(f"ライバル削除: {name}")

    def get_rival_names(self) -> list:
        """登録ライバル名一覧を返す。"""
        if self.rival_manager is not None:
            return self.rival_manager.rival_names
        return list(self.rival_results.keys())

    def get_rival_count(self, name: str) -> int:
        """指定ライバルのデータ件数を返す。"""
        return len(self.rival_results.get(name, []))

    def get_rival_best(
        self,
        name: str,
        title: str = None,
        diff: difficulty = None,
        chart_id: str = None,
    ) -> Tuple[Optional[int], Optional[int], clear_lamp]:
        """指定ライバルの指定譜面の自己ベスト (score, exscore, lamp) を返す。"""
        if self.rival_manager is not None:
            diff_str = str(diff) if diff is not None else None
            if title is not None and diff_str is not None:
                entry = self.rival_manager.get_score(name, title, diff_str)
                if entry is not None:
                    return entry.score, None, entry.lamp
            return None, None, clear_lamp.noplay
        # 旧 rival_results フォールバック
        key = chart_id
        if key is None and title is not None and diff is not None:
            key = calc_chart_id(title, diff)
        if key is None:
            return None, None, clear_lamp.noplay
        target = [r for r in self.rival_results.get(name, []) if r.chart_id == key]
        if not target:
            return None, None, clear_lamp.noplay
        best_score = max((r.score for r in target if r.score is not None), default=None)
        exscores = [r.exscore for r in target if r.exscore is not None]
        best_ex = max(exscores) if exscores else None
        best_lamp = max((r.lamp for r in target), default=clear_lamp.noplay)
        return best_score, best_ex, best_lamp

    # ─── 検索・集計 ───────────────────────────────────────────────────────────

    def search(
        self,
        title: str = None,
        diff: difficulty = None,
        chart_id: str = None,
    ) -> List[OneResult]:
        """指定譜面の全リザルトを返す（play / detect 含む）。"""
        with self._mobile_api_lock:
            key = chart_id
            if key is None and title is not None and diff is not None:
                key = calc_chart_id(title, diff)
            if key is None:
                return []
            return list(self._results_by_chart.get(key, []))

    def _add_to_result_index(self, result: OneResult):
        """譜面単位の検索用インデックスへリザルトを追加する。"""
        chart_id = result.chart_id
        if chart_id:
            self._results_by_chart.setdefault(chart_id, []).append(result)

    def _remove_from_result_index(self, result: OneResult):
        """譜面単位の検索用インデックスからリザルトを削除する。"""
        chart_id = result.chart_id
        if not chart_id:
            return
        indexed = self._results_by_chart.get(chart_id)
        if not indexed:
            return
        row_id = getattr(result, "id", None)
        for index, row in enumerate(indexed):
            matches = getattr(row, "id", None) == row_id if row_id is not None else row == result
            if matches:
                indexed.pop(index)
                break
        if not indexed:
            self._results_by_chart.pop(chart_id, None)

    def get_best(
        self,
        title: str = None,
        diff: difficulty = None,
        chart_id: str = None,
    ) -> Tuple[Optional[int], Optional[int], clear_lamp]:
        """指定譜面の自己ベスト (best_score, best_exscore, best_lamp) を返す。
        未プレーの場合は (None, None, clear_lamp.noplay)。
        detect_mode.play / detect は集計対象外。
        """
        # キャッシュ（OneBestData）があればそれを使う（O(1)）
        # chart_id しかない場合はキャッシュキーが作れないため検索にフォールバック
        if title and diff:
            key = (title, diff)
            best = self.get_all_best_results().get(key)
            if best:
                return best.best_score, best.best_exscore, best.best_lamp

        results = self.search(title=title, diff=diff, chart_id=chart_id)
        target = [
            r
            for r in results
            if r.detect_mode
            not in (detect_mode.play, detect_mode.detect, detect_mode.init)
        ]
        target = [r for r in target if self._is_master_chart_result(r)]
        if not target:
            return None, None, clear_lamp.noplay

        best_score = max((r.score for r in target if r.score is not None), default=None)
        exscores = [r.exscore for r in target if r.exscore is not None]
        best_ex = max(exscores) if exscores else None
        best_lamp = max((r.lamp for r in target), default=clear_lamp.noplay)
        return best_score, best_ex, best_lamp

    def get_all_best_results(
        self,
        use_cache: bool = True,
        include_unlisted: bool = False,
    ) -> Dict[Tuple[str, difficulty], OneBestData]:
        """全譜面の自己ベストを OneBestData として集計する。

        Args:
            use_cache: Trueなら事前に構築されたキャッシュを返す。
            include_unlisted: Trueならマスタ未収録/レベル不一致譜面も含める。
        Returns:
            Dict[(title, difficulty), OneBestData]
        """
        with self._mobile_api_lock:
            cache_signature = self._best_cache_signature(include_unlisted)
            if use_cache:
                if include_unlisted:
                    if self._display_bests_cache_signature == cache_signature:
                        return self._display_bests_cache
                elif self._bests_cache_signature == cache_signature:
                    return self._bests_cache

            bests = self._build_best_results(self.results, include_unlisted)

            if use_cache:
                if include_unlisted:
                    self._display_bests_cache = bests
                    self._display_bests_cache_signature = cache_signature
                else:
                    self._bests_cache = bests
                    self._bests_cache_signature = cache_signature
            return bests

    def _build_best_results(self, results, include_unlisted):
        bests: Dict[Tuple[str, difficulty], OneBestData] = {}

        for result in results:
            if result.detect_mode in (
                detect_mode.play,
                detect_mode.detect,
                detect_mode.init,
            ):
                continue
            if result.title is None or result.difficulty is None:
                continue
            is_master_chart = self._is_master_chart_result(result)
            if not is_master_chart and not include_unlisted:
                continue

            key = (
                (result.title, result.difficulty)
                if is_master_chart
                else (result.title, result.difficulty, result.level)
            )
            if key not in bests:
                bests[key] = OneBestData()

                # level を musiclist から補完（result に level がない場合）
                if result.level is None and is_master_chart:
                    info = self.song_database.get_song_info(result.title)
                    if info:
                        result.level = info.get_level(result.difficulty)

            bests[key].is_unlisted_chart = (
                bests[key].is_unlisted_chart or not is_master_chart
            )
            cdiff = self._get_append_cdiff(result.title, result.level)
            if cdiff:
                bests[key].display_difficulty = cdiff
            bests[key].update(result)

        return bests

    def get_vf_ranking(self, top_n: int = VF_TOP_N) -> List[OneBestData]:
        """VF寄与値が高い順に上位 top_n 譜面のリストを返す。"""
        bests = self.get_all_best_results()
        sorted_bests = sorted(bests.values(), key=lambda b: b.vf, reverse=True)
        return sorted_bests[:top_n]

    def get_total_vf(self) -> int:
        """総 Volforce を返す（上位 VF_TOP_N 曲の合計）。"""
        bests = self.get_all_best_results()
        return calc_total_vf([b.vf for b in bests.values()])

    def get_today_results(self, start_time: int) -> List[OneResult]:
        """start_time 以降のリザルト画面由来リザルトを新しい順で返す。"""
        return [
            r
            for r in reversed(self.results)
            if detect_mode.is_result(r.detect_mode) and r.timestamp >= start_time
        ]

    # ─── WebSocket 用データ生成 ──────────────────────────────────────────────

    def get_cursong_data(self, title: str, diff: difficulty) -> dict:
        """現在の曲のプレー履歴をWebSocket送信用の辞書で返す。"""
        results = self.search(title=title, diff=diff)
        target = [r for r in results if detect_mode.is_result(r.detect_mode)]

        best_score, best_ex, best_lamp = self.get_best(title=title, diff=diff)
        info = self.song_database.get_song_info(title)
        diff_name = get_chart_name(diff)
        best_data = self.get_all_best_results().get((title, diff))
        level = (
            info.get_level(diff) if info else (best_data.level if best_data else None)
        )
        display_diff_name = diff_name
        grade_s_tier = ""
        puc_tier = ""
        if self.portal_manager:
            try:
                if diff == difficulty.maximum and level:
                    normalized_title = title.strip().lower()
                    for (
                        map_title,
                        map_lv,
                    ), cdiff in self.portal_manager.get_4th_diff_map().items():
                        if (
                            map_lv == level
                            and map_title.strip().lower() == normalized_title
                        ):
                            display_diff_name = cdiff
                            break
                tier_map = self.portal_manager.get_tier_map()
                grade_s_tier, puc_tier = tier_map.get((title, diff), ("", ""))
                if not grade_s_tier and not puc_tier:
                    normalized_title = title.strip().lower()
                    for (map_title, map_diff), tiers in tier_map.items():
                        if (
                            map_diff == diff
                            and map_title.strip().lower() == normalized_title
                        ):
                            grade_s_tier, puc_tier = tiers
                            break
            except Exception:
                logger.debug(f"tier map取得失敗:\n{traceback.format_exc()}")
        best_vf = best_data.vf if best_data else 0
        if not best_vf and best_score and level:
            best_vf = calc_vf(level, best_score, best_lamp)

        data: dict = {
            "chart_id": calc_chart_id(title, diff),
            "title": title,
            "difficulty": diff_name,
            "display_difficulty": display_diff_name,
            "cdiff": display_diff_name if diff == difficulty.maximum else None,
            "lv": str(level or ""),
            "gradeS_tier": grade_s_tier,
            "S_tier": grade_s_tier,
            "PUC_tier": puc_tier,
            "p_tier": puc_tier,
            "best_score": best_score or 0,
            "best_ex": best_ex or 0,
            "max_exscore": self._get_max_exscore(title, diff),
            "best_lamp": best_lamp.value,
            "vf": best_vf,
            "play_count": len(target),
            "last_played": (
                datetime.datetime.fromtimestamp(target[0].timestamp).strftime(
                    "%Y/%m/%d"
                )
                if target
                else ""
            ),
            "items": [],
        }

        for r in reversed(target):
            data["items"].append(
                {
                    "date": datetime.datetime.fromtimestamp(r.timestamp).strftime(
                        "%Y/%m/%d"
                    ),
                    "score": r.score,
                    "exscore": r.exscore,
                    "grade": r.grade,
                    "lamp": r.lamp.value,
                    "vf": r.vf,
                    "pre_score": r.bestscore or 0,
                    "pre_ex": r.bestexscore or 0,
                }
            )

        data["rival_items"] = self.get_cursong_rival_items(
            title, diff_name, best_score, best_ex, best_lamp
        )
        return data

    # ─── スマホ向けHTTP API用データ生成 ─────────────────────────────────────

    @staticmethod
    def _timestamp_text(timestamp: int | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
        if not timestamp:
            return ""
        try:
            return datetime.datetime.fromtimestamp(timestamp).strftime(fmt)
        except Exception:
            return ""

    @staticmethod
    def _lamp_text(lamp: clear_lamp | None) -> str:
        return str(lamp) if lamp else str(clear_lamp.noplay)

    def _mobile_jacket_url(self, chart_id: str | None) -> str:
        if not chart_id:
            return "/resources/no_jacket.png"
        path = self._jacket_path(chart_id)
        if path.exists():
            return f"/jackets/{path.name}?v={self._jacket_version(path)}"
        return "/resources/no_jacket.png"

    @staticmethod
    def _mobile_result_image_id(index: int, result: OneResult) -> str:
        return f"{index}-{int(result.timestamp)}"

    def cache_session_result_image(self, result: OneResult, screen: Image.Image) -> str | None:
        if not getattr(self.config, "result_image_cache_enabled", False):
            return None
        with self._mobile_api_lock:
            try:
                if self._session_image_dir is None:
                    self._session_image_dir = TemporaryDirectory(prefix="sdvx-result-images-")
                image_id = f"session-{uuid4().hex}"
                path = Path(self._session_image_dir.name) / f"{image_id}.jpg"
                screen.convert("RGB").save(path, format="JPEG", quality=90)
            except OSError:
                logger.exception("リザルト画像の一時保存に失敗しました")
                return None
            self._session_images[image_id] = result
            result.session_image_id = image_id
            return image_id

    def update_session_result_image(self, image_id: str, result: OneResult, screen: Image.Image | None = None):
        with self._mobile_api_lock:
            if image_id not in self._session_images:
                return
            self._session_images[image_id] = result
            result.session_image_id = image_id
            path = self._session_result_image_path(image_id)
            if path is not None and screen is not None:
                pending = path.with_suffix(".tmp")
                try:
                    screen.convert("RGB").save(pending, format="JPEG", quality=90)
                    pending.replace(path)
                except OSError:
                    logger.exception("リザルト一時画像の更新に失敗しました")

    def link_session_result_file(self, image_id: str | None, path: Path):
        with self._mobile_api_lock:
            result = self._session_images.get(image_id)
            if result is not None:
                result.image_path = str(path)

    def clear_session_result_images(self):
        with self._mobile_api_lock:
            self._session_images.clear()
            if self._session_image_dir is not None:
                self._session_image_dir.cleanup()
                self._session_image_dir = None

    def _session_result_image_path(self, image_id: str) -> Path | None:
        if image_id in self._session_images and self._session_image_dir is not None:
            path = Path(self._session_image_dir.name) / f"{image_id}.jpg"
            if path.is_file():
                return path
        return None

    @staticmethod
    def _saved_result_image_path(result: OneResult) -> Path | None:
        try:
            if result.image_path and (path := Path(result.image_path)).is_file():
                return path.resolve()
        except (OSError, ValueError):
            pass
        return None

    def _preferred_result_image_path(self, result: OneResult) -> Path | None:
        return self._saved_result_image_path(result) or self._session_result_image_path(
            getattr(result, "session_image_id", None),
        )

    def _mobile_result_image_url(self, result: OneResult) -> str:
        image_id = getattr(result, "session_image_id", None)
        if image_id in self._session_images and self._preferred_result_image_path(result):
            return f"/api/result-images/{image_id}"
        if self._saved_result_image_path(result):
            return f"/api/result-images/{int(result.timestamp)}"
        return ""

    def get_mobile_result_image_path(self, image_id: str | int) -> Path | None:
        if isinstance(image_id, str) and image_id.startswith("session-"):
            result = self._session_images.get(image_id)
            return self._preferred_result_image_path(result) if result is not None else None
        try:
            timestamp = int(image_id)
        except (TypeError, ValueError):
            return None
        for result in self.results:
            if result.timestamp == timestamp and (path := self._saved_result_image_path(result)):
                return path
        return None

    def _serialize_mobile_best(
        self, best: OneBestData, rank: int | None = None
    ) -> dict:
        diff_name = best.display_difficulty or get_chart_name(best.difficulty)
        item = {
            "chart_id": best.chart_id,
            "title": best.title,
            "difficulty": get_chart_name(best.difficulty),
            "display_difficulty": diff_name,
            "lv": best.level,
            "score": best.best_score,
            "exscore": best.best_exscore,
            "max_exscore": self._get_max_exscore(best.title, best.difficulty),
            "grade": best.grade,
            "lamp": best.best_lamp.value,
            "lamp_text": self._lamp_text(best.best_lamp),
            "vf": best.vf,
            "play_count": best.play_count,
            "last_played": self._timestamp_text(best.last_timestamp),
            "jacket_img": self._mobile_jacket_url(best.chart_id),
            "is_unlisted_chart": best.is_unlisted_chart,
        }
        if rank is not None:
            item["rank"] = rank
        return item

    def _serialize_mobile_result(self, result: OneResult) -> dict:
        info = self.song_database.get_song_info(result.title)
        level = info.get_level(result.difficulty) if info else result.level
        chart_id = result.chart_id
        return {
            "id": getattr(result, "id", None),
            "chart_id": chart_id,
            "title": result.title,
            "difficulty": get_chart_name(result.difficulty),
            "display_difficulty": self._get_append_cdiff(result.title, result.level)
            or get_chart_name(result.difficulty),
            "lv": level or result.level or "",
            "score": result.score,
            "exscore": result.exscore,
            "grade": result.grade,
            "lamp": result.lamp.value if result.lamp else clear_lamp.noplay.value,
            "lamp_text": self._lamp_text(result.lamp),
            "vf": result.vf,
            "pre_score": result.bestscore or 0,
            "pre_ex": result.bestexscore or 0,
            "timestamp": result.timestamp,
            "date": self._timestamp_text(result.timestamp),
            "jacket_img": self._mobile_jacket_url(chart_id),
            "image_url": self._mobile_result_image_url(result),
        }

    def _mobile_saved_image_results(self) -> list[tuple[str, OneResult]]:
        items = []
        linked_images = set()
        for index, result in enumerate(self.results):
            if not detect_mode.is_result(result.detect_mode) or not self._preferred_result_image_path(result):
                continue
            image_id = getattr(result, "session_image_id", None)
            if image_id in self._session_images:
                linked_images.add(image_id)
            else:
                image_id = self._mobile_result_image_id(index, result)
            items.append((image_id, result))
        items.extend(
            (image_id, result) for image_id, result in self._session_images.items()
            if image_id not in linked_images and self._preferred_result_image_path(result)
        )
        return items

    def _mobile_result_by_image_id(self, image_id: str) -> OneResult | None:
        try:
            index_text, timestamp_text = str(image_id).split("-", 1)
            index = int(index_text)
            timestamp = int(timestamp_text)
        except (TypeError, ValueError):
            return None
        if index < 0 or index >= len(self.results):
            return None
        result = self.results[index]
        if result.timestamp != timestamp or not detect_mode.is_result(result.detect_mode):
            return None
        return result

    def get_mobile_saved_images_data(self) -> dict:
        items = []
        entries = self._mobile_saved_image_results()
        for image_id, result in sorted(reversed(entries), key=lambda entry: entry[1].timestamp, reverse=True):
            item = self._serialize_mobile_result(result)
            item["image_id"] = image_id
            items.append(item)
        return {
            "folder": {"id": "saved-images", "label": "SAVED IMAGES"},
            "summary": self._mobile_summary_data(items),
            "items": items,
        }

    def _mobile_receipt_start_timestamp(self) -> int:
        if self.mobile_receipt_start_time is not None:
            return int(self.mobile_receipt_start_time)
        offset = int(getattr(self.config, "autoload_offset", 4) or 0)
        return int(datetime.datetime.now().timestamp()) - offset * 3600

    def get_mobile_receipt_data(self) -> dict:
        """スマホビューで選択できるレシート画像レイアウトを返す。"""
        v1_path = Path("out") / "summary_full.png"
        return {
            "folder": {"id": "receipt", "label": "RECEIPT"},
            "items": [
                {
                    "id": "v2",
                    "label": "V2 LAYOUT",
                    "description": "Today's results style",
                    "image_url": "/api/receipt-images/v2",
                    "available": True,
                },
                {
                    "id": "v1",
                    "label": "V1 LAYOUT",
                    "description": "summary_full.png",
                    "image_url": "/api/receipt-images/v1",
                    "available": v1_path.is_file(),
                },
            ],
        }

    def generate_mobile_v2_receipt_image(self) -> bytes:
        from src.receipt_image import generate_v2_receipt_image

        data = self.get_today_results_data(self._mobile_receipt_start_timestamp())
        items = []
        for item in data["items"]:
            row = dict(item)
            jacket_path = self._jacket_path(row.get("chart_id"))
            row["jacket_path"] = str(jacket_path) if jacket_path.is_file() else "resources/no_jacket.png"
            items.append(row)
        return generate_v2_receipt_image(items)

    def generate_mobile_combined_result_image(self, image_ids: list[str]) -> bytes | None:
        images = []
        for image_id in dict.fromkeys(image_ids):
            if image_id.startswith("session-"):
                path = self.get_mobile_result_image_path(image_id)
            else:
                result = self._mobile_result_by_image_id(image_id)
                path = self._preferred_result_image_path(result) if result is not None else None
            if path is not None:
                try:
                    with Image.open(path) as image:
                        images.append((path, image.width, image.height))
                except Exception:
                    logger.exception("投稿用画像の読み込み失敗: %s", path)
        if not images:
            return None

        count = len(images)
        cols = math.ceil(math.sqrt(count))
        rows = math.ceil(count / cols)
        if count == 2:
            cols, rows = 2, 1

        cell_width = max(width for _, width, _ in images)
        cell_height = max(height for _, _, height in images)
        canvas_width = cell_width * cols
        canvas_height = cell_height * rows
        max_side = 4096
        scale = min(1.0, max_side / max(canvas_width, canvas_height))
        if scale < 1.0:
            cell_width = max(1, int(cell_width * scale))
            cell_height = max(1, int(cell_height * scale))
            canvas_width = cell_width * cols
            canvas_height = cell_height * rows

        canvas = Image.new("RGB", (canvas_width, canvas_height), (0, 0, 0))
        resampling_filter = (
            Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
        )
        pasted = False
        for i, (path, width, height) in enumerate(images):
            ratio = min(cell_width / width, cell_height / height)
            size = max(1, int(width * ratio)), max(1, int(height * ratio))
            try:
                with Image.open(path) as image:
                    resized = image.convert("RGB").resize(size, resampling_filter)
            except OSError:
                logger.exception("投稿用画像の読み込み失敗: %s", path)
                continue
            x = (i % cols) * cell_width + (cell_width - resized.width) // 2
            y = (i // cols) * cell_height + (cell_height - resized.height) // 2
            canvas.paste(resized, (x, y))
            pasted = True
        if not pasted:
            return None

        target_size = 4_800_000
        for quality in (90, 86, 82, 78, 74, 70):
            output = BytesIO()
            canvas.save(output, format="JPEG", quality=quality, optimize=True)
            body = output.getvalue()
            output.close()
            if len(body) <= target_size or quality == 70:
                return body
        return None

    def _mobile_summary_data(self, items: list[dict]) -> dict:
        """スマホリストビュー用のランプ/スコア内訳を返す。"""
        total = len(items)
        lamp_keys = [
            ("puc", "PUC", clear_lamp.puc.value),
            ("uc", "UC", clear_lamp.uc.value),
            ("maxxive", "MAXXIVE", clear_lamp.maxxive.value),
            ("exc", "EXC", clear_lamp.exc.value),
            ("clear", "CLEAR", clear_lamp.clear.value),
            ("failed", "FAILED", clear_lamp.played.value),
            ("noplay", "NO PLAY", clear_lamp.noplay.value),
        ]
        score_keys = [
            ("s", "S", lambda score: score >= 9_900_000),
            ("aaa_plus", "AAA+", lambda score: 9_800_000 <= score < 9_900_000),
            ("aaa", "AAA", lambda score: 9_700_000 <= score < 9_800_000),
            ("under_aaa", "UNDER AAA", lambda score: score < 9_700_000),
        ]
        lamp_counts = {key: 0 for key, _label, _value in lamp_keys}
        score_counts = {key: 0 for key, _label, _pred in score_keys}

        for item in items:
            try:
                lamp_value = int(item.get("lamp") or 0)
            except Exception:
                lamp_value = 0
            for key, _label, value in lamp_keys:
                if lamp_value == value:
                    lamp_counts[key] += 1
                    break

            try:
                score = int(item.get("score") or item.get("best_score") or 0)
            except Exception:
                score = 0
            for key, _label, predicate in score_keys:
                if predicate(score):
                    score_counts[key] += 1
                    break

        def rows(defs, counts):
            return [
                {
                    "key": key,
                    "label": label,
                    "count": counts[key],
                    "rate": (counts[key] / total * 100) if total else 0,
                }
                for key, label, *_rest in defs
            ]

        return {
            "total": total,
            "lamps": rows(lamp_keys, lamp_counts),
            "scores": rows(score_keys, score_counts),
        }

    def get_mobile_folders_data(self) -> dict:
        """スマホビューのフォルダ一覧を返す。"""
        bests = self.get_all_best_results(include_unlisted=True)
        levels = sorted(
            {
                b.level
                for b in bests.values()
                if isinstance(b.level, int) and b.level > 0
            },
            reverse=True,
        )
        by_level = {
            lv: sum(1 for b in bests.values() if b.level == lv) for lv in levels
        }
        vf_items = self.get_mobile_vf_folder_data()["items"]
        current = self.get_mobile_current_folder_data()
        saved_image_count = len(self._mobile_saved_image_results())
        return {
            "total_best_charts": len(bests),
            "total_results": sum(
                1 for r in self.results if detect_mode.is_result(r.detect_mode)
            ),
            "total_vf": self.get_total_vf(),
            "levels": [
                {"id": f"level/{lv}", "label": f"LEVEL {lv}", "count": by_level[lv]}
                for lv in levels
            ],
            "special": [
                {"id": "vf", "label": "VF TOP 50", "count": len(vf_items)},
                {
                    "id": "history",
                    "label": "ALL PLAY HISTORY",
                    "count": sum(
                        1 for r in self.results if detect_mode.is_result(r.detect_mode)
                    ),
                },
                {
                    "id": "saved-images",
                    "label": "SAVED IMAGES",
                    "count": saved_image_count,
                },
                {
                    "id": "receipt",
                    "label": "RECEIPT",
                    "count": 2,
                    "count_label": "2 layouts",
                },
                {
                    "id": "current",
                    "label": "CURRENT SONG",
                    "count": len(current.get("items", [])),
                },
            ],
        }

    def get_mobile_level_folder_data(self, level: int) -> dict:
        bests = [
            b
            for b in self.get_all_best_results(include_unlisted=True).values()
            if b.level == level
        ]
        bests.sort(key=lambda b: (-b.vf, -b.best_score, b.title))
        items = [self._serialize_mobile_best(b) for b in bests]
        return {
            "folder": {"id": f"level/{level}", "label": f"LEVEL {level}"},
            "summary": self._mobile_summary_data(items),
            "items": items,
        }

    def get_mobile_vf_folder_data(self) -> dict:
        bests = sorted(
            self.get_all_best_results().values(),
            key=lambda b: (-b.vf, -b.best_score, b.title),
        )
        if len(bests) > VF_TOP_N:
            threshold = bests[VF_TOP_N - 1].vf
            bests = [b for b in bests if b.vf >= threshold]
        items = [self._serialize_mobile_best(b, rank=i) for i, b in enumerate(bests, 1)]
        return {
            "folder": {"id": "vf", "label": "VF TOP 50"},
            "total_vf": self.get_total_vf(),
            "summary": self._mobile_summary_data(items),
            "items": items,
        }

    def get_mobile_current_folder_data(self) -> dict:
        data = self.ws_server.cursong_data if self.ws_server else None
        if not data:
            return {"folder": {"id": "current", "label": "CURRENT SONG"}, "items": []}
        item = dict(data)
        chart_id = item.get("chart_id")
        item["jacket_img"] = self._mobile_jacket_url(chart_id)
        item["lamp_text"] = self._lamp_text(clear_lamp(item.get("best_lamp", 0)))
        item["lamp"] = item.get("best_lamp", 0)
        item["score"] = item.get("best_score", 0)
        item["exscore"] = item.get("best_ex", 0)
        item["max_exscore"] = item.get("max_exscore")
        item["lv"] = (
            int(item["lv"]) if str(item.get("lv", "")).isdigit() else item.get("lv", "")
        )
        items = [item]
        return {
            "folder": {"id": "current", "label": "CURRENT SONG"},
            "summary": self._mobile_summary_data(items),
            "items": items,
        }

    def get_mobile_history_data(self, limit: int = 200, offset: int = 0) -> dict:
        limit = max(1, min(1000, int(limit or 200)))
        offset = max(0, int(offset or 0))
        all_results = [
            r for r in reversed(self.results) if detect_mode.is_result(r.detect_mode)
        ]
        page = all_results[offset : offset + limit]
        items = [self._serialize_mobile_result(r) for r in page]
        return {
            "folder": {"id": "history", "label": "ALL PLAY HISTORY"},
            "total": len(all_results),
            "limit": limit,
            "offset": offset,
            "summary": self._mobile_summary_data(items),
            "items": items,
        }

    def get_mobile_chart_detail_data(self, chart_id: str) -> dict | None:
        results = [
            r
            for r in self.search(chart_id=chart_id)
            if detect_mode.is_result(r.detect_mode)
        ]
        best = None
        for b in self.get_all_best_results(include_unlisted=True).values():
            if b.chart_id == chart_id:
                best = b
                break
        if best is None and not results:
            return None
        title = best.title if best else results[0].title
        diff = best.difficulty if best else results[0].difficulty
        detail = self.get_cursong_data(title, diff)
        if best is not None:
            detail["best"] = self._serialize_mobile_best(best)
        detail["jacket_img"] = self._mobile_jacket_url(chart_id)
        detail["items"] = [
            self._serialize_mobile_result(r)
            for r in sorted(results, key=lambda r: r.timestamp, reverse=True)
        ]
        return detail

    def get_cursong_rival_items(
        self,
        title: str,
        diff_name: str,
        best_score: Optional[int],
        best_ex: Optional[int],
        best_lamp: clear_lamp,
    ) -> list[dict]:
        """現在曲のライバルランキングをWebSocket送信用の辞書リストで返す。"""
        rows = []
        player_name = self.config.player_name if self.config else "ME"

        if best_score is not None:
            rows.append(
                {
                    "player": player_name or "ME",
                    "score": best_score or 0,
                    "exscore": best_ex,
                    "lamp": best_lamp.value if best_lamp else clear_lamp.noplay.value,
                    "lamp_text": self._lamp_text(best_lamp),
                    "is_me": True,
                }
            )

        if self.rival_manager is not None:
            try:
                rival_sources = {
                    rd.name: getattr(rd, "source", "csv")
                    for rd in getattr(self.rival_manager, "rivals", [])
                }
                for name, entry in self.rival_manager.get_all_scores(title, diff_name):
                    rows.append(
                        {
                            "player": name,
                            "score": entry.score or 0,
                            "exscore": entry.exscore,
                            "lamp": entry.lamp.value
                            if entry.lamp
                            else clear_lamp.noplay.value,
                            "lamp_text": self._lamp_text(entry.lamp),
                            "is_me": False,
                            "source": rival_sources.get(name, "csv"),
                        }
                    )
            except Exception:
                logger.error(f"ライバル表示データ生成エラー:\n{traceback.format_exc()}")

        rows.sort(
            key=lambda item: (
                item.get("score") or 0,
                item.get("exscore") if item.get("exscore") is not None else -1,
                item.get("lamp") or 0,
            ),
            reverse=True,
        )
        prev_score = None
        prev_rank = 0
        for idx, item in enumerate(rows, 1):
            score = item.get("score") or 0
            if score != prev_score:
                prev_rank = idx
                prev_score = score
            item["rank"] = prev_rank
            my_score = best_score or 0
            item["diff"] = (item.get("score") or 0) - my_score
        return rows

    def get_today_results_data(self, start_time: int) -> dict:
        """本日のリザルト一覧をWebSocket送信用の辞書で返す。"""
        today = self.get_today_results(start_time)
        items = []
        for r in today:
            info = self.song_database.get_song_info(r.title)
            lv = info.get_level(r.difficulty) if info else r.level
            jacket_path = self._jacket_path(r.chart_id)
            jacket_version = self._jacket_version(jacket_path)
            max_exscore = self._get_max_exscore(r.title, r.difficulty)
            items.append(
                {
                    "chart_id": r.chart_id,
                    "title": r.title,
                    "difficulty": get_chart_name(r.difficulty),
                    "lv": str(lv or ""),
                    "score": r.score,
                    "exscore": r.exscore,
                    "max_exscore": max_exscore,
                    "grade": r.grade,
                    "lamp": r.lamp.value,
                    "vf": r.vf,
                    "jacket_img": self._jacket_url(r.chart_id),
                    "jacket_version": jacket_version,
                    "pre_score": r.bestscore or 0,
                    "pre_ex": r.bestexscore or 0,
                    "is_score_updated": r.is_score_updated(),
                    "is_ex_updated": r.is_exscore_updated(),
                    "timestamp": r.timestamp,
                }
            )
        return {"items": items}

    def _get_max_exscore(self, title: str, diff: difficulty) -> Optional[int]:
        """portal masterから指定譜面のEXスコア理論値を返す。"""
        if self.portal_manager is None or not getattr(
            self.portal_manager, "master_db", None
        ):
            return None
        try:
            _, chart = self.portal_manager._find_chart(title, diff)
            if not chart:
                return None
            value = chart.get("max_ex_score")
            return int(value) if value is not None else None
        except Exception:
            logger.debug(
                f"max_ex_score取得失敗: title={title} diff={diff}\n{traceback.format_exc()}"
            )
            return None

    def get_vf_data(self) -> dict:
        """VFランキングデータをWebSocket送信用の辞書で返す。"""
        ranking = self.get_vf_ranking()
        total_vf = calc_total_vf([b.vf for b in self.get_all_best_results().values()])

        # 難易度名 (INF/GRV/...) 解決用 (正規化タイトル -> Lv -> cdiff)
        norm_diff_map = {}
        if self.portal_manager:
            for (title, lv), cdiff in self.portal_manager.get_4th_diff_map().items():
                norm_diff_map[(title.strip().lower(), lv)] = cdiff

        from src.summary_generator import _LAMP_FILE

        items = []
        for i, b in enumerate(ranking, 1):
            # difficulty.maximum の場合のみ、マスタから個別名称を引く
            cdiff = None
            if b.difficulty == difficulty.maximum:
                cdiff = norm_diff_map.get((b.title.strip().lower(), b.level))

            items.append(
                {
                    "rank": i,
                    "chart_id": b.chart_id,
                    "title": b.title,
                    "difficulty": get_chart_name(b.difficulty),
                    "cdiff": cdiff,
                    "lv": str(b.level),
                    "score": b.best_score,
                    "exscore": b.best_exscore,
                    "grade": b.grade,
                    "lamp": b.best_lamp.value,
                    "lamp_img": _LAMP_FILE.get(b.best_lamp),
                    "vf": b.vf,
                    "jacket_img": self._jacket_url(b.chart_id),
                    "jacket_exists": self._jacket_file_exists(b.chart_id),
                    "jacket_version": self._jacket_version(
                        self._jacket_path(b.chart_id)
                    ),
                }
            )
        return {"total_vf": total_vf, "items": items}

    def _jacket_path(self, chart_id: str) -> Path:
        """保存済みジャケットのパスを返す。新規保存は jpg、既存 png は互換で読む。"""
        for ext in _JACKET_FALLBACK_EXTS:
            path = self.jacket_dir / f"{chart_id}{ext}"
            if path.exists():
                return path
        return self.jacket_dir / f"{chart_id}{_JACKET_EXT}"

    def _jacket_url(self, chart_id: str) -> str:
        path = self._jacket_path(chart_id)
        if path.exists():
            return f"../jackets/{path.name}"
        return "../resources/no_jacket.png"

    def _jacket_file_exists(self, chart_id: str) -> bool:
        return self._jacket_path(chart_id).exists()

    @staticmethod
    def _jacket_version(path: Path) -> int:
        """ブラウザ側のジャケット画像キャッシュを更新するための版番号。"""
        try:
            return int(path.stat().st_mtime)
        except OSError:
            return 0

    def save_jacket_image(
        self, chart_id: str, image: Image.Image, source: str = "result"
    ) -> bool:
        """ジャケット画像を保存する。

        source='select' は仮保存として、既存ファイルがない場合のみ保存する。
        source='result' は確定保存として、未確定なら既存ファイルを上書きして保存する。
        """
        if not chart_id or image is None:
            return False

        path = self.jacket_dir / f"{chart_id}{_JACKET_EXT}"
        is_result_source = source == "result"
        has_jacket_file = self._jacket_file_exists(chart_id)

        if (
            is_result_source
            and chart_id in self._result_jacket_chart_ids
            and has_jacket_file
        ):
            return False
        if not is_result_source and has_jacket_file:
            return False

        try:
            image.convert("RGB").save(
                str(path), format="JPEG", quality=85, optimize=True
            )
            if is_result_source:
                self._result_jacket_chart_ids.add(chart_id)
                self._write_jacket_status()
                logger.info(f"ジャケット画像を確定保存しました: {chart_id}")
            else:
                logger.info(f"ジャケット画像を仮保存しました: {chart_id}")
            return True
        except Exception:
            logger.error(f"ジャケット画像の保存に失敗しました: {chart_id}")
            return False

    def batch_generate_jackets(self, screen_reader):
        """保存済み画像フォルダをスキャンし、ジャケット画像を生成・保存する。"""
        if not self.config or not hasattr(self.config, "image_save_path"):
            return

        import re
        from src.define import RECT_RESULT_JACKET
        from src.funcs import convert_difficulty

        save_path = Path(self.config.image_save_path)
        if not save_path.exists():
            return

        count = 0
        # ファイル名パターン: sdvx_{title}_{diff}_{score}_{ex}_{lamp}_{date}.{png,jpg}
        # または単に diff と title が入っていれば chart_id が作れる
        for img_path in (
            p
            for pattern in ("*.png", "*.jpg", "*.jpeg")
            for p in save_path.glob(pattern)
        ):
            basename = img_path.stem
            # アンダースコアで分割して推測を試みる
            parts = basename.split("_")
            if len(parts) < 3:
                continue

            # title = parts[1], diff = parts[2] (MainWindow.save_image の形式準拠)
            title = parts[1]
            diff_str = parts[2]
            diff = convert_difficulty(diff_str)
            if not diff:
                continue

            cid = calc_chart_id(title, diff)
            if not cid:
                continue

            if cid in self._result_jacket_chart_ids and self._jacket_file_exists(cid):
                continue

            try:
                with Image.open(img_path) as src:
                    img = expand_result_info_area(src)
                jacket = img.crop(RECT_RESULT_JACKET)
                if self.save_jacket_image(cid, jacket):
                    count += 1
            except Exception:
                continue

        if count > 0:
            logger.info(f"一括ジャケット生成完了: {count}件")
        return count

    def get_stats_data(self) -> dict:
        """レベル別（14-20）の統計情報をWebSocket送信用の辞書で返す。"""
        bests = self.get_all_best_results()

        # 楽曲マスターからレベルごとの総譜面数をカウント
        total_charts = {lv: 0 for lv in range(14, 21)}
        for song in self.song_database._songs.values():
            for diff in difficulty:
                lv = song.get_level(diff)
                if lv and 14 <= lv <= 20:
                    total_charts[lv] += 1

        logger.info(f"Stats aggregate: total_charts={total_charts}")

        stats_by_lv = {}
        for lv in range(14, 21):
            # 当該レベルのベストデータを抽出
            lv_bests = [b for b in bests.values() if b.level == lv]

            puc = sum(1 for b in lv_bests if b.best_lamp == clear_lamp.puc)
            uc = sum(1 for b in lv_bests if b.best_lamp == clear_lamp.uc)
            exc = sum(1 for b in lv_bests if b.best_lamp == clear_lamp.exc)
            mxx = sum(1 for b in lv_bests if b.best_lamp == clear_lamp.maxxive)
            clr = sum(1 for b in lv_bests if b.best_lamp == clear_lamp.clear)
            fld = sum(1 for b in lv_bests if b.best_lamp == clear_lamp.played)

            played_count = len(lv_bests)
            noplay = total_charts[lv] - played_count

            # ランク別
            s = sum(1 for b in lv_bests if b.best_score >= 9900000)
            aaa_plus = sum(1 for b in lv_bests if 9800000 <= b.best_score < 9900000)
            aaa = sum(1 for b in lv_bests if 9700000 <= b.best_score < 9800000)

            avg = (
                int(sum(b.best_score for b in lv_bests) / played_count)
                if played_count > 0
                else 0
            )

            stats_by_lv[lv] = {
                "lv": lv,
                "total": total_charts[lv],
                "played": played_count,
                "noplay": noplay,
                "puc": puc,
                "uc": uc,
                "exc": exc,
                "maxxive": mxx,
                "clear": clr,
                "failed": fld,
                "s": s,
                "aaa_plus": aaa_plus,
                "aaa": aaa,
                "average": avg,
            }

        return {
            "date": datetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S"),
            "player_name": self.config.player_name if self.config else "NONAME",
            "total_vf": f"{self.get_total_vf() / 1000:.3f}",
            "lvs": stats_by_lv,
        }

    # ─── CSV 出力 ─────────────────────────────────────────────────────────────

    def write_best_csv(self, csv_path: str = None):
        """全譜面の自己ベストを CSV で出力する。"""
        header = [
            "LV",
            "Title",
            "Difficulty",
            "Lamp",
            "Score",
            "EXScore",
            "Grade",
            "VF",
            "Last Played",
        ]
        destination = Path(csv_path) if csv_path else (
            self.account_paths.out_dir if self.account_paths else Path("out"))
        destination.mkdir(parents=True, exist_ok=True)
        output_file = destination / "sdvx_score.csv"

        bests = self.get_all_best_results()

        with open(output_file, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            for (title, diff), best in sorted(
                bests.items(), key=lambda kv: (-kv[1].vf, kv[0][0])
            ):
                writer.writerow(
                    [
                        best.level,
                        escape_for_csv(title),
                        get_chart_name(diff),
                        str(best.best_lamp),
                        best.best_score,
                        best.best_exscore if best.best_exscore is not None else "",
                        best.grade,
                        best.vf,
                        best.last_play_date,
                    ]
                )
        logger.info(f"CSV 出力完了: {output_file}")

    def write_daily_play_count_csv(self, csv_path: str = None):
        """日ごとのプレイ曲数を CSV で出力する。"""
        header = ["Date", "PlayCount"]
        destination = Path(csv_path) if csv_path else (
            self.account_paths.out_dir if self.account_paths else Path("out"))
        destination.mkdir(parents=True, exist_ok=True)
        output_file = destination / "sdvx_playcount.csv"

        counts: dict[str, int] = {}
        for result in self.results:
            if not detect_mode.is_result(result.detect_mode):
                continue
            date = datetime.datetime.fromtimestamp(result.timestamp).strftime(
                "%Y-%m-%d"
            )
            counts[date] = counts.get(date, 0) + 1

        with open(output_file, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            for date, count in sorted(counts.items()):
                writer.writerow([date, count])
        logger.info(f"日別プレイ曲数CSV 出力完了: {output_file}")

    # ─── ユーティリティ ──────────────────────────────────────────────────────

    def __len__(self) -> int:
        return len(self.results)

    def __str__(self) -> str:
        lines = []
        for r in self.results:
            lines.append(str(r))
        return "\n".join(lines)
