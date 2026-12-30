"""Diagnostic-only, operation-local movement and capture comparisons.

The comparison accepts immutable observations and independently replayed legacy
route proof. It has no input, persistence, catalog or active Route reference.
A local movement candidate is never equivalent to a capture authorization.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Mapping

from PIL import Image

from tools import select_collection_capture as cap
from tools.select_collection_jackets import evaluate_rows, observation_rows
from tools.select_collection_badge_diagnostic import expected_badge_coverage, observed_badge_diagnostic
from tools.select_propose_image import recognize_digit, right_measure


MAX_GAP = .350  # Input/capture freshness; not a universal arrival limit.
OBSERVATION_GAP = .400  # Existing general route continuity window.
OPERATION_LIMIT = 5.0
MAX_EVENT_RECORDS = 64
PROFILES = {
    "B": (.400, None),
    "C200": (.400, .200),
    "C300": (.400, .300),
    "D1000_200": (1.000, .200),
    "D1000_300": (1.000, .300),
    "D1500_200": (1.500, .200),
    "D1500_300": (1.500, .300),
}


def _at(value):
    return type(value) in (int, float) and isfinite(value)


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _json(value):
    if isinstance(value, Mapping):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_json(v) for v in value]
    return value


@dataclass(frozen=True)
class LocalEvidence:
    state: str
    reason: str = ""
    detail: Mapping = field(default_factory=dict)

    def __post_init__(self):
        if self.state not in ("source_echo", "candidate", "folder", "unknown",
                              "skip", "contradiction", "mixed", "fallback"):
            raise ValueError("unknown movement evidence state")
        object.__setattr__(self, "detail", _freeze(self.detail))

    def as_dict(self):
        return {"state": self.state, "reason": self.reason,
                "detail": _json(self.detail)}


def _local_image(detector, image, geometry):
    """Reuse the pinned detector normalization, on a fresh private instance."""
    from tools.select_collection_e import PassivePixels
    if isinstance(image, PassivePixels):
        return image.restore() if geometry == image.geometry else None
    if not isinstance(image, Image.Image) or not geometry:
        return None
    size, box, flip, angle = geometry
    if (image.size != size or flip != detector.flip_y
            or detector.rotate != "auto" and int(detector.rotate) != angle):
        return None
    # Detector.echo_pixels is the exact normalization/crop used by the
    # proven source-echo path. A separate detector holds no live cache.
    private = cap.Detector(detector.calibration, detector.rotate, detector.flip_y)
    private.last = angle
    data = private.echo_pixels(image.convert("RGB"), geometry)
    if data is None:
        return None
    left, top, right, bottom = cap.DETECTOR_EVIDENCE_BOX
    norm = Image.new("RGB", cap.SIZE)
    norm.paste(Image.frombytes("RGB", (right-left, bottom-top), data), (left, top))
    return norm if cap._ui_gate(norm) else None


def _row_layout(source, norm):
    before = observation_rows(source)
    # A retained route Point explicitly marks whether the selected row
    # survived the pre-send checks; do not recreate a dropped source row.
    if hasattr(source, "row_stable") and not source.row_stable:
        before["selected"] = None
    after = {name: cap._list_row_evidence(norm, offset, require_title=False)
             for name, offset in (("above", -174), ("selected", 0),
                                  ("below", 174), ("two_below", 348))}
    result = evaluate_rows(before, after)
    return result


def local_evidence(detector, image, source, key, up="RIGHT", down="LEFT",
                   *, full_observation=None):
    """Independent local read from one acquisition; never run full classification.

    Reads the established normalized row windows, or only the selected tab
    digits and right badge. Missing local evidence stays missing. Full folder
    recognition (when available) distinguishes a folder from transient blank.
    """
    coverage = expected_badge_coverage(detector, source, key, up, down)

    def badge_detail(measurement=None, *, reason="badge_not_observed"):
        return ({"right_badge_diagnostic": observed_badge_diagnostic(
            coverage, measurement, reason=reason)} if coverage is not None else {})

    if full_observation is not None and full_observation.kind == "folder":
        return LocalEvidence("folder", "explicit_full_folder_evidence",
                             badge_detail(reason="folder_observed"))
    norm = _local_image(detector, image, getattr(source, "geometry", None))
    if norm is None:
        return LocalEvidence("unknown", "pinned_normalization_unavailable",
                             badge_detail(reason="pinned_normalization_unavailable"))
    if key == "DOWN":
        result = _row_layout(source, norm)
        state = {"one_row": "candidate", "source_echo": "source_echo",
                 "skip_or_competing": "skip", "fallback": "fallback",
                 "unknown": "unknown"}[result.outcome]
        # Local art matches are not sufficient when an already readable
        # same-frame title independently contradicts the mapped row.
        if state == "candidate" and any(
                result.pairs[n]["text"] == "contradiction"
                for n in ("above", "expected", "below")):
            # A complete old/new title mix is only a wait cue, not a
            # positive contradiction until the mixed display is resolved.
            mixed = bool(full_observation is not None and full_observation.sig is not None
                         and source.sig.mixed_fixed_titles(full_observation.sig))
            state = "mixed" if mixed else "contradiction"
        return LocalEvidence(state, result.reason, result.as_dict())
    if key not in (up, down):
        return LocalEvidence("unknown", "unsupported_key")
    old_slot = getattr(source, "slot", None)
    if type(old_slot) is not int or not 0 <= old_slot < len(cap.SLOTS):
        return LocalEvidence("unknown", "source_slot_unavailable",
                             badge_detail(reason="source_slot_unavailable"))
    expected = old_slot + (1 if key == up else -1)
    levels = getattr(source, "levels", ())
    if not 0 <= expected < len(levels) or levels[expected] is None:
        return LocalEvidence("unknown", "expected_slot_unavailable",
                             badge_detail(reason="expected_slot_unavailable"))
    panel = norm.crop(cap.BOXES["levels"])
    badge = norm.crop(cap.BOXES["difficulty"])
    slot_name, details = cap.tab_measure(panel)
    if slot_name is None:
        # Report independently measured right components even though this
        # acquisition cannot prove a same-frame pair without a left tab.
        right = right_measure(badge, detector.calibration["right"], None, None)
        return LocalEvidence("unknown", "left_tab_unverified",
                             {"tab": details, **badge_detail(right)})
    slot = cap.SLOTS.index(slot_name)
    digits = [recognize_digit(cap.digit_crop(panel, slot_name, p),
                              detector.calibration["digits"]) for p in ("tens", "ones")]
    value = (10 * digits[0]["value"] + digits[1]["value"]
             if all(d["status"] == "recognized" for d in digits) else None)
    right = right_measure(badge, detector.calibration["right"], slot_name, value)
    detail = {"tab": details, "slot": slot, "level": value,
              "expected_slot": expected, "right_status": right["status"],
              "right_slot": right["matched_slot"], "right_level": right["matched_level"],
              **badge_detail(right)}
    if right["status"] == "conflict":
        # A tab/badge disagreement during switching is not itself a
        # positively identified different song/slot. Wait for agreement.
        return LocalEvidence("mixed", "mixed_tab_and_badge", detail)
    if right["status"] != "match" or value is None:
        return LocalEvidence("unknown", "tab_badge_pair_unverified", detail)
    if slot not in (old_slot, expected):
        return LocalEvidence("skip", "unexpected_selected_difficulty", detail)
    if levels[slot] != value:
        return LocalEvidence("contradiction", "selected_level_changed", detail)
    return LocalEvidence("candidate" if slot == expected else "source_echo",
                         "same_frame_tab_and_badge_agree", detail)


@dataclass(frozen=True)
class Proof:
    """Facts from the strict, operation-private route replay.

    capture means that replay's complete candidate selection (including
    duplicate checks) passed. It does not authorize the active collector.
    """
    candidate: bool = False
    detail_ready: bool = False
    quality_ready: bool = False
    identity_ready: bool = False
    guards_ready: bool = False
    duplicate_clear: bool = False
    stable_identity: object | None = None
    capture: bool = False
    contradiction: str | None = None
    reason: str | None = None
    stable_started_at: float | None = None
    stable_completed_at: float | None = None
    stable_frames: int | None = None
    # Supplied by an actual private Walk. Synthetic fact-only tests may
    # instead use the model window without any Walk.
    authoritative_stability: bool = False
    route_complete: bool = False

    @property
    def detailed(self):
        return (self.detail_ready and self.quality_ready and self.identity_ready
                and self.guards_ready and self.duplicate_clear
                and self.stable_identity is not None)


@dataclass(frozen=True)
class ShadowFrame:
    generation: int
    sequence: int
    at: float
    local: LocalEvidence
    detail_ready: bool = False
    quality_ready: bool = False
    identity_ready: bool = False
    guards_ready: bool = False
    duplicate_clear: bool = False
    stable_identity: object | None = None
    contradiction: str | None = None
    legacy_b_candidate: bool = False
    legacy_b_capture: bool = False
    processed_at: float | None = None
    gap_verified: bool = True
    proofs: Mapping[str, Proof | bool] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.local, LocalEvidence):
            raise TypeError("expected LocalEvidence")
        if any(k not in PROFILES or type(v) not in (Proof, bool)
               for k, v in self.proofs.items()):
            raise TypeError("invalid independent replay proof")
        object.__setattr__(self, "proofs", MappingProxyType(dict(self.proofs)))

    def proof(self, profile):
        proof = self.proofs.get(profile)
        if isinstance(proof, Proof):
            return proof
        if profile == "B":
            return Proof(candidate=self.legacy_b_candidate,
                         capture=self.legacy_b_capture and proof is not False)
        return Proof(candidate=False, detail_ready=self.detail_ready,
                     quality_ready=self.quality_ready,
                     identity_ready=self.identity_ready,
                     guards_ready=self.guards_ready,
                     duplicate_clear=self.duplicate_clear,
                     stable_identity=self.stable_identity, capture=proof is True)


class _Profile:
    def __init__(self, limit, settle):
        self.limit, self.settle = limit, settle
        self.candidate_at = self.detailed_at = self.stable_start = None
        self.stable_complete = self.capture_at = None
        self.first_failure = None
        self.last_reason = "no_observation"
        self._stable_identity = None
        self.stable_frames = 0
        self.route_complete = False

    def fail(self, reason, at, sequence=None):
        if self.first_failure is None:
            self.first_failure = {"reason": reason, "at": at, "sequence": sequence}
        self.last_reason = self.first_failure["reason"]

    def reset_stability(self):
        self.stable_start = self.stable_complete = None
        self._stable_identity = None
        self.stable_frames = 0

    def as_dict(self, *, observed_until, passive, deadline, reason):
        status = ("stopped" if self.first_failure is not None
                  else "observation_only" if passive
                  else "capture_possible" if self.capture_at is not None
                  else "hold" if self.candidate_at is not None
                  else "undetected" if (deadline is not None and observed_until is not None
                                       and observed_until >= deadline)
                  else "observation_unavailable")
        final_reason = (self.last_reason if status != "observation_unavailable"
                        else reason or "observed_stream_ended")
        return dict(status=status, arrival_deadline=deadline, candidate_at=self.candidate_at,
                    detail_ready_at=self.detailed_at, stable_start_at=self.stable_start,
                    stable_complete_at=self.stable_complete,
                    provisional_capture_at=self.capture_at,
                    capture_possible_at=self.capture_at if self.first_failure is None else None,
                    stable_frames=self.stable_frames, first_failure=self.first_failure,
                    reason=final_reason)


class ShadowComparison:
    """One operation, observed at fixed timestamps; no save/send/stop effects."""
    def __init__(self, key, generation, pre_sequence, t_pre, t_up, *,
                 passive=False, min_frames=3, passive_start=None):
        if min_frames < 3:
            raise ValueError("minimum frame count must remain at least three")
        self.key, self.generation = key, generation
        self.pre_sequence, self.t_pre, self.t_up = pre_sequence, t_pre, t_up
        self.passive, self.min_frames = passive, min_frames
        self.passive_start = passive_start if passive_start is not None else t_pre
        self.profiles = {name: _Profile(*values) for name, values in PROFILES.items()}
        self.last_sequence, self.last_at = pre_sequence, t_pre
        self.first_local_change = None
        self.first_local_change_record = self.first_local_failure = None
        self.first_failure = None
        self.frames = self.cached = self.before_release = 0
        self.local_counts = {}
        self.events = []
        self.omitted_events = 0
        self.max_gap = self.max_age = 0.0
        self._origin = self.passive_start if passive else t_up
        self._valid = (_at(t_pre) and type(pre_sequence) is int and
                       (_at(self._origin) and self._origin >= t_pre)
                       and (passive or _at(t_up)))
        if not self._valid:
            self._fail("release_or_time_unverified", t_pre if _at(t_pre) else None)

    def _fail(self, reason, at, sequence=None):
        if self.first_failure is None:
            self.first_failure = {"reason": reason, "at": at, "sequence": sequence}
        for state in self.profiles.values():
            state.fail(reason, at, sequence)

    def _local_fail(self, reason, at, sequence):
        # New local/quality evidence is diagnostic logic for C/D, never a
        # replacement for the unchanged rules replayed by B.
        if self.first_local_failure is None:
            self.first_local_failure = {"reason": reason, "at": at, "sequence": sequence}
        for name, trial in self.profiles.items():
            if name != "B":
                trial.fail(reason, at, sequence)

    def observe(self, frame: ShadowFrame, *, split_proof=None):
        if not self._valid:
            return
        if (frame.generation != self.generation or type(frame.sequence) is not int
                or not _at(frame.at)):
            self._fail("acquisition_identity_unverified", frame.at if _at(frame.at) else None,
                       frame.sequence if type(frame.sequence) is int else None)
            return
        if frame.sequence == self.last_sequence and frame.at == self.last_at:
            self.cached += 1
            return
        if frame.sequence <= self.last_sequence or frame.at <= self.last_at:
            self._fail("acquisition_identity_regressed", frame.at, frame.sequence)
            return
        gap = frame.at - self.last_at
        # Bound the same monotonic timeline without rounding durations to ms.
        if not frame.gap_verified:
            self._fail("acquisition_continuity_unverified", frame.at, frame.sequence)
        elif frame.at > self.last_at + OBSERVATION_GAP:
            # B is the same-route comparison: its own replay decides the
            # applicable route-specific interval. C/D must not treat a
            # newly extended arrival deadline as continuity evidence.
            for name, trial in self.profiles.items():
                if name != "B":
                    trial.fail("acquisition_continuity_unverified", frame.at, frame.sequence)
        self.max_gap = max(self.max_gap, gap)
        self.last_sequence, self.last_at = frame.sequence, frame.at
        if frame.at <= self._origin:
            self.before_release += 1
            return
        if frame.at > self._origin + OPERATION_LIMIT:
            self._fail("operation_limit_exceeded", frame.at, frame.sequence)
            return
        self.frames += 1
        state = frame.local.state
        self.local_counts[state] = self.local_counts.get(state, 0) + 1
        if state in ("candidate", "skip", "contradiction", "folder") and self.first_local_change is None:
            self.first_local_change = frame.at
            self.first_local_change_record = {"sequence": frame.sequence, "at": frame.at, "state": state}
        if frame.contradiction:
            self._local_fail(frame.contradiction, frame.at, frame.sequence)
        if state in ("skip", "contradiction"):
            self._local_fail(frame.local.reason or state, frame.at, frame.sequence)
        if state == "folder":
            self._local_fail("folder_boundary_observed", frame.at, frame.sequence)
        age = frame.processed_at if frame.processed_at is not None else frame.at
        # Fixed-sized numerical timeline; pair images and sender identity
        # are deliberately not retained by the comparison core.
        if len(self.events) < MAX_EVENT_RECORDS:
            self.events.append(dict(sequence=frame.sequence, at=frame.at,
                                    processed_at=age if _at(age) else None,
                                    local_state=state, local_reason=frame.local.reason))
        else:
            self.omitted_events += 1
        if not _at(age) or age < frame.at:
            self._fail("processing_time_unverified", frame.at, frame.sequence)
        else:
            self.max_age = max(self.max_age, age-frame.at)
        fresh = (_at(age) and frame.at <= age <= frame.at + MAX_GAP
                 and age <= self._origin + OPERATION_LIMIT)
        for name, trial in self.profiles.items():
            if trial.first_failure is not None:
                continue
            proof = (split_proof(name, fresh) if name != "B" and split_proof is not None
                     else frame.proof(name))
            if proof.contradiction:
                trial.fail(proof.contradiction, frame.at, frame.sequence)
                continue
            within = self.passive or frame.at <= self._origin + trial.limit
            if name == "B":
                # Same-rule replay only; no local detector can mint B evidence.
                candidate = proof.candidate
            else:
                # Common art fallback requires actual complete strict proof;
                # absent/ambiguous local observations cannot combine across frames.
                candidate = (state == "candidate"
                             or (state == "fallback" and proof.candidate))
            if candidate and within and trial.candidate_at is None:
                trial.candidate_at = frame.at
            if self.passive:
                trial.last_reason = "passive_has_no_input_time_or_capture_permission"
                continue
            if name == "B":
                # The unchanged rule can return a capture even when its
                # early verified arrival classification failed (e.g. old
                # adjacent-matched fallback). Do not conflate those metrics.
                if proof.detail_ready and trial.detailed_at is None:
                    trial.detailed_at = frame.at
                if trial.capture_at is None:
                    if (_at(proof.stable_started_at)
                            and self._origin <= proof.stable_started_at <= frame.at):
                        trial.stable_start = proof.stable_started_at
                    if (_at(proof.stable_completed_at) and _at(trial.stable_start)
                            and trial.stable_start <= proof.stable_completed_at <= frame.at):
                        trial.stable_complete = proof.stable_completed_at
                    if type(proof.stable_frames) is int and proof.stable_frames >= 0:
                        trial.stable_frames = proof.stable_frames
                    if fresh and proof.capture:
                        trial.capture_at = frame.at
                trial.last_reason = ("strict_route_capture" if trial.capture_at is not None
                                     else proof.reason or "strict_route_unconfirmed")
                continue
            if trial.candidate_at is None:
                trial.last_reason = "arrival_deadline_exceeded" if not within else "movement_unconfirmed"
                continue
            if proof.authoritative_stability:
                # The actual replay uses a single, gated strict Walk window.
                # Project its measurements; never run a competing timer or
                # accept a stale would-save proof on a subsequent frame.
                if trial.route_complete:
                    continue
                if proof.detailed and state in ("candidate", "fallback") and trial.detailed_at is None:
                    trial.detailed_at = frame.at
                trial.stable_start = proof.stable_started_at
                trial.stable_complete = proof.stable_completed_at
                trial.stable_frames = proof.stable_frames or 0
                if proof.capture or proof.route_complete:
                    if (not fresh or not proof.detailed or state not in ("candidate", "fallback")
                            or not _at(trial.stable_start) or not _at(trial.stable_complete)
                            or not trial.candidate_at <= trial.stable_start <= trial.stable_complete <= frame.at
                            or trial.stable_frames < self.min_frames):
                        trial.fail("comparison_replay_stability_inconsistent", frame.at, frame.sequence)
                        continue
                    trial.route_complete = True
                    if proof.capture:
                        trial.capture_at = frame.at
                trial.last_reason = ("strict_route_capture" if trial.capture_at is not None
                                     else proof.reason or "settling_or_strict_route_unverified")
                continue
            # Synthetic supplied facts exercise the abstract comparison gate;
            # they have no private Walk or persistence/route transitions.
            if trial.capture_at is not None:
                # The opportunity and its actual stable interval are
                # historical evidence. A later replay-complete sentinel
                # must not erase them. Negative checks above still latch.
                continue
            if state == "mixed":
                trial.reset_stability()
                trial.last_reason = "mixed_layout_wait"
                continue
            if not proof.detailed or state not in ("candidate", "fallback"):
                trial.reset_stability()
                trial.last_reason = proof.reason or "detail_quality_identity_or_guard_unverified"
                continue
            if trial.detailed_at is None:
                trial.detailed_at = frame.at
            if trial.stable_start is None or trial._stable_identity != proof.stable_identity:
                trial.stable_start = frame.at
                trial.stable_complete = None
                trial._stable_identity = proof.stable_identity
                trial.stable_frames = 1
            else:
                trial.stable_frames += 1
            if (trial.stable_frames >= self.min_frames and
                    frame.at >= trial.stable_start + trial.settle):
                if trial.stable_complete is None:
                    trial.stable_complete = frame.at
                if fresh and proof.capture and trial.capture_at is None:
                    trial.capture_at = frame.at
            trial.last_reason = ("strict_route_capture" if trial.capture_at is not None
                                 else proof.reason or "settling_or_strict_route_unverified")

    def finish(self, *, observed_until=None, actual=None, stop_reason=None):
        # A wall-clock stop time does not prove an intervening acquisition.
        # Count observation extent from the last actually observed frame.
        end = self.last_at if _at(self.last_at) else None
        stop_at = observed_until if _at(observed_until) else end
        return dict(key=self.key, generation=self.generation, pre_sequence=self.pre_sequence,
                    t_pre=self.t_pre if _at(self.t_pre) else None,
                    t_up=self.t_up if not self.passive and _at(self.t_up) else None,
                    passive=self.passive, observed_until=end, stopped_at=stop_at,
                    observation_count=self.frames,
                    cached_count=self.cached, before_release_count=self.before_release,
                    first_local_change_at=self.first_local_change,
                    first_local_change=self.first_local_change_record,
                    first_local_failure=self.first_local_failure,
                    first_failure=self.first_failure,
                    local_counts=dict(self.local_counts), events=list(self.events),
                    omitted_events=self.omitted_events, max_gap_ms=self.max_gap*1000,
                    max_age_ms=self.max_age*1000,
                    profiles={"A": dict(actual or {}),
                              **{name: state.as_dict(observed_until=end, passive=self.passive,
                                  deadline=self._origin + state.limit if self._valid and not self.passive else None,
                                  reason=stop_reason) for name, state in self.profiles.items()}})


@dataclass(frozen=True)
class EvidenceCheck:
    contradiction: str | None = None
    mixed: bool = False
    quality_pending: bool = False


class EvidenceTracker:
    """Extra rejection-only evidence. No positive complete-guard authorization."""
    def __init__(self, source, key, *, source_observation=None, up="RIGHT", source_panes=None):
        self.source, self.key, self.up = source, key, up
        self.source_observation = source_observation
        self.source_panes = source_panes
        self.first = self.previous = None
        self.last_target_at = None
        self.quality_pending = False
        self.first_failure = None

    def observe(self, observation, *, sequence, at, local):
        from tools.select_collection_quality import center, detail_refinement
        from tools.select_collection_start import departed_glow_state

        def fail(reason):
            if self.first_failure is None:
                self.first_failure = {"reason": reason, "sequence": sequence, "at": at}
            return EvidenceCheck(self.first_failure["reason"])
        if self.first_failure is not None:
            return EvidenceCheck(self.first_failure["reason"])
        if local.state in ("skip", "contradiction"):
            return fail(local.reason or local.state)
        if observation is None or observation.kind != "song" or observation.sig is None:
            # Unknown intermediate frames cannot silently restore a pending
            # exceptional reset. Other routes rely on the strict replay.
            if self.quality_pending and self.first is not None:
                return fail("pending_reset_observation_unverified")
            return EvidenceCheck()
        if observation.geometry != self.source.geometry:
            return fail("destination_geometry_changed")
        if self.key == "DOWN":
            mixed = bool(self.source.sig.mixed_fixed_titles(observation.sig, source_panes=self.source_panes))
            return EvidenceCheck(mixed=mixed)
        expected = self.source.slot + (1 if self.key == self.up else -1)
        if observation.slot == self.source.slot:
            if self.first is not None:
                return fail("source_slot_returned_after_destination")
            return EvidenceCheck()
        if observation.slot != expected:
            return fail("unexpected_difficulty")
        if tuple(observation.levels or ()) != tuple(self.source.levels):
            return fail("destination_level_changed")
        if self.first is None:
            self.first = self.previous = observation
            self.last_target_at = at
            self.quality_pending = bool(self.source_observation is not None and
                                        detail_refinement(center(observation), center(self.source_observation)))
            return EvidenceCheck(quality_pending=self.quality_pending)
        if self.quality_pending:
            if at > self.last_target_at + MAX_GAP:
                return fail("pending_reset_continuity_lost")
            for ref in (self.first, self.previous):
                if departed_glow_state(ref, observation, self.source.slot) == "unverified":
                    return fail("pending_reset_glow_unverified")
            # This tracker never grants refinement; only cease the veto-only
            # pending condition once the exact established source art returns.
            a, b = center(observation), center(self.source_observation)
            if a is not None and b is not None and a.size == b.size and a.tobytes() == b.tobytes():
                self.quality_pending = False
        self.previous, self.last_target_at = observation, at
        return EvidenceCheck(quality_pending=self.quality_pending)
