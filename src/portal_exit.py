"""Bound old-account automatic Portal upload and explicit exit outcomes.

The worker receives a snapshot of the pending scores and title aliases, not
a live SQLite connection. Never retry automatically after an ambiguous
response or a locally failed history save.
"""
from dataclasses import dataclass
from types import SimpleNamespace
import logging
import threading

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExitScore:
    title: str
    difficulty: object
    score: int
    exscore: int | None
    lamp: object
    level: int | None


@dataclass(frozen=True)
class PortalExitOutcome:
    kind: str
    status_code: int | None = None

    @property
    def in_flight(self):
        return self.kind == "timeout"


_NO_ELIGIBLE = {"no updated result to upload", "no score data", "no result today"}
_NOT_SUBMITTED = {
    "requests library not installed", "token not set", "start_time not set", "history unavailable",
    "HMAC key not set", "musiclist fetch failed", "all songs failed to match portal DB",
}


def classify_exit_response(response, error):
    if response is None:
        if error in _NO_ELIGIBLE:
            return PortalExitOutcome("no_eligible")
        if error in _NOT_SUBMITTED:
            return PortalExitOutcome("not_submitted")
        return PortalExitOutcome("uncertain")
    status = getattr(response, "status_code", None)
    if type(status) is not int or not 100 <= status <= 599:
        return PortalExitOutcome("uncertain")
    if status != 200:
        return PortalExitOutcome("http_error", status)
    if getattr(response, "portal_history_saved", None) is not True:
        return PortalExitOutcome("history_unconfirmed", status)
    return PortalExitOutcome("accepted", status)


def run_exit_portal_upload(manager, old_db, pending, *, player_name, volforce, timeout=15):
    """Send at most once, using the old profile's manager and only its scores.

    A non-daemon worker keeps the old process (and its account session lock)
    alive while a timed-out request may still finish. The caller must not
    commit a new session choice until this attempt's outcome is known.
    """
    worker = None
    start_attempted = False
    try:
        # Preserve the recorded level, not a master-derived display level.
        scores = tuple(
            ExitScore(r.title, r.difficulty, r.score, r.exscore, r.lamp, getattr(r, "level", None))
            for r in pending
        )
        aliases = {
            r.title: old_db.song_database.convert_v1_title(r.title) for r in scores
        }
        source = SimpleNamespace(song_database=SimpleNamespace(
            convert_v1_title=lambda title: aliases.get(title, title),
        ))
        outcome = []

        def upload():
            try:
                response = manager.upload_scores(
                    source, results=list(scores), player_name=player_name, volforce=volforce,
                )
                outcome.append(classify_exit_response(response, manager.last_upload_error))
            except Exception as exc:
                logger.warning("Portal exit upload failed: %s", type(exc).__name__)
                outcome.append(PortalExitOutcome("uncertain"))

        worker = threading.Thread(target=upload, daemon=False, name="SDVXPortalExitUpload")
        start_attempted = True
        worker.start()
        worker.join(timeout=timeout)
        if worker.is_alive():
            return PortalExitOutcome("timeout")
        return outcome[0] if outcome else PortalExitOutcome("uncertain")
    except Exception as exc:
        logger.warning("Portal exit upload unavailable: %s", type(exc).__name__)
        # start/join/is_alive may fail after publication of the worker. If its
        # completion cannot be proven, treat this as in-flight, not a resolved
        # communication failure. An unstarted worker is known harmless.
        if worker is not None and start_attempted:
            try:
                if worker.is_alive():
                    return PortalExitOutcome("timeout")
            except Exception:
                return PortalExitOutcome("timeout")
        return PortalExitOutcome("uncertain")


def exit_warning(outcome, japanese=True):
    """Use fixed messages, not response bodies, exception strings or tokens."""
    kind = outcome.kind
    if kind == "accepted":
        return None
    if japanese:
        retained = " 元のアカウントのローカルスコアは保持されています。"
        if kind == "no_eligible":
            return "Portalへの送信対象がありませんでした。" + retained
        if kind == "not_submitted":
            return "Portalに送信できませんでした。設定・対象譜面を確認してください。" + retained
        if kind == "http_error":
            return f"PortalがHTTP {outcome.status_code}を返しました。Portalの状態を確認してから、必要に応じて元のアカウントで手動送信してください。自動再送はしません。" + retained
        if kind == "history_unconfirmed":
            return "Portalへの送信は受理されましたが、ローカルの送信履歴を確認できませんでした。再送せずPortalの状態を確認してください。" + retained
        if kind == "timeout":
            return "Portal送信がタイムアウトしました。処理中のため、切替を要求した場合は今回の切替を保留します。完全に終了してから起動し、再送する前にPortalの状態を確認してください。" + retained
        return "Portalへの送信結果を確認できませんでした。自動再送はしません。Portalの状態を確認してから必要に応じて元のアカウントで手動送信してください。" + retained
    retained = " Local scores remain in the original account."
    if kind == "no_eligible":
        return "No scores were eligible for Portal upload." + retained
    if kind == "not_submitted":
        return "Portal upload was not submitted. Check settings and chart eligibility." + retained
    if kind == "http_error":
        return f"Portal returned HTTP {outcome.status_code}. Check Portal before any manual retry; no automatic retry." + retained
    if kind == "history_unconfirmed":
        return "Portal accepted the upload, but the local upload history could not be verified. Check Portal; do not resend automatically." + retained
    if kind == "timeout":
        return "Portal upload timed out. Any requested switch is deferred while this request is in flight. Wait for the old process to exit, and check Portal before any retry." + retained
    return "The Portal upload outcome is unknown. No automatic retry; check Portal before a manual retry using the original account." + retained
