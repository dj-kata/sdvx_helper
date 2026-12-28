"""Portal 送信済みスコアの管理。

out/uploaded_score.pkl に送信済みリビジョン・スコア情報を保存する。
v1 (sdvxh_classes.py) の ManageUploadedScores / OneUploadedScore と互換形式。
"""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
import pickle
import traceback
from typing import List, Optional

from src.logger import get_logger

logger = get_logger(__name__)

UPLOADED_SCORE_PATH = 'out/uploaded_score.pkl'
_HISTORY_LOCK = RLock()


class OneUploadedScore:
    """1件の送信済みスコアを表す。"""

    def __init__(
        self,
        revision: int = None,
        music_id: str = None,
        difficulty: str = None,
        score: int = None,
        exscore: int = None,
        lamp: str = None,
        uploaded_at=None,  # datetime.datetime | None
    ):
        self.revision = revision
        self.music_id = music_id
        self.difficulty = difficulty
        self.score = score
        self.exscore = exscore
        self.lamp = lamp
        self.uploaded_at = uploaded_at

    def __repr__(self) -> str:
        return (
            f'OneUploadedScore(rev={self.revision}, id={self.music_id}, '
            f'diff={self.difficulty}, score={self.score}, lamp={self.lamp})'
        )


class _CompatUnpickler(pickle.Unpickler):
    """v1 (sdvxh_classes 等) のモジュールパスを v2 クラスにマップする互換 unpickler。"""

    def find_class(self, module: str, name: str):
        if name == 'OneUploadedScore':
            return OneUploadedScore
        if name == 'ManageUploadedScores' and 'ManageUploadedScores' in globals():
            return ManageUploadedScores
        return super().find_class(module, name)


class ManageUploadedScores:
    """out/uploaded_score.pkl に送信済みスコアリストを永続化するクラス。"""

    def __init__(self, path: str | Path | None = None):
        # Bind this manager to a single store and credential.
        self._path = Path(UPLOADED_SCORE_PATH if path is None else path).absolute()
        self.scores: List[OneUploadedScore] = []
        self._generation = None
        self.load()

    def push(self, data: OneUploadedScore) -> int:
        self.scores.append(data)
        return len(self.scores)

    def merge(self, scores: List[OneUploadedScore]) -> int:
        """既存データにない送信済みスコアだけを追加する。"""
        existing = {
            (
                s.revision,
                s.music_id,
                s.difficulty,
                s.score,
                s.exscore,
                s.lamp,
            )
            for s in self.scores
        }
        added = 0
        for score in scores:
            key = (
                score.revision,
                score.music_id,
                score.difficulty,
                score.score,
                score.exscore,
                score.lamp,
            )
            if key in existing:
                continue
            self.scores.append(score)
            existing.add(key)
            added += 1
        return added

    def delete(self, revision: int, music_id: str, difficulty: str = None) -> bool:
        for i, s in enumerate(self.scores):
            if s.music_id == music_id and s.revision == revision:
                if difficulty is None or s.difficulty == difficulty:
                    self.scores.pop(i)
                    return True
        return False

    def _disk_generation(self):
        try:
            st = self._path.stat()
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            return None

    def _read_locked(self):
        # Existing corrupt/unreadable data must never be replaced with an empty list.
        generation = self._disk_generation()
        scores = [] if generation is None else load_uploaded_scores_from_path(self._path)
        if self._disk_generation() != generation:
            raise OSError("Portal history changed during read")
        self.scores = scores
        self._generation = generation

    def load(self):
        with _HISTORY_LOCK:
            try:
                self._read_locked()
            except Exception:
                logger.warning(f'uploaded_score.pkl 読み込み失敗:\n{traceback.format_exc()}')
                self.scores = []
                self._generation = None

    def verified_snapshot(self):
        """Do not mistake unreadable upload history for an empty store."""
        with _HISTORY_LOCK:
            self._read_locked()
            return list(self.scores)

    def snapshot(self):
        """Read the current published snapshot, not a stale manager cache."""
        with _HISTORY_LOCK:
            try:
                if self._disk_generation() != self._generation:
                    self.load()
            except OSError:
                self.load()
            return list(self.scores)

    def _write_locked(self, scores):
        target = self._path
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(mode='wb', dir=target.parent,
                                    prefix=target.name + '.', suffix='.tmp', delete=False) as fp:
                temporary = Path(fp.name)
                pickle.dump(scores, fp)
                fp.flush()
                os.fsync(fp.fileno())
                st = os.fstat(fp.fileno())
                generation = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
            os.replace(temporary, target)
            temporary = None
            # The replacement is committed; subsequent metadata refresh is best-effort.
            self.scores = scores
            self._generation = generation
            try:
                self._generation = self._disk_generation()
            except OSError:
                pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    logger.warning('Portal history temporary file cleanup failed')

    def save(self):
        """Compatibility for callers staging edits with push/merge/delete.

        Reject a stale staged snapshot rather than overwriting another successful
        commit. Production writes use the atomic update methods below.
        """
        with _HISTORY_LOCK:
            try:
                if self._disk_generation() != self._generation:
                    raise OSError("Portal history snapshot is stale")
                self._write_locked(list(self.scores))
            except Exception:
                self.load()
                raise

    def _update(self, operation):
        """Apply a mutation to the latest disk snapshot under a process-wide lock."""
        with _HISTORY_LOCK:
            self._read_locked()
            previous = self.scores
            self.scores = list(previous)
            try:
                result = operation()
                if self.scores != previous:
                    self._write_locked(self.scores)
                else:
                    self.scores = previous
            except Exception:
                self.scores = previous
                raise
            return result

    def append_and_save(self, scores):
        return self._update(lambda: self.scores.extend(scores))

    def merge_and_save(self, scores):
        return self._update(lambda: self.merge(scores))

    def delete_and_save(self, revision, music_id, difficulty=None):
        return self._update(lambda: self.delete(revision, music_id, difficulty))

    def delete_local_entry_and_save(self, entry: OneUploadedScore) -> bool:
        """Rev.-1 の履歴だけを対象に、表示した1件と確実に一致する場合のみ削除する。"""
        if entry.revision != -1:
            raise ValueError("Local deletion requires a missing revision")

        fields = ("revision", "music_id", "difficulty", "score", "exscore", "lamp", "uploaded_at")

        def key(row):
            return tuple(getattr(row, name, None) for name in fields)

        selected = key(entry)

        def remove_selected():
            # 最新の履歴を読み直すため、画面の行番号やオブジェクトの同一性は使えない。
            matches = [i for i, row in enumerate(self.scores) if key(row) == selected]
            if len(matches) != 1:
                return False
            self.scores.pop(matches[0])
            return True

        return self._update(remove_selected)

    def get_by_revision(self, revision: int) -> List[OneUploadedScore]:
        return [s for s in self.snapshot() if s.revision == revision]


def load_uploaded_scores_from_path(path: str) -> List[OneUploadedScore]:
    """v1/v2 の uploaded_score.pkl から送信済みスコアリストを読み込む。"""
    with open(path, 'rb') as fp:
        data = _CompatUnpickler(fp).load()

    if isinstance(data, ManageUploadedScores):
        data = data.scores

    if not isinstance(data, (list, tuple)):
        raise ValueError('uploaded_score.pkl のフォーマットが不正です')

    scores: List[OneUploadedScore] = []
    for item in data:
        if isinstance(item, OneUploadedScore):
            scores.append(item)
            continue
        scores.append(OneUploadedScore(
            revision=getattr(item, 'revision', None),
            music_id=getattr(item, 'music_id', None),
            difficulty=getattr(item, 'difficulty', None),
            score=getattr(item, 'score', None),
            exscore=getattr(item, 'exscore', None),
            lamp=getattr(item, 'lamp', None),
            uploaded_at=getattr(item, 'uploaded_at', None),
        ))
    return scores
