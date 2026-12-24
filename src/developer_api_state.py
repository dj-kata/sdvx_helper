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
# R34: a separate, confirmation-only deadline for a narrowly observed
# completion-like sequence. It never extends the normal pending/live bridge.
LATE_COMPLETION_WINDOW = 15.0
PUC_WINDOW = 20.0
PUC_FIRST_RETURN_LIMIT = 4.0
PUC_ECHO_LIMIT = 0.5
RESULT_RESUME = 1.0
RETRY_FLASH_LIMIT = 0.5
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
class _Completion:
    play_id: str
    chart: dict
    departure: float
    generation: int
    display: str
    values: tuple
    return_at: float | None = None
    first_blank: float | None = None
    last_blank: float | None = None
    returned: bool = False
    puc: bool = False
    echo_start: float | None = None
    echo_end: float | None = None
    interlude: float | None = None
    finished: float | None = None
    after_flash: bool = False

    @property
    def deadline(self):
        if not self.puc:
            return self.departure + LATE_COMPLETION_WINDOW
        limit = self.departure + PUC_WINDOW
        return min(limit, self.finished + RESULT_BRIDGE) if self.finished is not None else limit

    def observe_first_stage(self, reading, mode, sample):
        # The first flash must be bracketed by actual unclassified samples.
        # Repeated cached pixels and an extended or recurring HUD cannot qualify.
        if mode is None:
            if reading.score is not None or reading.ex_score is not None:
                return False
            if self.first_blank is None:
                self.first_blank = sample
            self.last_blank = sample
            return True
        if (self.last_blank is None or mode != self.display
                or (reading.score, reading.ex_score) != self.values):
            return False
        if self.echo_start is None:
            self.echo_start = sample
        elif self.last_blank > self.echo_start or sample > self.echo_start + PUC_ECHO_LIMIT:
            return False
        self.echo_end = sample
        return True


@dataclass
class _RetryProbe:
    """One unrecognized result flash. Never carry a play ID into a retry."""
    chart: dict
    generation: int
    ceiling: tuple
    departure: float
    entered: float
    started: float | None = None
    start_sample: float | None = None
    last_sample: float | None = None
    previous: tuple | None = None
    verified: bool = False

    def observe(self, sample, mode, values, reading):
        # The capture that triggered play can precede the decision timestamp.
        # Only that exact fresh frame is admissible before started.
        if reading is None or (sample < self.started and sample != self.start_sample):
            return False
        if self.last_sample is not None and not self.last_sample < sample < self.last_sample + FRAME_TIMEOUT:
            return False
        self.last_sample = sample
        if self.previous is None:
            if sample >= self.started + FRAME_TIMEOUT:
                return False
            # A fresh but unreadable HUD is not zero. Wait for the first
            # actual pair within the original start window, not a later reset.
            if (mode in (None, "score") and reading.score is None and reading.ex_score is None):
                return True
            if mode != "score" or values != (0, 0):
                return False
        elif mode != "score" or None in values:
            return False
        elif values != (0, 0) or self.previous != (0, 0):
            if not all(a < b < cap for a, b, cap in zip(self.previous, values, self.ceiling)):
                return False
            self.verified = self.previous != (0, 0)
        self.previous = values
        return True


@dataclass
class _Result:
    play_id: str | None
    provisional: dict | None
    confirmed: dict | None = None
    handled: bool = False
    bridge_until: float | None = None
    needs_title_check: bool = False
    recognized_key: tuple | None = None
    late_completion: _Completion | None = None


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
        self._last_frame_at = self._token = self._fresh_frame_at = None
        self._capture_input_key = None
        self._live_generation = self._live_display = None
        self._live_values = (None, None)
        self._live_observed = self._live_sample_at = self._live_deadline = None
        self._reset_score_history()

    def _emit(self, topic, data, play_id=None, *, ordered=False, live_generation=None, live_deadline=None,
              snapshot_only=False):
        # The intervening play number is reserved for transport-side invalidation.
        sequence = self.sequences[topic] + (2 if topic == "play" else 1)
        self.sequences[topic] = sequence
        envelope = dict(version=1, type=topic, session_id=self.session_id, play_id=play_id,
                        sequence=sequence, timestamp_ms=time_ns() // 1_000_000, data=data)
        if self._initial is not None:
            self._initial.append((topic, envelope))
        else:
            if live_generation is None:
                self.transport.submit(topic, envelope, ordered=ordered)
            elif snapshot_only:
                self.transport.submit(topic, envelope, live_generation=live_generation,
                                      live_deadline=live_deadline, snapshot_only=True)
            else:
                self.transport.submit(topic, envelope, ordered=ordered, live_generation=live_generation,
                                      live_deadline=live_deadline)
        return envelope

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

    def _play(self, now, *, ordered=False, snapshot_only=False):
        if not snapshot_only:
            self._last_play_publish = now
        score, ex_score = self._live_values
        payload = dict(active=self._active, music=self._play_music, score_display=self._live_display,
                       score=score, ex_score=ex_score, score_valid=score is not None,
                       ex_score_valid=ex_score is not None, valid=score is not None and ex_score is not None,
                       observed_at_ms=self._live_observed)
        return self._emit("play", payload, self._play_id, ordered=ordered,
                          live_generation=self._live_generation if self._live_display is not None else None,
                          live_deadline=self._live_deadline, snapshot_only=snapshot_only)

    def _clear_live(self, *, preserve_score_streak=False):
        self._retry_evidence = self._resume_evidence = self._return_observation = None
        self._live_generation = self._live_display = self._live_observed = None
        self._live_sample_at = self._live_deadline = None
        self._live_values = (None, None)
        if not preserve_score_streak:
            self._break_score_streaks()

    def _break_score_streaks(self):
        for idx in range(2):
            self._break_score_streak(idx)

    def _break_score_streak(self, idx):
        pending = self._suspect[idx]
        if pending is not None and pending[2]:
            value, at, _, limit = pending
            # A short gap breaks the evidence, not the original jump allowance.
            # Do not refresh the expiry with missing or unobserved ticks.
            self._suspect[idx] = value, at, 0, limit
        self._recovery[idx] = None

    def _reset_score_history(self):
        self._retry_evidence = self._resume_evidence = self._return_observation = None
        self._completion = self._completion_live = self._completion_chart = None
        self._departure_at = self._completion_note = None
        self._retry_probe = None
        self._accepted = [None, None]
        self._score_floor = [None, None]
        self._rejoin_ceiling = [None, None]
        self._suspect = [None, None]
        self._recovery = [None, None]

    def _recover_after_high_read(self, idx, value, now, rate):
        floor = self._score_floor[idx]
        if floor is not None and value < floor:
            self._recovery[idx] = None
            return None
        candidate = self._recovery[idx]
        count = 1
        if candidate is not None:
            prev, observed_at, previous_count = candidate
            elapsed = now - observed_at
            if 0 < elapsed < FRAME_TIMEOUT:
                if prev == value:
                    # Flat or reused OCR is not evidence of a rising trajectory.
                    self._recovery[idx] = value, now, previous_count
                    return None
                if 0 < value - prev <= max(1.0, elapsed * 8.0) * rate:
                    count = previous_count + 1
        if count < 3:
            self._recovery[idx] = value, now, count
            return None
        ceiling = self._rejoin_ceiling[idx]
        if ceiling is None or value <= ceiling:
            # Ordinary recovery, or a return to the pre-jump range. A lower
            # but still displaced series may be published without becoming
            # the new floor; a second/third jump must not ratchet it upward.
            self._score_floor[idx] = candidate[0]
            self._rejoin_ceiling[idx] = None
        self._accepted[idx] = value, now
        self._recovery[idx] = None
        return value

    def _validated_score(self, idx, value, now):
        value = _number(value)
        if value is None or value > (10_000_000 if idx == 0 else 99_999):
            self._break_score_streak(idx)
            return None
        was = self._accepted[idx]
        if was is not None:
            old_value, old_at = was
            rate = 500_000 if idx == 0 else 1000
            if value < old_value:
                self._suspect[idx] = None
                return self._recover_after_high_read(idx, value, now, rate)
            self._recovery[idx] = None
            # Conservative guards, not calibrated thresholds. Hold implausible
            # jumps and require coherent evidence to recover after a bad baseline.
            limit = max(1.0, (now - old_at) * 8.0) * rate
            pending = self._suspect[idx]
            if pending is not None and 0 <= now - pending[1] < FRAME_TIMEOUT:
                # Freeze the allowance at the start of a continuous suspect
                # run. Neither a plateau nor a small dip earns a pass merely
                # because time since the last accepted value has increased.
                limit = pending[3]
            else:
                pending = None
            if value - old_value > limit:
                count = 1
                if pending is not None and pending[2]:
                    last, last_at, last_count, _ = pending
                    elapsed = now - last_at
                    if value == last:
                        self._suspect[idx] = (last, now, last_count, limit)
                        return None
                    if elapsed > 0 and 0 < value - last <= max(1.0, elapsed * 8.0) * rate:
                        count = last_count + 1
                self._suspect[idx] = (value, now, count, limit)
                if count < 3:
                    return None
                # Publishing coherent growth doesn't make its level trusted.
                # Freeze the original jump boundary across later high/lower
                # plateaus, gaps and subscriptions. Only a return to that
                # range (or a new play) can end this provisional period.
                if self._rejoin_ceiling[idx] is None:
                    self._rejoin_ceiling[idx] = old_value + limit
            if value > old_value and self._rejoin_ceiling[idx] is None:
                self._score_floor[idx] = old_value
        self._accepted[idx] = value, now
        self._suspect[idx] = None
        return value

    def _resolve_play_return(self, reading, mode, generation, sample, now):
        """Return the already validated scores if this observation resumes play.

        Keep the R9 streak evidence even when declining a continuation. Only
        commit accepted values/timestamps/floors when the episode is resolved;
        the original departure deadline stays untouched in the meantime.
        """
        if mode is None:
            self._clear_live()
            return None
        previous = self._return_observation
        if previous is not None:
            if sample <= previous[2]:
                return None  # a reused observation cannot count as fresh evidence
            if previous[:2] != (mode, generation) or sample - previous[2] >= FRAME_TIMEOUT:
                self._clear_live()
        self._return_observation = (mode, generation, sample)

        values = (_number(reading.score), _number(reading.ex_score))
        values = tuple(v if v is not None and v <= limit else None
                       for v, limit in zip(values, (10_000_000, 99_999)))
        prior = tuple(a[0] if a is not None else None for a in self._accepted)
        # Prefer EX when available. Evidence must be from the same mode,
        # score channel, subscription generation and consecutive fresh samples.
        idx = next((i for i in (1, 0) if values[i] is not None and prior[i] is not None), None)
        if idx is not None and values[idx] < prior[idx]:
            self._resume_evidence = None
            self._break_score_streaks()
            value = values[idx]
            old = self._retry_evidence
            if value == 0 and all(v in (None, 0) for v in values):
                self._retry_evidence = (mode, generation, idx, sample, 0, 1)
            elif (old is not None and old[:3] == (mode, generation, idx)
                  and 0 < sample - old[3] < FRAME_TIMEOUT
                  and 0 < value - old[4] <= max(1.0, (sample - old[3]) * 8.0)
                      * (500_000 if idx == 0 else 1000)
                  and all(v is None or p is None or v < p for v, p in zip(values, prior))):
                if old[5] == 2:
                    # A proven same-input retry can carry the last decided
                    # chart privately for later exact result verification.
                    # Never publish it as the new play's music without a
                    # fresh decision, and never reuse the old play ID.
                    retry_chart = self._completion_chart
                    self._start_play(now, retry_chart=retry_chart)
                    self._screen()
                    return tuple(self._validated_score(i, v, now) for i, v in enumerate(values))
                self._retry_evidence = (mode, generation, idx, sample, value, old[5] + 1)
            else:
                self._retry_evidence = None
            return None
        self._retry_evidence = None
        if not any(v is not None for v in values) or any(
                v is not None and p is not None and v < p for v, p in zip(values, prior)):
            self._resume_evidence = None
            self._break_score_streaks()
            return None

        has_prior = any(p is not None for p in prior)
        if not has_prior:
            # Without any previous readable value, require two distinct
            # fresh increasing observations.
            idx = next(i for i in (1, 0) if values[i] is not None)
            value = values[idx]
            previous = self._resume_evidence
            self._resume_evidence = (mode, generation, idx, sample, value)
            if (previous is None or previous[:3] != self._resume_evidence[:3]
                    or not 0 < sample - previous[3] < FRAME_TIMEOUT
                    or not 0 < value - previous[4] <= max(1.0, (sample - previous[3]) * 8.0)
                        * (500_000 if idx == 0 else 1000)):
                return None

        # R9 fixes the allowance at the first held jump. Keep those per-field
        # suspect/recovery tuples across unsuccessful attempts, but roll back
        # changes to accepted values and their trusted baseline metadata.
        # The lists contain only immutable numbers/tuples: shallow copies suffice.
        history = self._accepted.copy(), self._score_floor.copy(), self._rejoin_ceiling.copy()
        accepted = tuple(self._validated_score(i, v, now) for i, v in enumerate(values))
        if has_prior:
            resume = any(v is not None and p is not None and v > p for v, p in zip(accepted, prior))
        else:
            resume = accepted[idx] is not None
        if not resume:
            self._accepted, self._score_floor, self._rejoin_ceiling = history
            return None

        # Do not break the other field's hold or validate this same frame
        # again in observe_live. Both would corrupt the R9 streak evidence.
        self._start_play(now, resumed=True, preserve_score_streak=True)
        self._screen()
        return accepted

    def _drop_completion(self, reason):
        self._completion_note = reason
        self._completion = None

    def result_correlation_evidence(self, detected):
        """Local diagnostic at read time, never part of an API envelope."""
        if self._departure_at is None or self._result is None:
            return None
        def matches(index, key):
            accepted = self._accepted[index]
            value = detected.get(key)
            return None if accepted is None or value is None else bool(accepted[0] == value)

        return dict(elapsed_ms=round((self._mode_observed_at - self._departure_at) * 1000),
                    late_candidate=self._result.late_completion is not None,
                    discarded=self._completion_note,
                    accepted_score_matches=matches(0, "score"),
                    accepted_ex_matches=matches(1, "exscore"))

    def _observe_completion_return(self, reading, mode, generation, sample, now):
        candidate = self._completion
        if candidate is None:
            return
        if (candidate.return_at is None or candidate.returned
                or generation != candidate.generation or reading is None):
            self._drop_completion("missing_or_invalid_sample")
            return
        first_stage = candidate.puc and candidate.interlude is None
        # Both R34 and stage two reject a readable HUD, even on a stale call.
        if not first_stage and (mode is not None or reading.score is not None or reading.ex_score is not None):
            self._drop_completion("unexpected_visible_hud")
            return
        previous = candidate.last_blank
        if first_stage and candidate.echo_end is not None:
            previous = max(previous, candidate.echo_end)
        if previous is not None and sample <= previous:
            if first_stage:
                self._drop_completion("reused_sample")
            return
        if ((previous is None and now - candidate.return_at >= FRAME_TIMEOUT)
                or (previous is not None and sample - previous >= FRAME_TIMEOUT)):
            self._drop_completion("sample_gap")
            return
        if first_stage:
            if not candidate.observe_first_stage(reading, mode, sample):
                self._drop_completion("invalid_echo")
            return
        if previous is None:
            candidate.first_blank = sample
        candidate.last_blank = sample

    def _record_completion_live(self, mode, generation, sample, reading):
        if mode is None:
            # A vanished HUD often precedes the first screen departure.
            # Keep the last valid evidence, never republish it.
            if (reading is None or reading.score is not None or reading.ex_score is not None
                    or (self._completion_live is not None
                        and self._completion_live[1] != generation)):
                self._completion_live = None
            return
        fields = (0, 1) if mode == "score" else (1,)
        if ((self._completion_chart is not None or self._retry_probe and self._retry_probe.verified)
                and all(self._live_values[i] is not None and self._live_values[i] > 0
                        and self._rejoin_ceiling[i] is None and self._suspect[i] is None
                        and self._recovery[i] is None for i in fields)):
            self._completion_live = mode, generation, sample, self._live_values
        else:
            self._completion_live = None

    def _completion_transition(self, old, mode, now):
        if self._active:
            self._completion = None
            self._departure_at = now
            self._completion_note = None
            last = self._completion_live
            chart = self._completion_chart
            probe = self._retry_probe
            self._retry_probe = None
            if (probe and probe.verified and last and last[0] == "score"
                    and all(v > cap for v, cap in zip(last[3], probe.ceiling))):
                chart = probe.chart
            if (old == "play" and mode == "init" and last is not None
                    and _identity(chart) is not None
                    and last[1] == self.transport.play_generation()
                    and 0 <= now-last[2] < CAPTURE_GAP):
                self._completion = _Completion(self._play_id, chart, now, last[1], last[0], last[3],
                                               after_flash=probe is not None)
            elif mode == "init":
                self._completion_note = "no_decision" if chart is None else "no_recent_final_values"
            self._completion_live = None
            return
        candidate = self._completion
        if candidate is None:
            return
        if (old == "init" and mode == "result" and candidate.return_at is None
                and not candidate.after_flash and candidate.display == "score"
                and candidate.departure < now < candidate.departure + CAPTURE_GAP):
            self._retry_probe = _RetryProbe(candidate.chart, candidate.generation, candidate.values,
                                            candidate.departure, now)
        if old == "init" and mode == "play" and candidate.return_at is None:
            if candidate.interlude is None and candidate.departure <= now < candidate.departure + PUC_FIRST_RETURN_LIMIT:
                candidate.puc = now >= candidate.departure + CAPTURE_GAP
                candidate.return_at = now
                return
            if candidate.interlude is not None and candidate.interlude <= now < candidate.interlude + FRAME_TIMEOUT:
                candidate.return_at = now
                return
        elif (old == "play" and mode == "init" and candidate.return_at is not None
                and not candidate.returned and candidate.first_blank is not None
                and 0 <= now - candidate.last_blank < FRAME_TIMEOUT
                and now <= candidate.departure + RESULT_BRIDGE):
            if candidate.puc and candidate.interlude is None:
                if (candidate.echo_start is not None and candidate.echo_end > candidate.echo_start
                        and candidate.last_blank > candidate.echo_end
                        and now < candidate.return_at + CAPTURE_GAP):
                    candidate.interlude = now
                    candidate.return_at = candidate.first_blank = candidate.last_blank = None
                    return
            elif candidate.last_blank - candidate.first_blank >= FRAME_TIMEOUT:
                candidate.returned = True
                candidate.finished = now
                return
        elif (old == "init" and mode == "result" and candidate.returned
                and candidate.departure + RESULT_BRIDGE < now <= candidate.deadline):
            # Move into the result context below. Pending still has null ID.
            return
        if mode == "result" and now <= candidate.departure + RESULT_BRIDGE:
            self._completion = None
        elif old == "play" and mode == "init":
            self._drop_completion("incomplete_first_return" if candidate.puc else "insufficient_blank_return")
        else:
            self._drop_completion("unexpected_transition")

    def _invalidate_completion(self):
        self._completion = self._completion_live = None
        if self._result is not None:
            self._result.late_completion = None

    @_guard
    def observe_live(self, reading, observed_ms, generation, *, now=None, sampled_at=None,
                     diagnostic=None):
        # One OCR observation may use the current fresh capture for retry
        # evidence; another call without frame() cannot reuse that evidence.
        fresh_frame = self._fresh_frame_at
        self._fresh_frame_at = None
        if self.mode != "play" or not self.capture_ready:
            return
        if generation is None or generation != self.transport.play_generation():
            return
        wall_now = monotonic()
        now = wall_now if now is None else now
        sample = now if sampled_at is None else sampled_at
        if not sample <= now < sample + FRAME_TIMEOUT:
            reading = None
        mode = getattr(reading, "score_display", None)
        if mode not in ("score", "ex_score"):
            mode = None
        resumed_values = None
        if not self._active:
            if not self._defer_play_return(now):
                return
            self._observe_completion_return(reading, mode, generation, sample, now)
            resumed_values = self._resolve_play_return(reading, mode, generation, sample, now)
            if resumed_values is None:
                if diagnostic is not None:
                    diagnostic.update(before=(None, (None, None)), after=(None, (None, None)),
                                      event=None, snapshot_only=False, play_id=self._play_id,
                                      session_id=self.session_id, reason="ambiguous_terminal_return")
                return
        previous = self._live_display, self._live_values
        new_subscription = generation != self._live_generation
        if resumed_values is None and (new_subscription or mode != self._live_display):
            self._clear_live()
        self._live_generation = generation
        self._live_display = mode
        if resumed_values is not None:
            self._live_values = resumed_values
        elif mode is not None:
            self._live_values = (self._validated_score(0, reading.score, now),
                                 self._validated_score(1, reading.ex_score, now))
        probe = self._retry_probe
        if probe is not None and not probe.verified:
            if (probe.started is None or generation != probe.generation or now > probe.departure + RESULT_BRIDGE
                    or any(x is not None for x in self._rejoin_ceiling)
                    or sample != fresh_frame
                    or not probe.observe(sample, mode, self._live_values, reading)):
                self._retry_probe = None
        self._record_completion_live(mode, generation, sample, reading)
        self._live_observed = observed_ms if any(v is not None for v in self._live_values) else None
        self._live_sample_at = sample if self._live_observed is not None else None
        # The transport uses the process clock even when an offline replay
        # drives this state with simulated times. Only OCR renews this deadline.
        self._live_deadline = (wall_now + (sample + FRAME_TIMEOUT - now)
                               if self._live_sample_at is not None else None)
        event = None
        snapshot_only = False
        if previous != (mode, self._live_values) or new_subscription and mode is not None:
            event = self._play(now, ordered=previous[0] != mode or tuple(v is None for v in previous[1])
                               != tuple(v is None for v in self._live_values))
        elif self._live_sample_at is not None:
            # A new observation of the same values refreshes snapshot state,
            # but not the broadcast cadence or any already-issued envelope.
            event = self._play(now, snapshot_only=True)
            snapshot_only = True
        if diagnostic is not None:
            diagnostic.update(before=previous, after=(mode, self._live_values),
                              event=event, snapshot_only=snapshot_only,
                              play_id=self._play_id, session_id=self.session_id)

    def _clear_identity(self, now):
        self._reset_score_history()
        if self._active:
            self._active = False
            self._clear_live()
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
        self._last_frame_at = self._token = self._fresh_frame_at = None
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
        # Keep the existing public capture semantics. For retry evidence,
        # even a direct capture with a repeated timestamp is not a new frame.
        self._fresh_frame_at = at if fresh and (last is None or at > last) else None
        if fresh:
            self._last_frame_at = last = at
            self._token = token
        reused = not new_token and last is not None and 0 <= now - last < FRAME_TIMEOUT
        available = bool(ready and within_timeout and (fresh or reused))
        if self._live_generation is not None and self.transport.play_generation() != self._live_generation:
            self._invalid_live(now)
        if self._live_sample_at is not None and now >= self._live_sample_at + FRAME_TIMEOUT:
            self._invalid_live(now)
        probe = self._retry_probe
        if probe is not None and (not available or self.transport.play_generation() != probe.generation
                                  or not probe.verified and now > probe.departure + RESULT_BRIDGE):
            self._retry_probe = None
        completion = self._completion or (self._result.late_completion if self._result else None)
        if completion is not None and (now > completion.deadline
                                      or self.transport.play_generation() != completion.generation):
            self._completion_note = "deadline" if now > completion.deadline else "subscription_change"
            self._invalidate_completion()
        if not available:
            if self._completion or (self._result and self._result.late_completion):
                self._completion_note = "capture_unavailable"
            self._invalidate_completion()
            if self._play_gap is not None:
                self._play_gap_interrupted = True
            if self._selection is not None:
                self._set_selection(None)
            self._on_no_live_sample(now)
        if available != self.capture_ready:
            self.capture_ready = available
            self._screen()
        if self._active and now-self._last_play_publish >= HEARTBEAT:
            self._play(now)
        return fresh

    def _invalid_live(self, now):
        had_live = self._live_display is not None or self._live_observed is not None
        self._clear_live()
        if had_live and self._active:
            self._play(now, ordered=True)

    def _on_no_live_sample(self, now):
        self._invalid_live(now)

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
        # With uninterrupted capture, leave an ambiguous return unassigned
        # until the original result bridge expires or fresh score evidence
        # identifies actual gameplay. If previous values exist, even a short
        # return may show the final HUD. The original
        # departure timestamp is never renewed by these blank flashes.
        gap = self._play_gap
        return (gap is not None and not self._play_gap_interrupted
                and 0 <= now - gap[2] <= RESULT_BRIDGE
                and (now - gap[2] >= CAPTURE_GAP or any(a is not None for a in self._accepted)))

    def _start_play(self, now, *, resumed=False, preserve_score_streak=False, retry_chart=None):
        self._play_gap = self._result_gap = None
        self._play_gap_interrupted = False
        if not resumed:
            self._reset_score_history()
            self._play_number += 1
            self._play_id = f"{self.session_id}-{self._play_number}"
            self._play_music = self._candidate
            decided = self._candidate if self._candidate and self._candidate["source"] == "detect" else retry_chart
            self._completion_chart = decided
        self._completion = self._completion_live = None
        self._candidate = self._candidate_until = None
        self._active = True
        self._clear_live(preserve_score_streak=preserve_score_streak)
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
        if mode != "play":
            # A capture classified outside play cannot later become the
            # fresh start frame without a new acquisition.
            self._fresh_frame_at = None
            if self._return_observation is not None:
                self._clear_live()
            else:
                self._retry_evidence = self._resume_evidence = None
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

        # The only admissible path across an unconfirmed flash is
        # result -> init -> a new play. Do not reopen the aborted play.
        retry = None
        probe = self._retry_probe
        if probe is not None and not self._active:
            short_unread = (old == "result" and mode == "init" and self._result is not None
                            and not self._result.handled and self._result.recognized_key is None
                            and now < probe.entered + RETRY_FLASH_LIMIT)
            if not short_unread:
                if (old == "init" and mode == "play" and self._result_gap
                        and self._result_gap[1] + CAPTURE_GAP <= now < probe.departure + DETECT_HANDOFF):
                    retry = probe
                self._retry_probe = None
        self._completion_transition(old, mode, now)
        if self._active:
            self._active = False
            self._clear_live()
            self._play(now, ordered=True)
            self._play_gap = (self._play_id, self._play_music, now)
            self._play_gap_interrupted = False
        if old == "result":
            if self._result is not None:
                self._result.late_completion = None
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
            self._departure_at = self._completion_note = None
            self._play_gap = self._result_gap = self._candidate = self._candidate_until = None
        elif mode == "play":
            gap = self._play_gap
            resumed = gap is not None and old == "init" and now-gap[2] < CAPTURE_GAP
            if not (old == "init" and self._defer_play_return(now)):
                self._start_play(now, resumed=resumed)
                if (retry is not None and not resumed and self._play_music is None
                        and self._fresh_frame_at is not None and self._fresh_frame_at <= now):
                    retry.started = now
                    retry.start_sample = self._fresh_frame_at
                    self._retry_probe = retry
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
                                       bridge_until=deadline if linked else None,
                                       late_completion=self._completion if not linked and not handled else None)
            self._completion = None
            self._result_status()
        self._screen()

    @_guard
    def observe_result_identity(self, title, difficulty, score, lamp, *, exscore=None):
        # A title or score is positive evidence even if the result was
        # partially read. The default played lamp alone is not: the reader
        # returns it both on a genuine failure and on a failed lamp match.
        if self.mode == "result" and (title or score is not None or exscore is not None
                                      or (lamp is not None and _lamp(lamp) != "played")):
            self._retry_probe = None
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
        candidate = context.late_completion
        context.late_completion = None
        if candidate is not None:
            # A delayed result becomes linked only on independently recognized,
            # successful settlement. Exact chart and final values are necessary
            # but not sufficient: the bounded screen/observation evidence above
            # must also have survived. A failed/aborted chart cannot rescue ID.
            expected = candidate.values
            matched_scores = (_number(row.exscore) == expected[1]
                              and (candidate.display == "ex_score"
                                   or _number(row.score) == expected[0]))
            if (full_recognition and self.capture_ready
                    and candidate.departure + RESULT_BRIDGE < monotonic()
                    <= candidate.deadline
                    and self.transport.play_generation() == candidate.generation
                    and _identity(music) == _identity(candidate.chart)
                    and (context.recognized_key is None or context.recognized_key == (
                        row.title, row.difficulty, row.score, row.lamp))
                    and _lamp(row.lamp) in ("clear", "exc", "maxxive", "uc", "puc")
                    and (not candidate.puc or (
                        _lamp(row.lamp) == "puc" and _number(row.score) == 10_000_000
                        and context.recognized_key is not None))
                    and (not candidate.after_flash or (
                        not candidate.puc and context.recognized_key is not None))
                    and matched_scores):
                context.play_id, context.provisional = candidate.play_id, candidate.chart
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
