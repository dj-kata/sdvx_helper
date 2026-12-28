"""Account session boundary helpers (GUI and settings stay separate)."""
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import os
from src.accounts import DEFAULT_ID, AccountError
from src.classes import detect_mode
from src.result import personal_result_from_row

# These filenames are transient output products of the application. Never
# enumerate or clean arbitrary files in a user-selected image directory.
ACTIVE_OUTPUTS = (
    "summary_full.png", "summary_small.png", "select_jacket.png",
    "select_title.png", "select_level.png", "select_bpm.png",
    "select_effector.png", "select_illustrator.png", "select_whole.png", "select_difficulty.png", "capture.png",
)


def can_change_account(mode, *, unfinished=False, busy=False):
    return mode in (detect_mode.init, detect_mode.select) and not unfinished and not busy


def check_store(path, *, personal=True, writable=False):
    """Preflight expected schema and SQLite integrity without migrating data."""
    path = Path(path)
    if not path.exists():
        parent = path.parent
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not parent.is_dir():
            raise AccountError("Invalid score store directory")
        if writable:
            # Verify the destination directory can be created and written,
            # without creating a real store before the old session finishes.
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent):
                    pass
            except OSError as exc:
                raise AccountError("Cannot write selected account directory") from exc
        return
    if not path.is_file():
        raise AccountError("Invalid database file")
    try:
        # Always verify data through a read-only connection. A rejected
        # destination must never reach the writable lock probe.
        uri = path.resolve().as_uri()
        with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise AccountError("Database integrity check failed")
            if personal:
                required = {"id", "title", "difficulty", "lamp", "score", "exscore",
                            "level", "timestamp", "detect_mode", "bestscore", "bestexscore"}
                columns = {r[1] for r in db.execute("PRAGMA table_info(personal_results)")}
                if not required <= columns:
                    raise AccountError("Invalid personal score schema")
                # Validate every row, without migration or writes. A
                # successful integrity check does not validate SQLite
                # dynamic types, so use the exact startup decoder.
                for row in db.execute("SELECT * FROM personal_results"):
                    personal_result_from_row(row)
            else:
                required = {"rival_name", "title", "difficulty", "score", "lamp", "exscore"}
                columns = {r[1] for r in db.execute("PRAGMA table_info(rival_scores)")}
                if not required <= columns:
                    raise AccountError("Invalid rival score schema")
                db.execute("SELECT rival_name,title,difficulty,score,lamp FROM rival_scores LIMIT 1")
        if writable:
            # This separate probe acquires a real SQLite write lock but
            # changes no row or schema. Permission/locking failures veto.
            with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
    except (sqlite3.Error, ValueError) as exc:
        raise AccountError("Cannot read/write selected account database") from exc


def check_target(paths, *, writable=False):
    check_store(paths.score_db, writable=writable)
    if paths.account.store_id != DEFAULT_ID:
        check_store(paths.rival_db, personal=False, writable=writable)
    _ = paths.portal_history


def account_summary_images(results, start_time):
    """Only known result-image references from this score store, across folders."""
    images = set()
    for result in results:
        if not detect_mode.is_result(result.detect_mode) or not result.image_path:
            continue
        try:
            path = Path(result.image_path).resolve()
            if path.is_file() and result.timestamp >= start_time:
                images.add(path)
        except OSError:
            continue
    return sorted(images, key=lambda p: p.stat().st_mtime, reverse=True)


def clear_active_outputs(root):
    """Invalidate the shared legacy OBS presentation surface on startup."""
    out = Path(root) / "out"
    for name in ACTIVE_OUTPUTS:
        path = out / name
        try:
            path.unlink()
        except FileNotFoundError:
            pass
