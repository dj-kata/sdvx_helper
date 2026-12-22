"""SDVX v1 の状態。Qt スレッドから呼び、画像・DB・モデルは保持しない。"""
from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
import logging
from time import monotonic, time_ns
from uuid import uuid4

from src.capture_identity import capture_input_key

TOPICS = ("screen", "select", "play", "result")
CAPTURE_GAP = 2.0
# Spout observations took up to 4.699 s from detect exit to play.
# Allow ~3 s of loading headroom, without relaxing source/gap checks.
DETECT_HANDOFF = 8.0
FRAME_TIMEOUT = 1.0
RESULT_BRIDGE = 10.0
RESULT_RESUME = 1.0
HEARTBEAT = 2.0
DIFFICULTIES = {"novice": "NOV", "advanced": "ADV", "exhaust": "EXH", "maximum": "MXM"}
RESULT_DISPLAYS = {"result": "score", "result_exscore": "ex_score"}
log = logging.getLogger(__name__)


def _guard(fn):
    @wraps(fn)
    def update(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except Exception:
            log.warning("ローカルAPI状態の更新に失敗: %s", fn.__name__, exc_info=True)
    return update


def _number(value):
    return int(value) if type(value) is int and value >= 0 else None


def _lamp(value):
    return getattr(value, "name", None)


def _music(title, difficulty, level, source):
    label = DIFFICULTIES.get(getattr(difficulty, "name", None))
    if not label or not isinstance(title, str) or not title:
        return None
    return {"title": title, "difficulty": label, "level": _number(level), "source": source}


def _identity(music):
    if not music or music["level"] is None:
        return None
    return music["title"], music["difficulty"], music["level"]


def _outcome(status):
    return dict(status=status, music=None, score=None, ex_score=None, lamp=None, grade=None,
                score_display=None, previous=None, updated=None,
                chart_changed=None, confirmation_sequence=None)


@dataclass
class _Result:
    play_id: str | None
    provisional: dict | None
    confirmed: dict | None = None
    handled: bool = False
    bridge_until: float | None = None
    needs_title_check: bool = False
    recognized_key: tuple | None = None


class DeveloperApiState:
    def __init__(self, transport):
        self.transport = transport
        self.session_id = uuid4().hex
        self.sequences = dict.fromkeys(TOPICS, 0)
        self._initial = None
        self.mode = "init"
        self.capture_ready = False
        self.score_display = None
        self._screen_key = None
        self._selection = self._candidate = None
        self._candidate_until = None
        self._play_number = 0
        self._play_id = self._play_music = None
        self._active = False
        self._last_play_publish = 0.0
        self._play_gap = self._result_gap = None
        self._play_gap_interrupted = False
        self._result = None
        self._mode_observed_at = None
        self._last_frame_at = self._token = None
        self._capture_input_key = None

    def _emit(self, topic, data, play_id=None, *, ordered=False):
        # The intervening play number is reserved for transport-side invalidation.
        sequence = self.sequences[topic] + (2 if topic == "play" else 1)
        self.sequences[topic] = sequence
        envelope = dict(version=1, type=topic, session_id=self.session_id, play_id=play_id,
                        sequence=sequence, timestamp_ms=time_ns() // 1_000_000, data=data)
        if self._initial is not None:
            self._initial.append((topic, envelope))
        else:
            self.transport.submit(topic, envelope, ordered=ordered)

    def initial(self):
        messages = self._initial = []
        try:
            self._screen()
            self._emit("select", {"music": None}, ordered=True)
            self._play(monotonic(), ordered=True)
            self._emit("result", _outcome("inactive"), ordered=True)
        finally:
            self._initial = None
        return messages

    def _screen(self):
        key = self.mode, self.capture_ready, self.score_display, self._play_id if self._active else None
        if key != self._screen_key:
            self._screen_key = key
            self._emit("screen", dict(mode=key[0], capture_ready=key[1], score_display=key[2]),
                       key[3], ordered=True)

    def _play(self, now, *, ordered=False):
        self._last_play_publish = now
        payload = dict(active=self._active, music=self._play_music, score_display=None,
                       score=None, ex_score=None, score_valid=False,
                       ex_score_valid=False, valid=False, observed_at_ms=None)
        self._emit("play", payload, self._play_id, ordered=ordered)

    def _clear_identity(self, now):
        if self._active:
            self._active = False
            self._play(now, ordered=True)
        self._play_id = self._play_music = self._candidate = None
        self._candidate_until = self._play_gap = self._result_gap = None
        if self._result is not None:
            self._result = None
            self._emit("result", _outcome("unavailable"), ordered=True)

    @_guard
    def sync_capture_input(self, config, previous_config=None, *, now=None):
        current = capture_input_key(config)
        prior = self._capture_input_key
        if prior is None and previous_config is not None:
            prior = capture_input_key(previous_config)
        self._capture_input_key = current
        if prior is None or prior == current:
            return
        now = monotonic() if now is None else now
        old_play_snapshot = not self._active and self._play_id is not None
        self._play_id = self._play_music = None
        self._clear_identity(now)
        if old_play_snapshot:
            self._play(now, ordered=True)
        self._set_selection(None)
        self._last_frame_at = self._token = None
        self.mode, self.capture_ready, self.score_display = "init", False, None
        self._screen()

    @_guard
    def frame(self, ready, token=None, *, sampled_at=None, now=None):
        now = monotonic() if now is None else now
        at = now if sampled_at is None else sampled_at
        last = self._last_frame_at
        within_timeout = 0 <= now - at < FRAME_TIMEOUT
        new_token = token is None or token != self._token
        fresh = bool(ready and new_token and within_timeout)
        # A generation or capture-path change retires the old play even when
        # the new source's first image is empty or too old.
        changed_source = last is not None and (
            (ready or token is not None) and (token is None) != (self._token is None)
            or token is not None and self._token is not None and token[0] != self._token[0]
        )
        if last is not None and (changed_source or now - last >= CAPTURE_GAP
                                 or fresh and (at < last or at - last >= CAPTURE_GAP)):
            self._clear_identity(now)
            self._set_selection(None)
            self._last_frame_at = last = None
        if fresh:
            self._last_frame_at = last = at
            self._token = token
        reused = not new_token and last is not None and 0 <= now - last < FRAME_TIMEOUT
        available = bool(ready and within_timeout and (fresh or reused))
        if not available:
            if self._play_gap is not None:
                self._play_gap_interrupted = True
            if self._selection is not None:
                self._set_selection(None)
        if available != self.capture_ready:
            self.capture_ready = available
            self._screen()
        if self._active and now-self._last_play_publish >= HEARTBEAT:
            self._play(now)
        return fresh

    def _set_selection(self, value):
        if value != self._selection:
            self._selection = value
            self._emit("select", {"music": value}, ordered=value is None)

    @_guard
    def selection(self, title=None, difficulty=None, level=None, source="select"):
        if not self.capture_ready or source not in ("select", "detect") or source != self.mode:
            return
        value = _music(title, difficulty, level, source)
        if value is None:
            # No arguments is the current selector explicitly reporting a miss.
            # Malformed nonempty metadata must not replace the candidate.
            if title is None and difficulty is None and level is None:
                self._candidate = self._candidate_until = None
            self._set_selection(None)
            return
        self._candidate = value
        self._candidate_until = None
        self._set_selection(value)

    def _defer_play_return(self, now):
        # An init -> play classification is not itself proof of a retry.
        # With uninterrupted capture, leave a longer ambiguous return
        # unassigned until the original result bridge expires or we see
        # independent evidence of actual gameplay (S2b). The original
        # departure timestamp is never renewed by these blank flashes.
        gap = self._play_gap
        return (gap is not None and not self._play_gap_interrupted
                and CAPTURE_GAP <= now - gap[2] <= RESULT_BRIDGE)

    def _start_play(self, now, *, resumed=False):
        self._play_gap = self._result_gap = None
        self._play_gap_interrupted = False
        if not resumed:
            self._play_number += 1
            self._play_id = f"{self.session_id}-{self._play_number}"
            self._play_music = self._candidate
        self._candidate = self._candidate_until = None
        self._active = True
        self._play(now, ordered=True)

    def _result_status(self):
        result = self._result
        if result.confirmed is not None:
            self._emit("result", result.confirmed, result.play_id, ordered=True)
        elif result.handled:
            self._emit("result", _outcome("unavailable"), ordered=True)
        else:
            self._emit("result", _outcome("pending"),
                       None if result.needs_title_check else result.play_id, ordered=True)

    @_guard
    def transition(self, raw_mode, *, handled=False, now=None):
        # Capture loss updates readiness without allowing cached pixels to change identity.
        if not self.capture_ready:
            return
        now = monotonic() if now is None else now
        display = RESULT_DISPLAYS.get(raw_mode)
        mode = "result" if display else raw_mode
        old = self.mode
        self.mode, self.score_display = mode, display
        self._mode_observed_at = now
        if self._candidate_until is not None and now >= self._candidate_until:
            self._candidate = self._candidate_until = None
        if mode == old:
            if mode == "play" and not self._active:
                if not self._defer_play_return(now):
                    self._start_play(now)
            elif mode == "result":
                if self._result is None:
                    self._result = _Result(None, None, handled=handled)
                    self._result_status()
                elif handled and not self._result.handled:
                    # A registered flag is not proof of a successful save.
                    self._result.handled = True
                    self._result_status()
            self._screen()
            return

        if self._active:
            self._active = False
            self._play(now, ordered=True)
            self._play_gap = (self._play_id, self._play_music, now)
            self._play_gap_interrupted = False
        if old == "result":
            self._result_gap = (self._result, now) if mode == "init" and self._result is not None else None
            self._result = None
            self._emit("result", _outcome("inactive"), ordered=True)
        if old in ("select", "detect"):
            self._set_selection(None)
            if mode in ("init", "result") and self._candidate is not None:
                # Only the decided chart may survive a full load. A plain
                # select candidate retains its existing short bridge.
                self._candidate_until = now + (DETECT_HANDOFF if old == "detect" else CAPTURE_GAP)

        if mode in ("select", "detect"):
            self._play_gap = self._result_gap = self._candidate = self._candidate_until = None
        elif mode == "play":
            gap = self._play_gap
            resumed = gap is not None and old == "init" and now-gap[2] < CAPTURE_GAP
            if not (old == "init" and self._defer_play_return(now)):
                self._start_play(now, resumed=resumed)
        elif mode == "result":
            resume = self._result_gap
            gap = self._play_gap
            self._play_gap = self._result_gap = None
            previous = resume[0] if resume else None
            # A decided chart in an unplayed load can survive a false result
            # classification, but never renew its original deadline.
            if (gap or (previous and previous.play_id) or old not in ("detect", "init")
                    or self._candidate and self._candidate["source"] != "detect"):
                self._candidate = self._candidate_until = None
            within_bridge = bool(previous and previous.bridge_until is not None
                                 and now <= previous.bridge_until)
            short_resume = bool(resume and now - resume[1] <= RESULT_RESUME
                                and (previous.handled or previous.bridge_until is None or within_bridge))
            delayed_pending = bool(resume and not handled and not previous.handled
                                   and previous.provisional and within_bridge
                                   and RESULT_RESUME < now - resume[1] < CAPTURE_GAP)
            if short_resume or delayed_pending:
                self._result = previous
                self._result.handled |= handled
                self._result.needs_title_check |= delayed_pending
            else:
                deadline = gap[2] + RESULT_BRIDGE if gap else None
                linked = deadline is not None and now <= deadline
                play_id, provisional = gap[:2] if linked else (None, None)
                self._result = _Result(play_id, provisional, handled=handled,
                                       bridge_until=deadline if linked else None)
            self._result_status()
        self._screen()

    @_guard
    def observe_result_identity(self, title, difficulty, score, lamp):
        # An independently recognized result before a flicker supplies a
        # stronger constraint than the provisional chart (which can misread).
        context = self._result
        if (self.mode == "result" and self.capture_ready and context is not None and not context.handled
                and not context.needs_title_check and title and difficulty is not None
                and score is not None and lamp is not None):
            context.recognized_key = (title, difficulty, score, lamp)

    @_guard
    def settled_result(self, row, *, added, score_display, full_recognition, previous, updated):
        context = self._result
        # Synchronous callback from ResultDatabase.add on this same result.
        # Frame freshness controls recognition, not the SQLite outcome. Capture
        # source changes and long outages already retire the result context.
        if self.mode != "result" or context is None:
            return
        # The actual DB settlement, unlike the registered flag (which can
        # describe a previous result), retires an unplayed load candidate.
        self._candidate = self._candidate_until = None
        if context.handled:
            return
        if not added or getattr(getattr(row, "detect_mode", None), "name", "") not in RESULT_DISPLAYS:
            context.handled = True
            self._result_status()
            return
        music = _music(row.title, row.difficulty, row.level, "result" if full_recognition else "fallback")
        if context.needs_title_check and (
                not full_recognition or music is None or music["title"] != context.provisional["title"]
                or self._mode_observed_at > context.bridge_until
                or context.recognized_key is not None and context.recognized_key != (
                    row.title, row.difficulty, row.score, row.lamp)):
            context.play_id = context.provisional = None
        before = _identity(context.provisional)
        after = _identity(music)
        if not full_recognition and before and before == after:
            music = {**music, "source": context.provisional["source"]}
        previous_score, previous_ex, previous_lamp = previous
        prior = dict(score=_number(previous_score), ex_score=_number(previous_ex), lamp=_lamp(previous_lamp))
        if prior["score"] is None and prior["ex_score"] is None and prior["lamp"] in (None, "noplay"):
            prior = None
        context.confirmed = dict(
            status="confirmed", music=music, score=_number(row.score), ex_score=_number(row.exscore),
            lamp=_lamp(row.lamp), grade=row.grade, score_display=score_display, previous=prior,
            updated=bool(updated), chart_changed=(before != after) if before and after else None,
            confirmation_sequence=self.sequences["result"] + 1,
        )
        context.handled = True
        self._result_status()
