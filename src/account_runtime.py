"""Account session boundary helpers (GUI and settings stay separate)."""
from pathlib import Path
from contextlib import closing
import sqlite3
from src.accounts import DEFAULT_ID, AccountError
from src.classes import detect_mode, difficulty, clear_lamp

# These filenames are transient output products of the application. Never
# enumerate or clean arbitrary files in a user-selected image directory.
ACTIVE_OUTPUTS = (
    "summary_full.png", "summary_small.png", "select_jacket.png",
    "select_title.png", "select_level.png", "select_bpm.png",
    "select_effector.png", "select_illustrator.png", "select_whole.png", "select_difficulty.png", "capture.png",
)


def can_change_account(mode, *, unfinished=False, busy=False):
    return mode in (detect_mode.init, detect_mode.select) and not unfinished and not busy


def check_store(path, *, personal=True):
    """Read-only preflight of existing SQLite stores; never create/migrate.

    A new independent store can be absent. Existing stores must be readable
    and their expected table present. SQLite integrity_check detects corruption
    without silently accepting an empty replacement. Legacy schema additions
    stay the responsibility of the normal loader.
    """
    path = Path(path)
    if not path.exists():
        # Ensure no existing non-directory prevents a new store.
        parent = path.parent
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not parent.is_dir():
            raise AccountError("Invalid score store directory")
        return
    if not path.is_file():
        raise AccountError("Invalid database file")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise AccountError("Database integrity check failed")
            if personal:
                for diff, lamp, mode in db.execute(
                    "SELECT DISTINCT difficulty, lamp, detect_mode FROM personal_results"
                ):
                    difficulty(diff)
                    clear_lamp(lamp)
                    if mode is not None:
                        detect_mode(mode)
            else:
                db.execute("SELECT rival_name,title,difficulty,score,lamp FROM rival_scores LIMIT 1")
    except (sqlite3.Error, ValueError) as exc:
        raise AccountError("Cannot read selected account database") from exc


def check_target(paths):
    check_store(paths.score_db)
    # Default rival and personal data reside in the same legacy database.
    if paths.account.id != DEFAULT_ID:
        check_store(paths.rival_db, personal=False)
    # Also resolve and validate output/history paths before changing registry.
    _ = paths.portal_history


def clear_active_outputs(root):
    """Invalidate the shared legacy OBS presentation surface on startup."""
    out = Path(root) / "out"
    for name in ACTIVE_OUTPUTS:
        path = out / name
        try:
            path.unlink()
        except FileNotFoundError:
            pass
