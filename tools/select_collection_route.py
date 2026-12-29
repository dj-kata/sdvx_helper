"""Explicit one-arrow collection routes; no game/network imports in the controller.

The caller supplies observations from distinct monotonic acquisitions, a
durable-save callback, and a key sink.  Only an explicitly armed Windows
adapter can inject real arrows.  Unknown or stale observations never authorize
another key.  No operation retries or automatic restart are performed.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from math import isfinite
import os
from pathlib import Path
import time

SLOTS = ("nov", "adv", "exh", "APPEND")
ARROWS = {"DOWN": 0x50, "LEFT": 0x4B, "RIGHT": 0x4D}
HOLD_MS = {key: 12 for key in ARROWS}


class Halt(RuntimeError):
    """A stopped traversal; manual inspection/repositioning is required."""


def guard(condition, reason):
    if not condition:
        raise Halt(reason)


def _tracking_identity(tracking):
    return getattr(tracking, "identity", None)


def _tracking_continuous(tracking):
    return _tracking_identity(tracking) is not None and bool(getattr(tracking, "continuous", False))


def _tracking_ready(tracking):
    return _tracking_continuous(tracking) and bool(getattr(tracking, "ready", False))


def _same_selection_geometry(a, b):
    return (a.kind == b.kind == "song" and a.geometry == b.geometry
            and a.slot == b.slot and tuple(a.levels) == tuple(b.levels))


def _nontext_support(a, b):
    check = getattr(a, "nontext_matches", None)
    return bool(check and check(b))


@dataclass(frozen=True)
class Point:
    """Lightweight retained selection; no full-resolution PNGs in route history."""

    geometry: tuple
    sig: object
    slot: int
    levels: tuple
    adjacent_below: object | None = None
    variant_anchor: bool = False
    adjacent_above: object | None = None
    adjacent_two_below: object | None = None
    row_stable: bool = False
    tracking_identity: object | None = None
    # Separate operation-scoped stationary proof; never a ready marquee ID.
    static_arrival_identity: object | None = None
    static_arrival_rows: tuple = ()

    @classmethod
    def from_observation(cls, ob, variant_anchor=False):
        return cls(ob.geometry, ob.sig, ob.slot, tuple(ob.levels),
                   getattr(ob, "adjacent_below", None), variant_anchor,
                   getattr(ob, "adjacent_above", None),
                   getattr(ob, "adjacent_two_below", None))

    @property
    def name(self):
        return SLOTS[self.slot]

    def tracks(self, ob, tracking, *, checkpoint=False):
        return (self.tracking_identity is not None
                and (_tracking_continuous(tracking) if checkpoint else _tracking_ready(tracking))
                and self.tracking_identity == _tracking_identity(tracking)
                and ob.kind == "song" and self.geometry == ob.geometry
                and self.slot == ob.slot and self.levels == tuple(ob.levels)
                and _nontext_support(self.sig, ob.sig))

    def unchanged(self, ob, variant_policy=None, *, tracking=None):
        # A committed track must still be fresh and proven through this very
        # observation; ordinary similarity cannot substitute after loss.
        if self.tracking_identity is not None:
            if not self.tracks(ob, tracking):
                return False
            if not self.variant_anchor:
                return True
        same = (ob.kind == "song" and self.geometry == ob.geometry
                and self.slot == ob.slot and self.levels == tuple(ob.levels)
                and self.sig.same(ob.sig, settling=True))
        if not same or not self.variant_anchor:
            return same
        # Settling similarity alone allows marquee motion and small changes
        # of the artwork. An approved anchor must remain independently
        # recognizable at every gate where it is used to permit input.
        return (bool(variant_policy and variant_policy.establishes(ob))
                and not _text_motion(self.sig, ob.sig)
                and not bool(getattr(tracking, "moving", False)))

    def require_unchanged(self, ob, variant_policy, context, *, tracking=None):
        if self.unchanged(ob, variant_policy, tracking=tracking):
            return
        # Keep the established generic stop message and add the reason from
        # the same approval comparator. No crop contents or private paths.
        if self.variant_anchor:
            assess = getattr(variant_policy, "assess", None)
            if assess is not None:
                evidence = assess(ob)
                if not evidence.approved:
                    raise Halt(context + "; " + evidence.reason)
            if ob.kind == "song" and ob.sig is not None:
                moving = _text_motion(self.sig, ob.sig)
                if moving:
                    raise Halt(context + "; observed title motion: " + ", ".join(sorted(moving)))
        raise Halt(context)

    def optional_down_evidence(self):
        optional = getattr(self.adjacent_below, "optional_source", None)
        return bool(optional and optional(self.sig))

    def down_evidence_unchanged(self, ob, *, tracking=None, checkpoint=False):
        """If a neighboring-row witness was retained, it must still hold."""
        check = getattr(self.adjacent_below, "source_matches", None)
        if check is None:
            return True
        if self.tracks(ob, tracking, checkpoint=checkpoint) and not self.variant_anchor:
            art = getattr(getattr(self.sig, "row", None), "same_art", None)
            check_row = getattr(self.adjacent_below, "same_position", None)
            return bool(art and art(getattr(ob.sig, "row", None)) and check_row
                        and check_row(getattr(ob, "adjacent_below", None)))
        return check(self.sig, ob.sig, getattr(ob, "adjacent_below", None))


def _text_motion(a, b):
    motion = getattr(a, "text_motion", None)
    return set(motion(b)) if motion is not None else set()


@dataclass
class _ArrowWitness:
    """One operation's final validated pre-key and first eligible post-key evidence.

    No capture files, synthesized title masks, or reused tracker identity.
    The initial post-key observation is corroborated later by its own ready
    three-pane track, not by the previous selection's track ID.
    """
    key: str
    source: Point
    generation: object
    sequence: int
    at: float
    first: Point | None = None
    # Diagnostic replay only: do not alter acquisition/source clocks.
    comparison_arrival_origin: float | None = None
    comparison_arrival_window: float = .40
    identity: object | None = None
    arrived: bool = False
    valid: bool = True
    horizontal: bool = False
    horizontal_rows: tuple = ()
    rows: dict | None = None
    # Negative evidence only. Never use this to establish a tracking link.
    conflict: int | None = None
    skip: dict | None = None
    latest: tuple | None = None
    link_reason: str = "awaiting_destination"
    decision: dict | None = None
    settled_at: float | None = None
    static_reference: object | None = None
    static_failure: str | None = None
    static_reference_time: tuple | None = None
    static_failure_detail: dict | None = None
    horizontal_intervals: object | None = None
    source_panes: object | None = None
    passive_panes: object | None = None
    pane_comparison: object | None = None
    static_frames: int = 0
    # The first arrival remains immutable. A separately proved refinement
    # can replace only the *saving* reference within this arrow, once.
    quality_source: object | None = None
    quality_reference: object | None = None
    quality_previous: object | None = None
    quality_previous_time: tuple | None = None
    quality_fading_slot: int | None = None
    quality_fade_seen: bool = False
    reset_source_continuous: bool = True
    reset_source_observation: object | None = None
    reset_quality_support: bool = False
    reset_quality_fade_seen: bool = False
    # First loss of the exceptional reset proof is sticky for this arrow.
    reset_quality_revocation: dict | None = None
    quality_checks: dict = field(default_factory=dict)
    quality_arrival_checks: dict = field(default_factory=dict)
    quality_point: Point | None = None
    quality_state: str = "not_evaluated"
    quality_reason: str | None = None
    quality_arrival_time: tuple | None = None
    quality_refined_time: tuple | None = None
    endpoint_source: Point | None = None
    endpoint_source_time: tuple | None = None
    confirmed_time: tuple | None = None
    passive_state: str | None = None
    down_token: tuple | None = None
    down_status: str | None = None
    jackets: object | None = None
    jacket_continuous: bool = False
    jacket_first_sequence: int | None = None
    # First observed but uncorroborated departure from a retained distinct
    # list. This is diagnostic/negative evidence, not an arrival or tracker.
    down_provisional: dict | None = None
    # A one-row layout supplies row correspondence, not chart identity.
    # Retain just the last row sample for veto-only phase ambiguity. A gap,
    # loss of that layout, or nonmatching text breaks the chain.
    down_phase_at: float | None = None
    down_phase_rows: dict | None = None
    down_phase_uncertain: dict | None = None
    down_phase_direction: dict | None = None
    # Mask evidence is transient, role-local, and tied to exact endpoint
    # observations in the uninterrupted mapped row history.
    down_phase_edges: dict | None = None
    # Source-anchored signed travel is only a negative comparison locator.
    # Once a mapped role has been observed, losing its history cannot make
    # a later local motion chain a new source-based one for this operation.
    down_phase_travel: dict | None = None
    down_phase_seen: set = field(default_factory=set)
    # A measured, internally inconsistent interval is negative evidence
    # for this mapped role for the entire arrow. It survives a gap, pinned
    # repetition or a later coherent interval, unlike positive phase history.
    # Only a new operation can discard it.
    down_phase_breaks: dict = field(default_factory=dict)

    def arrival_expired(self, at):
        # The real route never supplies a comparison origin.
        origin = self.at if self.comparison_arrival_origin is None else self.comparison_arrival_origin
        return at-origin > self.comparison_arrival_window

    def revoke_reset_quality(self, reason, sequence, at, *, failed=()):
        """Latch the earliest unproved frame; never reuse it as a fade origin."""
        if self.reset_quality_revocation is None:
            self.reset_quality_revocation = dict(
                reason=reason, observed=dict(sequence=sequence, at=at),
                previous_accepted=self.quality_previous_time, failed=list(failed))
        self.reset_quality_support = False
        self.quality_state = "rejected"
        self.quality_reason = self.reset_quality_revocation["reason"]

    def record_static_failure(self, reason, ob, sequence, at):
        """Retain the actual first failed stationary comparison, not a later rejection."""
        if reason is None or self.static_failure is not None:
            return
        from tools.select_collection_movement import _changes

        def frame(seq, timestamp):
            return dict(sequence=seq, at=timestamp,
                        ms=round((timestamp-self.at)*1000))

        self.static_failure = reason
        self.static_failure_detail = dict(
            reason=reason, reference=frame(*self.static_reference_time),
            observed=frame(sequence, at),
            changes=_changes(self.static_reference.parts, ob.parts))

@dataclass(frozen=True)
class Confirmed:
    """Last *durably* saved or confirmed duplicate chart (never a folder)."""

    song_number: int
    slot: int
    levels: tuple
    status: str
    path: Path | None = None
    sequence: int | None = None
    at: float | None = None

    @property
    def name(self):
        return SLOTS[self.slot]


class Route:
    """Pure route decisions from already-stabilized observations.

    A caller must save each indicated chart before actuating the returned key.
    Backtracking visits are checked against the earlier observations but are
    never saved. The next selection cannot authorize a second key until its
    expected transition has been observed. Count includes the starting song.
    """

    def __init__(self, mode, count=2, reverse=False, *, variant_policy=None):
        guard(mode in ("down", "all") and type(count) is int and 1 <= count <= 1000,
              "unsupported mode/count (1–1000)")
        self.mode, self.limit = mode, count
        self.variant_policy = variant_policy if mode == "all" else None
        if mode == "all" and self.variant_policy is None:
            # Opt-in path for offline callers/untouched private fixture tests.
            # UI passes its once-loaded, protected policy explicitly.
            private_config = os.environ.get("SDVX_COLLECTION_VARIANTS")
            if private_config:
                from tools.select_collection_variants import load_policy
                self.variant_policy = load_policy(private_config)
        self.variant_authorized = False
        self.up, self.back = ("LEFT", "RIGHT") if reverse else ("RIGHT", "LEFT")
        self.starts = []
        self.visited = {}
        self.waiting = None
        self.last = None
        self.finished_reason = None
        self.adjacency_unverified = False
        self.adjacency_outcome = "not_applicable"
        self.adjacency_detail = {}
        self._used_tracking_identities = []
        self._arrow_witness = None
        self._lineage_complete = False
        self._arrival_conflict = False
        self.last_checked_frame = None

    def _point(self, ob):
        guard(ob.kind == "song" and ob.geometry is not None and ob.sig is not None
              and type(ob.slot) is int and 0 <= ob.slot < 4
              and ob.levels is not None and len(ob.levels) == 4,
              "selection not established")
        levels = tuple(ob.levels)
        guard(all(type(v) is int and 1 <= v <= 20 for v in levels[:3])
              and (levels[3] is None or type(levels[3]) is int and 1 <= levels[3] <= 20)
              and levels[ob.slot] is not None,
              "available charts/selected difficulty not established")
        return Point.from_observation(
            ob, bool(self.variant_policy and self.variant_policy.establishes(ob)))

    def _crossing_anchors(self, point, action):
        # The already confirmed NOV/EXH and the immediately preceding
        # selection are necessary even to wait for a stationary reference.
        # This does not authorize the new observation.
        if not self.variant_policy or self.last is None or not self.last.variant_anchor:
            return False
        if (self.last.slot, point.slot, action) not in (
            (2, 3, self.up), (3, 2, self.back),
        ):
            return False
        nov, exh = self.visited.get(0), self.visited.get(2)
        return (nov is not None and exh is not None and nov.variant_anchor and exh.variant_anchor
                and nov.geometry == exh.geometry == point.geometry
                and nov.levels == exh.levels == point.levels)

    def _authorize_crossing(self, point, action):
        return point.variant_anchor and self._crossing_anchors(point, action)

    def _variant_reason(self, ob):
        if not self.variant_policy:
            return "local variant approval disabled"
        missing = [SLOTS[i] for i in (0, 2) if not (
            self.visited.get(i) and self.visited[i].variant_anchor)]
        if missing:
            return "earlier reference not established: " + ", ".join(missing)
        if not self.last.variant_anchor:
            return "previous reference not established"
        assess = getattr(self.variant_policy, "assess", None)
        return (assess(ob).reason if assess is not None
                else "current reference not established")

    def invalidate_down_evidence(self):
        # Once a candidate loses continuity it must not be revived by a
        # later matching frame. The ordinary two-title rule is unaffected.
        self.last = replace(self.last, adjacent_below=None, adjacent_two_below=None)
        self._last_titles_stationary = False

    def retain_down_row_witnesses(self, ob, *, tracking=None, checkpoint=False):
        """Irreversibly drop optional row evidence if a later source frame disagrees."""
        if self.last.row_stable:
            row = getattr(self.last.sig, "row", None)
            tracked = self.last.tracks(ob, tracking, checkpoint=checkpoint) and not self.last.variant_anchor
            check = getattr(row, "same_art" if tracked else "same_position", None)
            if check is None or not check(getattr(ob.sig, "row", None)):
                self.last = replace(self.last, row_stable=False)
        check = getattr(self.last.adjacent_two_below, "same_position", None)
        if check is not None and not check(getattr(ob, "adjacent_two_below", None)):
            self.last = replace(self.last, adjacent_two_below=None)

    def require_down_evidence(self, ob, reason, *, tracking=None, checkpoint=False):
        self.retain_down_row_witnesses(ob, tracking=tracking, checkpoint=checkpoint)
        if self.last.down_evidence_unchanged(ob, tracking=tracking, checkpoint=checkpoint):
            return
        if not self.last.optional_down_evidence():
            raise Halt(reason)
        # The destination is not known yet. A lost optional witness must
        # not be used for the clipped-title fallback, but does not block
        # the one otherwise-authorized ordinary DOWN from a short title.
        self.invalidate_down_evidence()

    @staticmethod
    def _compare_row(a, b, *, tracked=False):
        from tools.select_collection_capture import RowEvidence
        if isinstance(a, RowEvidence):
            # Generic route checks have no role-local phase history.
            return a.compare_row(b, tracked=tracked, phase_candidate=False)
        compare = getattr(a, "compare_row", None)
        return compare(b, tracked=tracked) if compare is not None else "unverified"

    def horizontal_neighbor_conflict(self, witness, ob):
        """A readable non-source slot may contradict a retained source row.

        This is veto-only: missing evidence is not a contradiction, and no
        new source row is learned here. The operation's original witness is
        also used by comparison replay after its private Walk completes.
        """
        if (witness.key == "DOWN" or ob.kind != "song" or ob.sig is None
                or ob.slot == witness.source.slot):
            return None
        for name in ("adjacent_above", "adjacent_below"):
            if self._compare_row(getattr(witness.source, name),
                                 getattr(ob, name, None)) == "contradiction":
                return name
        return None

    def before_arrow(self, key, ob, *, generation, sequence, at, temporal=True):
        """Store the final validated observation from the real key adapter.

        The driver calls this after *all* pre-send checks and immediately
        before its sole tap. Never mint a newly observed optional row at the
        end: it must have survived the source stability/pending-key checks.
        """
        old = self.last
        guard(old is not None and self.waiting == key and ob.kind == "song"
              and old.geometry == ob.geometry and old.slot == ob.slot
              and old.levels == tuple(ob.levels), "key witness selection changed")
        def retained(name):
            previous, current = getattr(old,name,None), getattr(ob,name,None)
            check = getattr(previous,"same_position",None)
            return current if check and check(current) else None
        selected = getattr(old.sig,"row",None)
        art = getattr(selected,"same_art",None)
        source = replace(Point.from_observation(ob, old.variant_anchor),
                         adjacent_above=retained("adjacent_above"),
                         adjacent_below=retained("adjacent_below"),
                         adjacent_two_below=retained("adjacent_two_below"),
                         row_stable=bool(old.row_stable and art and art(getattr(ob.sig,"row",None))),
                         tracking_identity=old.tracking_identity)
        self._arrow_witness = _ArrowWitness(key,source,generation,sequence,at,
                                            valid=bool(temporal),
                                            endpoint_source=old,
                                            endpoint_source_time=self.last_checked_frame)
        if key != "DOWN" and not old.variant_anchor and ob.parts is not None:
            from tools.select_collection_quality import center
            self._arrow_witness.quality_source = center(ob)
            # Same-slot actual raw observations protect the exceptional
            # reset path. Ordinary horizontal recognition is unchanged.
            if source.tracking_identity is not None:
                self._arrow_witness.reset_source_observation = ob

    def break_horizontal_echo_history(self):
        w = self._arrow_witness
        if w is not None:
            w.reset_source_continuous = False
            if w.horizontal_intervals is not None:
                w.horizontal_intervals.break_echo_history()
                w.horizontal_intervals.invalidate_reset()

    def arrival_fresh(self, *, generation, sequence, at, after):
        """Verify a post-completion token without consuming a cached probe."""
        w = self._arrow_witness
        if w is None:
            return False
        valid = generation == w.generation and type(sequence) is int and isfinite(at)
        if not valid:
            self.break_horizontal_echo_history()
        guard(valid, "arrival source/generation changed")
        if sequence == w.sequence:
            # A pre-key replay is not a consecutive post-key sample.
            self.break_horizontal_echo_history()
            guard(at == w.at,"cached pre-key acquisition identity changed")
            return False
        valid = sequence > w.sequence and at > w.at
        if not valid:
            self.break_horizontal_echo_history()
        guard(valid,"arrival acquisition identity/time regressed")
        # A sender can publish during key-down/hold/release. Those samples
        # are not post-completion evidence, even if still fresh when read.
        if at <= after:
            self.break_horizontal_echo_history()
            return False
        return True

    def _down_rows(self, source, current, above, below=None, *, tracked, phase_details=None):
        selected = getattr(source.sig, "row", None) if source.row_stable else None
        def compare(name, a, b, *, tracked=False):
            from tools.select_collection_capture import RowEvidence
            if isinstance(a, RowEvidence):
                details = {} if phase_details is not None else None
                # The pair alone cannot relax a complete-title conflict.
                # Only the fresh operation-scoped classifier can assess
                # candidate phases in these three mapped row roles.
                candidate = (phase_details is not None
                             and name in ("expected", "above", "below"))
                result = a.compare_row(b, tracked=tracked, details=details,
                                       phase_candidate=candidate)
                if candidate and details.get("phase_ambiguity"):
                    phase_details.add(name)
                return result
            return self._compare_row(a, b, tracked=tracked)
        return {
            "expected": compare("expected", source.adjacent_below, current, tracked=tracked),
            "above": compare("above", selected, above, tracked=tracked),
            "two_below": compare("two_below", source.adjacent_two_below, current, tracked=tracked),
            "skip_above": compare("skip_above", source.adjacent_below, above),
            "below": compare("below", source.adjacent_two_below, below),
        }

    def _clear_down_phase(self, w):
        w.down_phase_rows = w.down_phase_at = w.down_phase_uncertain = w.down_phase_direction = None
        w.down_phase_edges = w.down_phase_travel = None

    def _down_phase_veto(self, w, rows, j, current, above, below, *, sequence, at, phase_candidates):
        """Treat a partial same-art title overlap as a hypothesis, not a permit.

        A fixed unrelated title can share a word at an edge. Restore the
        original contradiction by default. An independently matched one-row
        layout and fresh, role-local observed movement may retain ambiguity
        only when the successive phases corroborate one another. This cannot
        mint positive text evidence, clear a prior veto, or change the
        displacement classification or its original deadline.
        """
        previous_rows, previous_at = w.down_phase_rows, w.down_phase_at
        previous_uncertain = w.down_phase_uncertain or {}
        previous_direction = w.down_phase_direction or {}
        previous_edges = w.down_phase_edges or {}
        previous_travel = w.down_phase_travel or {}
        self._clear_down_phase(w)
        for name in phase_candidates:
            rows[name] = j.pairs[name]["text"] = "contradiction"
            j.pairs[name]["phase_candidate"] = True
        if j.outcome != "one_row" or w.skip is not None or w.conflict is not None:
            return
        pairs = {
            "expected": (w.source.adjacent_below, current),
            "above": (getattr(w.source.sig, "row", None) if w.source.row_stable else None, above),
            "below": (w.source.adjacent_two_below, below),
        }
        from tools.select_collection_capture import RowEvidence
        from tools.select_collection_marquee import translation_limit, travel_overlap_supported
        latest, uncertain, directions, edges, travels = {}, {}, {}, {}, {}
        fresh = previous_rows is not None and 0 < at-previous_at <= .35
        for name, (source, row) in pairs.items():
            if not isinstance(source, RowEvidence) or not source.same_art(row):
                continue
            def retain_break(from_at):
                w.down_phase_breaks.setdefault(name, dict(
                    sequence=sequence, at=at, from_at=from_at))
                j.pairs[name]["phase_history_break"] = dict(w.down_phase_breaks[name])

            if name in w.down_phase_breaks:
                retain_break(w.at)
                continue
            initial = name not in w.down_phase_seen
            w.down_phase_seen.add(name)
            latest[name] = row
            old = previous_rows.get(name) if fresh else None
            linked = isinstance(old, RowEvidence) and old.same_art(row)
            previous_move = previous_direction.get(name) if linked else None
            # Stationary publications do not renew a prior movement's
            # freshness. Keep only recent observed direction.
            prior = (previous_move[0] if previous_move is not None
                     and 0 < at-previous_move[1] <= .35 else None)
            # Check every measurable interval, not just frames that already
            # contradict the source. The source itself is a negative-only
            # comparison when no recent mapped row is available.
            basis = old if linked else source
            pinned = basis.same_position(row)
            movement = None if pinned else basis.phase_motion(row)
            direction = (1 if movement > 0 else -1) if movement else None
            coherent = linked and direction is not None and prior in (None, direction)
            # Only exact repeated masks may retain endpoint mask evidence.
            # Gaps, reversals or unmeasurable/nonidentical local motion must
            # not carry a prior transient edge exemption into a new chain.
            exact = pinned and (basis.title == row.title).all()
            no_edges = ({}, {}, {}, None, {}, None)
            stored = previous_edges.get(name, no_edges)
            edge_move = stored[3]
            # Exact repeats may display the same endpoint indefinitely, but
            # do not renew its last movement for a subsequent new shift.
            fresh_direction = (edge_move is None or
                               (edge_move[0] == direction and 0 < at-edge_move[1] <= .35))
            prior_edges = (stored if linked and (exact or coherent and fresh_direction)
                           else no_edges)
            source_edges, _, known_edges = (dict(part) for part in prior_edges[:3])
            current_edges = dict(prior_edges[1]) if exact else {}
            edge_move = prior_edges[3]
            edge_samples = dict(prior_edges[4])
            # An exact repeated publication retains the identity of its
            # first observed pose for corroboration, independently of the
            # freshness timestamps used to follow new camera observations.
            basis_pose = (prior_edges[5] if prior_edges[5] is not None
                          else previous_at if linked else w.at)
            pose = basis_pose if exact else at
            # The first mapped row may appear after initial absent layout
            # samples. Seed only by a fresh measured or exactly repeated
            # source itself; never infer a source origin from local motion.
            origin = initial and not linked and 0 < at-w.at <= .35
            travel = previous_travel.get(name) if linked and prior_edges is stored else None
            if exact:
                if origin:
                    travel = (0, None)
            elif not movement:
                travel = None

            def merge_edges(dest, evidence):
                for side, extent in evidence.items():
                    dest[side] = max(dest.get(side, 0), extent)

            agrees = False
            if movement:
                agrees, (before, after) = basis.phase_alignment(
                    row, movement, known_edges=known_edges)
                if not agrees:
                    retain_break(previous_at if linked else w.at)
                    # No positive history from this interval can weaken a
                    # later recognizable contradiction. Ambiguity alone is
                    # not a hard conflict.
                    continue
                if origin:
                    travel = (movement, at)
                elif travel is not None:
                    distance, last_motion_at = travel
                    # In particular, the first source→row interval was not
                    # a linked post-key pair. Preserve its own sign and
                    # motion time; an exact repeat never renews that time.
                    if (coherent and fresh_direction and (not distance or
                            (distance > 0) == (movement > 0)) and
                            (last_motion_at is None or 0 < at-last_motion_at <= .35)):
                        travel = (distance + movement, at)
                    else:
                        travel = None
                if not linked or coherent:
                    if not linked or (basis.title == source.title).all():
                        merge_edges(source_edges, before)
                    current_edges = dict(after)
                    for endpoint, endpoint_at in ((before, basis_pose), (after, pose)):
                        for side, extent in endpoint.items():
                            # Evidence is a measured width at a particular
                            # physical pane endpoint, not a count of side
                            # hits. Only distinct attenuated acquisitions can
                            # corroborate newly covered columns. In particular
                            # adjacent intervals sharing a frame cannot use
                            # that same endpoint twice. Keep the two widest
                            # distinct witnesses; repeats do not add credit.
                            samples = dict(edge_samples.get(side, ()))
                            samples[endpoint_at] = max(samples.get(endpoint_at, 0), extent)
                            edge_samples[side] = tuple(sorted(samples.items(),
                                key=lambda sample: (sample[1], sample[0]), reverse=True)[:2])
                    # A disconnected residual can extend an exact endpoint
                    # witness through a partially visible edge, but cannot
                    # ratchet the reusable footprint farther into the glyphs.
                    # Expand the footprint only via independent boundary
                    # evidence with no historical allowance.
                    if known_edges and any(
                            extent > known_edges.get(side, 0)
                            for evidence in (before, after)
                            for side, extent in evidence.items()):
                        clear, (base_before, base_after) = basis.phase_alignment(row, movement)
                        if clear:
                            merge_edges(known_edges, base_before)
                            merge_edges(known_edges, base_after)
                    else:
                        merge_edges(known_edges, before)
                        merge_edges(known_edges, after)

            def source_residual():
                # Negative-only source comparison. An edge residual is
                # exempt when actual attenuation was witnessed for the
                # exact source/current masks in this uninterrupted history.
                shift = source.phase_motion(row)
                distance = travel[0] if travel is not None else None
                if distance is not None and shift is not None and distance != shift:
                    # Competing measured positions cannot weaken an existing
                    # contradiction. Do not choose whichever fits the text.
                    return "unresolved"
                if (shift is None and distance is not None
                        and abs(distance) > translation_limit(source.title.shape[1])):
                    if not travel_overlap_supported(source.title, row.title, distance):
                        # The chain provides a position, but insufficient
                        # visible shared glyphs to resolve a contradiction.
                        return "unresolved"
                    shift = distance
                # Corroborate the *extent*, not just the side: an older
                # narrow mask cannot explain a wider last-frame erasure.
                # Two distinct endpoint acquisitions must cover every
                # excused column, and the exact endpoint must actually have
                # exhibited attenuation there.
                corroborated = {side: samples[1][1] for side, samples in edge_samples.items()
                                if len(samples) >= 2}
                # When an interrupted chain leaves neither a direct nor
                # cumulative position, we cannot check the residual. An
                # endpoint's newly widened attenuation must not erase an
                # already observed row contradiction without independent
                # evidence covering its full extent. This is unresolved,
                # not proof of glyph loss, and only vetoes the proposed
                # relaxation of an existing contradiction below.
                if shift is None and any(
                        extent > corroborated.get(side, 0)
                        for endpoint in (source_edges, current_edges)
                        for side, extent in endpoint.items()):
                    return "unresolved"
                attested = tuple({side: min(extent, corroborated[side])
                                  for side, extent in endpoint.items() if side in corroborated}
                                 for endpoint in (source_edges, current_edges))
                return ("contradiction" if shift and not source.phase_alignment(
                    row, shift, endpoint_edges=attested)[0] else "no_residual")

            if (linked and not pinned and not movement
                    and source_residual() == "contradiction"):
                # A same-phase glyph substitution may produce no local
                # displacement at all, but an independent source alignment
                # can still establish the residual.
                retain_break(w.at)
                continue
            if not linked or coherent or exact:
                edges[name] = (source_edges, current_edges, known_edges,
                               (direction, at) if coherent else edge_move,
                               edge_samples, pose)
                if travel is not None:
                    travels[name] = travel
            if not linked:
                continue
            if coherent:
                directions[name] = (direction, at)
            elif pinned and prior is not None:
                directions[name] = previous_move
            if rows[name] != "contradiction":
                # A clipped/unreadable row remains unverified. The larger
                # source locator is not a new glyph classifier: partial
                # edge attenuation can vary legitimately between frames.
                # Measured inconsistent adjacent intervals still latch above.
                continue
            known = previous_uncertain.get(name) is old
            # A prior ambiguously scrolling row may remain pinned at its
            # last verified position. Otherwise demand actual nonzero
            # movement, not a second stationary copy of a shared word.
            # Pinned already bounds every pixel difference. For *all*
            # moving branches (known, source, prior direction and strict
            # step alike), independently check the aligned glyph interior;
            # the translation estimator tolerates localized substitutions.
            admit = known and pinned
            if coherent and agrees:
                admit |= (known or source.same_position(old)
                          or (source.phase_overlap(old) and old.phase_step(row))
                          or (prior == direction
                              and (source.phase_overlap(old) or name in phase_candidates)))
            if not admit:
                continue
            # A clean last step cannot prove that a different glyph was
            # already present at its start. If the source and current
            # positions independently yield a measured alignment, that
            # alignment must not contradict the proposed phase history.
            residual = source_residual()
            if residual != "no_residual":
                if residual == "contradiction":
                    retain_break(w.at)
                else:
                    # Preserve the pre-existing row contradiction without
                    # mislabelling inadequate overlap as a detected glyph.
                    j.pairs[name]["phase_travel_unresolved"] = True
                travels.pop(name, None)
                continue
            rows[name] = j.pairs[name]["text"] = "unverified"
            j.pairs[name]["phase_ambiguity"] = True
            uncertain[name] = row
        w.down_phase_rows, w.down_phase_at = latest, at
        w.down_phase_uncertain, w.down_phase_direction = uncertain, directions
        w.down_phase_edges, w.down_phase_travel = edges, travels

    def prepare_down_arrival(self, ob, *, generation, sequence, at, after, passive=False):
        """Classify once against the final operation source, before pinning.

        Retained right-list artwork is displacement evidence, not chart
        acceptance. Old layout consumes no arrival/stability credit. A
        same-frame skip or contradiction is irrevocable for this operation.
        """
        w = self._arrow_witness
        if w is None or w.key != "DOWN":
            return None
        if not self.arrival_fresh(generation=generation, sequence=sequence, at=at, after=after):
            self._clear_down_phase(w)
            return None
        token = sequence, at
        if w.down_token == token:
            return w.down_status
        if w.down_token is not None:
            guard(sequence > w.down_token[0] and at > w.down_token[1],
                  "arrival acquisition identity/time regressed")
        w.down_token = token
        w.down_status = "unverified"
        w.jackets = None
        if ob.kind != "song" or ob.sig is None or ob.geometry != w.source.geometry:
            if w.jacket_first_sequence is not None:
                w.jacket_continuous = False
            self._clear_down_phase(w)
            if passive:
                w.passive_state = w.down_status
            return w.down_status
        from tools.select_collection_jackets import evaluate_rows, observation_rows
        source = w.source
        source_rows = observation_rows(source)
        if not source.row_stable:
            source_rows["selected"] = None
        current, upper = getattr(ob.sig, "row", None), getattr(ob, "adjacent_above", None)
        phase_details = set()
        rows = self._down_rows(source, current, upper,
                               getattr(ob, "adjacent_below", None), tracked=True,
                               phase_details=phase_details)
        w.jackets = j = evaluate_rows(source_rows, observation_rows(ob), text_results=rows)
        self._down_phase_veto(w, rows, j, current, upper,
                              getattr(ob, "adjacent_below", None), sequence=sequence, at=at,
                              phase_candidates=phase_details)
        selected = getattr(source.sig, "row", None)
        source_match = (source.slot == ob.slot and source.levels == tuple(ob.levels)
                        and self._compare_row(selected, current, tracked=True) == "match"
                        and getattr(source.sig, "transition_song_matches", lambda _: False)(ob.sig))
        same_semantics = source.slot == ob.slot and source.levels == tuple(ob.levels)
        # Artwork fallback can preserve a scrolling source without proving a
        # new identity. Require its selected art *and* the retained next row.
        layout = (same_semantics and j.pairs["selected"]["art_state"] == "match"
                  and j.pairs["same_below"]["art_state"] == "match"
                  and j.pairs["same_below"]["text"] != "contradiction"
                  and not any(j.pairs[k]["art_state"] == "distinct" for k in
                              ("same_above", "same_two_below")))
        neighbor_conflict = (same_semantics and j.outcome == "source_echo"
                             and any(j.pairs[k]["text"] == "contradiction"
                                     for k in ("same_above","same_below","same_two_below")))
        echo = ((same_semantics and j.outcome == "source_echo") or layout or source_match) and not neighbor_conflict
        skip = rows["two_below"] == rows["skip_above"] == "match"
        considered_destination = False
        if w.skip is None and (j.outcome == "skip_or_competing" or skip and not (
                echo and source_match and j.outcome == "fallback" and not w.arrived)):
            # Text-pair result is preserved for the old diagnostic contract;
            # art-only positive/competing evidence is distinctly labeled.
            w.skip = {"skip_frame": sequence, **rows}
            if w.rows is None:
                w.rows = rows
            if not skip:
                w.skip["art_skip"] = j.outcome
            w.down_status = "skip"
        elif w.skip is not None:
            w.down_status = "skip"
        elif neighbor_conflict:
            if w.conflict is None:
                w.conflict = sequence
            w.down_status = "contradiction"
        elif echo and not w.arrived:
            w.down_status = "source_echo"
        else:
            considered_destination = True
            source_row = self._compare_row(selected, current, tracked=True)
            independent_departure = (not same_semantics
                                     or getattr(source.sig,"different_song",lambda _: False)(ob.sig))
            changed = bool(independent_departure or source_row == "contradiction")
            # Positive expected row or different titles/levels can start the
            # existing strict fallback, but never make an unknown layout a
            # one-row result by themselves.
            candidate = (j.outcome == "one_row" or rows["expected"] == "match"
                         or (j.pairs["selected"]["art_state"] == "distinct"
                             and rows["above"] == "match")
                         or independent_departure)
            destination = (candidate if not passive else
                           j.outcome == "one_row"
                           or rows["expected"] == rows["above"] == "match")
            # Positive partial departure evidence can be enough to veto,
            # even when the contradictory C→below prevents one_row and
            # scrolling makes both matching title pairs unverified. It
            # never promotes this frame to a destination by itself.
            corroborated_departure = (j.distinct
                and j.pairs["above"]["art_state"] == "match"
                and j.pairs["expected"]["art_state"] == "match"
                and j.pairs["selected"]["art_state"] == "distinct")
            if (w.arrived or changed or destination or corroborated_departure) and "contradiction" in (
                    rows["expected"], rows["above"], rows["below"]):
                if w.conflict is None:
                    w.conflict = sequence
                w.down_status = "contradiction"
            elif destination:
                # Correct list displacement is not a coherent five-crop
                # chart. Do not bind the mixed frame as the new selection;
                # keep the original arrival and operation deadlines.
                mixed = self._mixed_down_titles(source.sig, ob.sig)
                if mixed:
                    w.down_status = "mixed_titles"
                elif (not passive and not w.arrived and j.distinct
                      and j.outcome == "unknown"
                      and rows["expected"] != "match"
                      and j.pairs["expected"]["art_state"] != "match"):
                    # A complete distinct source list is available, yet the
                    # expected newcomer itself is not corroborated. Changed
                    # levels/titles or the other neighbors can be early
                    # switch evidence, not a coherent five-crop reference.
                    # This is distinct from genuinely unavailable/ambiguous
                    # source rows, which retain the strict fallback above.
                    w.down_status = "candidate"
                    if w.down_provisional is None:
                        w.down_provisional = dict(
                            sequence=sequence, at=at,
                            ms=round((at-w.at)*1000),
                            reason="expected newcomer uncorroborated",
                            displacement=j.outcome,
                            expected_art=j.pairs["expected"]["art_state"],
                            expected_text=rows["expected"])
                else:
                    w.down_status = "destination"
            elif passive and candidate:
                w.down_status = "candidate"
        if w.jacket_first_sequence is not None and j.outcome != "one_row":
            w.jacket_continuous = False
        if (not passive and not w.arrived and w.down_provisional is not None
                and w.arrival_expired(at) and w.skip is None and w.conflict is None):
            # Do not rescue an uncorroborated earlier candidate by allowing
            # a late direct/fallback match. The first eligible arrival must
            # have occurred within the original pre-key witness window.
            # Preserve a same-frame mixed-title veto in the diagnostics.
            if w.down_status != "mixed_titles":
                w.down_status = "arrival_expired"
            w.link_reason = "arrival_expired"
        if (considered_destination and w.rows is None
                and w.down_status in ("destination", "contradiction")):
            w.rows = rows
        if passive:
            # Passive mode never binds a candidate or creates a route link.
            if w.down_status == "destination":
                w.arrived = True
            w.passive_state = w.down_status
        return w.down_status

    def observe_passive_down(self, ob, *, generation, sequence, at, after):
        """Diagnostic-only observations with the same one-frame classifier."""
        self.prepare_down_arrival(ob, generation=generation, sequence=sequence,
                                  at=at, after=after, passive=True)

    def observe_arrival(self, ob, *, generation, sequence, at, after, identity=None, origin=False,
                        diagnose_departed_glow=False):
        """Only the first arrival can authorize a link. Any fresh pair can veto."""
        w = self._arrow_witness
        if w is None or not self.arrival_fresh(generation=generation,sequence=sequence,
                                               at=at,after=after):
            return
        guard(w.reset_quality_revocation is None,
              "unconfirmed destination image quality: direct reset proof revoked")
        previous_token = w.latest
        previous_at = previous_token[1] if previous_token is not None else None
        if w.latest is not None:
            if (sequence, at) == w.latest:
                return
            valid = sequence > w.latest[0] and at > w.latest[1]
            if not valid:
                self.break_horizontal_echo_history()
            guard(valid, "arrival acquisition identity/time regressed")
        w.latest = sequence, at
        if w.key == "DOWN":
            status = self.prepare_down_arrival(ob, generation=generation, sequence=sequence,
                                               at=at, after=after)
            if (w.down_provisional is not None and not w.arrived
                    and w.link_reason == "arrival_expired"):
                raise Halt("destination arrival expired after uncorroborated DOWN transition")
            if status != "destination" and not w.arrived:
                return
            if status == "destination" and not w.arrived and w.jackets is not None and w.jackets.outcome == "one_row":
                w.jacket_first_sequence = sequence
                w.jacket_continuous = True
        # A direct title match must not override contradictory list rows,
        # including after the short-lived transition link has expired.
        neighbor_conflict = self.horizontal_neighbor_conflict(w, ob)
        if neighbor_conflict is not None:
            w.valid = False
            w.link_reason = neighbor_conflict + "_contradiction"
            raise Halt("neighboring row contradiction during difficulty movement")
        if w.key != "DOWN":
            readable_echo = ob.kind == "song" and ob.sig is not None and ob.slot == w.source.slot
            if not w.source.variant_anchor or readable_echo:
                from tools.select_collection_horizontal import HorizontalIntervals
                if w.horizontal_intervals is None:
                    w.horizontal_intervals = HorizontalIntervals(w.source, w.sequence, w.at)
                intervals = w.horizontal_intervals
                if not readable_echo:
                    # A distinct publication of another slot, unavailable
                    # picture or non-song ends consecutive source-echo
                    # history. Never recover it by matching a later echo.
                    intervals.break_echo_history()
                if (ob.kind != "song" or ob.sig is None) and not w.arrived:
                    intervals.lose(sequence, at, "unreadable_intermediate")
                elif readable_echo:
                    if (not w.arrived and w.reset_source_continuous
                            and w.reset_source_observation is not None):
                        from tools.select_collection_start import _raw_stationary_support
                        if _raw_stationary_support(w.reset_source_observation, ob):
                            w.reset_source_continuous = False
                    echo = Point.from_observation(ob)
                    if w.source.variant_anchor or w.arrived or w.arrival_expired(at):
                        # Approved title variants do not establish a general
                        # marquee link. They still cannot erase a recognized
                        # level or surrounding-row contradiction.
                        intervals.observe_echo_veto(echo, sequence, at, self._compare_row,
                                                    structural_only=w.source.variant_anchor)
                    else:
                        intervals.observe(echo, sequence, at, self._compare_row,
                                          destination=False)
        quality_new = False
        if (w.key != "DOWN" and w.quality_reference is None
                and ob.kind == "song" and ob.sig is not None and ob.parts is not None
                and not w.source.variant_anchor
                and ob.slot == w.source.slot + (1 if w.key == self.up else -1)
                and tuple(ob.levels) == w.source.levels and ob.geometry == w.source.geometry):
            # Quality is a veto-only observation independent of the 400ms
            # *positive* movement-link window. A late source echo may have
            # already expired the link; its first actual destination still
            # needs this comparison before any direct/tracked save can run.
            from tools.select_collection_quality import center, detail_refinement
            w.quality_reference = w.quality_previous = ob
            w.quality_arrival_time = w.quality_previous_time = (sequence, at)
            coarse = detail_refinement(center(ob), w.quality_source)
            w.quality_state = "pending" if coarse else "ordinary"
            w.quality_reason = ("coarse_relative_to_pre_send" if coarse else
                                "comparison_unavailable" if w.quality_source is None else
                                "not_coarse_relative_to_pre_send")
            quality_new = True
        if w.arrived:
            if (w.key != "DOWN" and not quality_new and w.quality_reference is not None
                    and w.quality_point is None):
                from tools.select_collection_quality import same_quality_pixels, refinement_proven
                from tools.select_collection_start import stationary_arrival_failure, digit_failures
                ref = w.quality_reference
                checks = dict(fresh_interval=previous_at is not None and 0 < at-previous_at <= .40,
                              bound_identity=identity is not None and identity == w.identity,
                              valid=w.valid, static_uncontradicted=w.static_failure is None,
                              echo_uncontradicted=(w.horizontal_intervals is None
                                                  or w.horizontal_intervals.echo_conflict is None))
                current_origin = all(checks.values())
                checks["current_origin"] = current_origin
                checks["retained_rows"] = list(w.horizontal_rows)
                checks["horizontal_link"] = w.horizontal
                checks["endpoint_first"], checks["endpoint_current"] = None, None
                same_pixels = same_quality_pixels(ref, ob)
                endpoint = w.endpoint_source
                if endpoint is not None and (w.reset_quality_support or not same_pixels):
                    checks["endpoint_first"] = bool(endpoint.sig.same_song(ref.sig))
                    if checks["endpoint_first"] and ob.sig is not None:
                        checks["endpoint_current"] = bool(endpoint.sig.same_song(ob.sig))
                direct = bool(checks["endpoint_first"] and checks["endpoint_current"])
                checks["refinement"] = None
                w.quality_checks = checks
                w.quality_fading_slot = None
                # An independently corroborated reset can use the existing
                # direct endpoint route, not a fabricated horizontal link.
                reset_path = False
                if w.reset_quality_support or w.reset_quality_fade_seen:
                    prerequisites = dict(
                        initial_support=w.reset_quality_support,
                        source_continuity=w.reset_source_continuous,
                        current_origin=current_origin,
                        direct_endpoint=direct,
                        no_horizontal_link=not w.horizontal,
                        consecutive_accepted=previous_token == w.quality_previous_time,
                        reset_interval=(previous_at is not None and 0 < at-previous_at <= .35),
                        retained_rows=w.horizontal_rows == ("adjacent_above","adjacent_below"),
                        pending=w.quality_state == "pending",
                        geometry=(ob.sig is not None and ob.parts is not None
                                  and ob.levels is not None and _same_selection_geometry(ref, ob)),
                        parts_available=ob.parts is not None)
                    checks["direct_reset_prerequisites"] = prerequisites
                    reset_path = all(prerequisites.values())
                checks["direct_reset_quality"] = reset_path
                # The reset proof must remain continuous even BEFORE the
                # first observed fade. An unexamined coarse publication
                # must not become the next origin and hide an earlier
                # raw contradiction. This veto is exclusive to this route.
                if (w.reset_quality_support or w.reset_quality_fade_seen) and not reset_path:
                    checks["departed_glow_path"] = "not_evaluated"
                    checks["departed_glow_not_evaluated_reason"] = "direct_reset_continuity_lost"
                    w.revoke_reset_quality("direct_reset_continuity_lost", sequence, at,
                                           failed=[k for k, v in prerequisites.items() if not v])
                    raise Halt("unconfirmed destination image quality: direct reset continuity lost")
                fading = (w.source.slot if current_origin and (w.horizontal or reset_path)
                          and w.horizontal_rows and w.quality_state == "pending"
                          and _same_selection_geometry(ref, ob) and ob.parts is not None
                          else None)
                checks["departed_glow_path"] = ("horizontal" if fading is not None and w.horizontal
                                                else "direct_reset" if fading is not None
                                                else "not_evaluated")
                checks["departed_glow_not_evaluated_reason"] = (
                    None if fading is not None else
                    "quality_not_pending" if w.quality_state != "pending" else
                    "arrival_continuity_unverified" if not current_origin else
                    "reset_or_horizontal_support_missing" if not (w.horizontal or reset_path) else
                    "destination_geometry_or_rows_unverified")

                # The previous genuine publication must also corroborate
                # the direction; returning to an earlier glow is not a new
                # monotonic fade. Other digit changes keep their usual guards.
                if diagnose_departed_glow:
                    # Numeric diagnostics only. The fixed arrival and the
                    # last accepted coarse frame are distinct references;
                    # neither can authorize a fade that failed the other.
                    checks["departed_glow_comparisons"] = None
                    if fading is not None:
                        from tools.select_collection_start import departed_glow_evidence
                        def evidence(reference, token):
                            return dict(sequence=token[0], at=token[1],
                                        comparison=departed_glow_evidence(reference, ob, fading))
                        first = evidence(ref, w.quality_arrival_time)
                        previous = (first.copy() if w.quality_previous_time == w.quality_arrival_time
                                    else evidence(w.quality_previous, w.quality_previous_time))
                        checks["departed_glow_comparisons"] = dict(
                            slot=fading, observed=dict(sequence=sequence, at=at),
                            first=first, previous=previous)
                if reset_path:
                    from tools.select_collection_start import departed_glow_state
                    # Both the immutable first capture and the immediately
                    # preceding real publication must prove every raw change
                    # of the departed tab, even when digit masks are equal.
                    proof = [departed_glow_state(reference, ob, fading)
                             for reference in (ref, w.quality_previous)]
                    checks["direct_reset_fade_proof"] = proof
                    if "unverified" in proof:
                        w.revoke_reset_quality("direct_reset_fade_unverified", sequence, at,
                                               failed=[name for name, result in zip(("first","previous"), proof)
                                                       if result == "unverified"])
                        raise Halt("unconfirmed destination image quality: direct reset fade unverified")
                    w.reset_quality_fade_seen |= 'fade' in proof
                if fading is not None:
                    strict_failures = digit_failures(w.quality_previous, ob)
                    failures = (digit_failures(w.quality_previous, ob, fading_slot=fading)
                                if strict_failures else [])
                    if failures:
                        if reset_path or w.quality_fade_seen:
                            if reset_path:
                                w.revoke_reset_quality("departed_glow_continuity_lost", sequence, at,
                                                       failed=("digit_continuity",))
                            else:
                                w.quality_state = "rejected"
                                w.quality_reason = "departed_glow_continuity_lost"
                            checks["departed_glow_failure"] = failures
                            raise Halt("unconfirmed destination image quality: departed glow continuity lost")
                        fading = None
                    elif strict_failures:
                        w.quality_fade_seen = True
                checks["departed_glow_slot"] = fading
                checks["departed_glow_seen"] = w.quality_fade_seen
                if same_pixels:
                    if w.quality_state == "pending":
                        reason = (stationary_arrival_failure(ref, ob, w.horizontal_rows,
                                                            validated_reference=True, fading_slot=fading)
                                  if current_origin else "quality_continuity_lost")
                        checks["stationary_failure"] = reason
                        if reason:
                            w.quality_state = "rejected"
                            w.quality_reason = reason
                            if w.link_reason != "arrival_expired":
                                w.link_reason = "quality_continuity_lost"
                            raise Halt("unconfirmed destination image quality: " + reason)
                        w.quality_previous = ob
                        w.quality_previous_time = (sequence, at)
                        w.quality_fading_slot = fading
                        # No credit from the coarse reference, even if held.
                        return
                else:
                    # Distinguish an unmeasured comparator from its failure.
                    # The already-saved endpoint is not the final pre-key
                    # observation. Neither is replaced by a restored jacket.
                    if current_origin and w.horizontal_rows and (w.horizontal or direct):
                        checks["refinement"] = {}
                        refined = refinement_proven(ref,ob,w.quality_source,w.horizontal_rows,
                                                    fading_slot=fading, checks=checks["refinement"])
                    else:
                        refined = False
                    if refined and w.reset_quality_fade_seen:
                        # For the exceptional reset+fade route, require the
                        # returned detailed artwork to be exactly the
                        # verified pre-send center, not just similar art.
                        refined = bool(reset_path and checks["refinement"]["source_restored"])
                    if refined:
                        checks["refinement_path"] = ("direct_reset" if w.reset_quality_fade_seen
                                                     else "horizontal" if w.horizontal else "direct")
                        w.quality_point = Point.from_observation(ob)
                        w.quality_state = "refined"
                        w.quality_reason = "independently_proven_refinement"
                        w.quality_refined_time = (sequence,at)
                        w.static_reference = ob
                        w.static_reference_time = (sequence,at)
                        w.static_frames = 1
                        return "quality_refined"
                    if w.quality_state == "pending":
                        w.quality_state = "rejected"
                        w.quality_reason = ("refinement_prerequisite_unverified" if checks["refinement"] is None
                                            else "refinement_not_proven")
                        if w.link_reason != "arrival_expired":
                            w.link_reason = "quality_refinement_unverified"
                        raise Halt("unconfirmed destination image quality: refinement not proven"
                                   + (" (prerequisite unverified)" if checks["refinement"] is None else ""))
            if w.static_reference is not None and w.static_failure is None:
                from tools.select_collection_start import stationary_arrival_failure
                if previous_at is None or at-previous_at > .40:
                    reason = "destination_acquisition_gap"
                elif identity is None or identity != w.identity or not w.valid:
                    reason = "destination_identity_or_continuity_lost"
                else:
                    reason = stationary_arrival_failure(
                        w.static_reference, ob, w.horizontal_rows, validated_reference=True)
                    if w.reset_quality_fade_seen:
                        from tools.select_collection_start import departed_glow_state
                        if (not w.reset_source_continuous
                                or departed_glow_state(w.static_reference,ob,w.source.slot) != "unchanged"):
                            reason = reason or "refined_direct_reset_changed"
                w.record_static_failure(reason, ob, sequence, at)
                if w.static_failure is None:
                    w.static_frames += 1
            if w.first is None or not w.valid:
                return
            first = w.quality_point or w.first
            w.valid &= bool(identity is not None and identity == w.identity
                            and ob.kind=="song" and ob.sig is not None
                            and ob.geometry==first.geometry and ob.slot==first.slot
                            and tuple(ob.levels)==first.levels
                            and _nontext_support(first.sig,ob.sig))
            if not w.valid:
                w.link_reason = "destination_continuity_lost"
                return
            if w.key=="DOWN":
                # Every latest publication through the independent tracker
                # must retain the initial selected-row art and upper row.
                actual_row = getattr(first.sig,"row",None)
                art = getattr(actual_row,"same_art",None)
                above = getattr(first.adjacent_above,"same_position",None)
                w.valid &= bool(art and art(getattr(ob.sig,"row",None))
                                and above and above(getattr(ob,"adjacent_above",None)))
            else:
                for name in ("adjacent_above","adjacent_below"):
                    a,b = getattr(first,name,None),getattr(ob,name,None)
                    check = getattr(a,"same_position",None)
                    if (self._compare_row(a,b) == "contradiction"
                            or name in w.horizontal_rows and not (check and check(b))):
                        w.valid = False
                        w.link_reason = name + "_lost"
            return
        if ob.kind != "song" or ob.sig is None:
            return
        if w.arrival_expired(at):
            w.link_reason = "arrival_expired"
            w.arrived = True
            return
        source = w.source
        first = Point.from_observation(ob)
        if w.key != "DOWN":
            expected = source.slot + (1 if w.key == self.up else -1)
            if first.slot == source.slot:
                return
            if first.slot != expected or source.levels != first.levels:
                w.link_reason = "slot_or_levels_changed"
                w.arrived = True
                return
        w.arrived = True
        if first.geometry != source.geometry:
            w.link_reason = "geometry_changed"
            return
        if (not origin or identity is None or identity in self._used_tracking_identities
                or identity == source.tracking_identity or source.variant_anchor):
            w.link_reason = "independent_origin_missing"
            return
        w.first, w.identity = first,identity
        w.link_reason = "origin_bound"
        if w.key != "DOWN":
            compare = getattr(source.sig,"transition_song_matches",None)
            # Independent panes, correct semantic slot/level list, and no
            # known surrounding-row contradiction. Difficulty-specific art
            # is allowed to change on a horizontal move, as before.
            row_checks = {name:self._compare_row(getattr(source,name),getattr(first,name))
                          for name in ("adjacent_above","adjacent_below")}
            # A new bridge is stronger than ordinary same_song: demand at
            # least one independently retained surrounding row. If no row
            # can be measured, the original direct comparison is still
            # available, but cannot certify a historical lineage.
            w.horizontal_rows = tuple(name for name,v in row_checks.items() if v=="match")
            text_match = bool(compare and compare(first.sig))
            pre_send_match = text_match
            interval_match = None
            intervals = w.horizontal_intervals
            reset_support = False
            if (not pre_send_match and w.valid and w.reset_source_continuous
                    and w.quality_state == "pending" and w.quality_reference is ob
                    and intervals is not None and intervals.echoes
                    and w.endpoint_source is not None and w.confirmed_time is not None
                    and w.confirmed_time == w.endpoint_source_time
                    and w.endpoint_source_time[0] < w.sequence
                    and w.endpoint_source_time[1] < w.at
                    and w.source.tracking_identity is not None
                    and w.source.tracking_identity == w.endpoint_source.tracking_identity
                    and w.source.row_stable and w.endpoint_source.row_stable
                    and w.source.levels == w.endpoint_source.levels == first.levels
                    and w.source.geometry == w.endpoint_source.geometry == first.geometry
                    and all(v == "match" for v in row_checks.values())
                    and w.endpoint_source.sig.same_song(first.sig)):
                reset_support = intervals.reset_support(w.endpoint_source, first, sequence, at)
            if intervals is not None and intervals.echoes:
                interval_match = intervals.observe(first, sequence, at, self._compare_row,
                                                   destination=True)
                if not text_match and interval_match:
                    intervals.chained = True
                    text_match = True
                    w.horizontal_rows = intervals.rows
            echo_conflict = intervals is not None and intervals.echo_conflict is not None
            w.horizontal = bool(text_match and w.horizontal_rows and not echo_conflict
                                and "contradiction" not in row_checks.values())
            w.link_reason = ("non_temporal_source" if not w.valid else
                             "readable_source_echo_conflict" if echo_conflict else
                             "transition_text_unverified" if not text_match else
                             "no_matching_neighbor" if not w.horizontal_rows else "linked")
            # Keep the lost ordinary interval as lost. This support is used
            # only by quality checks on the existing direct comparison path.
            w.reset_quality_support = bool(reset_support and not text_match
                                           and not echo_conflict
                                           and intervals.rows == ("adjacent_above","adjacent_below")
                                           and intervals.failure in ("left_title:unverified","right_title:unverified")
                                           and all(x["status"] in ("unverified","same_position")
                                                   for x in intervals.latest["panes"].values()))
            w.quality_arrival_checks = dict(pre_send_transition=pre_send_match,
                                            reset_quality_support=w.reset_quality_support,
                                            interval_match=interval_match, rows=row_checks,
                                            horizontal_link=w.horizontal, reason=w.link_reason)
            if (w.valid and w.horizontal and ob.parts is not None
                    and w.quality_state != "pending"):
                from tools.select_collection_start import stationary_arrival_failure
                w.static_reference = ob
                w.static_reference_time = sequence, at
                w.record_static_failure(stationary_arrival_failure(ob, ob, w.horizontal_rows),
                                        ob, sequence, at)
                w.static_frames = int(w.static_failure is None)

    def _arrival_link(self, point):
        w = self._arrow_witness
        basis = (w.quality_point or w.first) if w is not None else None
        if (w is None or not w.valid or not w.arrived or basis is None or w.identity is None
                or not (point.tracking_identity == w.identity
                        or w.key != "DOWN" and point.static_arrival_identity == w.identity
                        and w.static_reference is not None and w.static_failure is None
                        and w.static_frames >= 3)
                or point.variant_anchor or w.source.variant_anchor
                or point.geometry != basis.geometry or point.slot != basis.slot
                or point.levels != basis.levels
                or not _nontext_support(basis.sig,point.sig)):
            return None
        # The same new track was independently ready at Route.step. A
        # selected row witness and its upper neighbor must also survive from
        # their first frame through the current actual crop for DOWN.
        if w.key != "DOWN":
            if not w.horizontal_rows or not all(
                    getattr(basis,name).same_position(getattr(point,name))
                    for name in w.horizontal_rows):
                return None
        if w.key == "DOWN":
            first_row = getattr(w.first.sig,"row",None)
            current = getattr(point.sig,"row",None)
            art = getattr(first_row,"same_art",None)
            above = getattr(w.first.adjacent_above,"same_position",None)
            if not (point.row_stable and art and art(current)
                    and above and above(point.adjacent_above)):
                return None
        return w

    def _assess_down_transition(self, point, *, tracked=False):
        """Compare independently stable rows; the result cannot authorize a key.

        The short-title path may proceed when row information is missing but
        never when it contains a positive contradiction. A fully observed
        two-row skip requires both the previous second-below row and its
        above neighbor to match the new selected/above row.
        """
        witness = self._arrow_witness
        old = witness.source if witness and witness.key == "DOWN" else self.last
        current = getattr(point.sig, "row", None) if point.row_stable else None
        late_rows = self._down_rows(old, current, point.adjacent_above,
                                    getattr(point, "adjacent_below", None), tracked=tracked)
        if witness and witness.down_phase_uncertain:
            # The final comparison may use exactly the same decoded row as
            # the fresh observation above. Do not reinterpret a proven
            # ambiguity as a fixed-text contradiction. Never extend it to
            # another observation or to a positive match.
            for name, row in (("expected", current), ("above", point.adjacent_above),
                              ("below", getattr(point, "adjacent_below", None))):
                if (late_rows[name] == "contradiction"
                        and witness.down_phase_uncertain.get(name) is row):
                    late_rows[name] = "unverified"
        link = self._arrival_link(point)
        early_rows = witness.rows if witness and witness.rows else {}
        if witness and witness.skip:
            # Report the actual pair even when the final upper row is absent.
            self.adjacency_detail = witness.skip
            competing = any(rows.get(name) == "match" for rows in (early_rows, witness.skip, late_rows)
                            for name in ("expected", "above"))
            verified = witness.skip["expected"] == "contradiction" and not competing
            self.adjacency_outcome = "verified_skip" if verified else "suspected_skip"
            return
        expected, above = late_rows["expected"], late_rows["above"]
        below = late_rows["below"]
        two_below, skip_above = late_rows["two_below"], late_rows["skip_above"]
        self._arrival_conflict = (
            any(early_rows.get(name) == "contradiction" for name in ("expected", "above", "below"))
            or any({early_rows.get(name),late}=={"match","contradiction"}
                   for name,late in late_rows.items()))
        # Only corroborate one-row evidence. Never join skip halves across frames.
        if link is not None and link.key == "DOWN" and link.rows:
            def corroborate(late, name):
                early = link.rows[name]
                if early == "contradiction" or late == "contradiction":
                    return "contradiction"
                return "match" if early=="match" or late=="match" else "unverified"
            expected = corroborate(expected,"expected")
            above = corroborate(above,"above")
        self.adjacency_detail = {"expected": expected, "above": above, "below": below,
                                 "two_below": two_below, "skip_above": skip_above}
        if two_below == skip_above == "match":
            # Two independently observed row matches are positive skip
            # evidence even if the expected row cannot be contradicted.
            # Competing one-row matches make the destination ambiguous,
            # not a verified one-row move.
            if expected == "contradiction" and above != "match":
                self.adjacency_outcome = "verified_skip"
            else:
                self.adjacency_outcome = "suspected_skip"
        elif "contradiction" in (expected, above, below):
            self.adjacency_outcome = "contradiction"
        elif expected == above == "match":
            self.adjacency_outcome = "verified_one_row"
        elif expected == "match":
            self.adjacency_outcome = "adjacent_matched"
        else:
            self.adjacency_outcome = "unverified"

    def _mixed_down_titles(self, source, current):
        check = getattr(source, "mixed_fixed_titles", None)
        w = self._arrow_witness
        result = check(current, source_panes=w.source_panes if w else None) if check else ()
        return result if isinstance(result, tuple) and result in (
            ("same", "different"), ("different", "same")) else ()

    def _art_arrival_ready(self, point, candidate_identity, stationary):
        w = self._arrow_witness
        if (w is None or w.key != "DOWN" or w.first is None or w.identity is None
                or candidate_identity != w.identity or not w.valid or not w.jacket_continuous
                or w.jacket_first_sequence is None or w.jackets is None
                or w.jackets.outcome != "one_row" or w.down_status != "destination"
                or w.skip is not None or w.conflict is not None or not point.row_stable
                or not (stationary or point.tracking_identity == w.identity)
                or point.variant_anchor or w.source.variant_anchor):
            return False
        if (point.geometry != w.first.geometry or point.slot != w.first.slot
                or point.levels != w.first.levels or not _nontext_support(w.first.sig, point.sig)):
            return False
        # A possible alternate phase has weakened formerly contradictory
        # row text only to unknown. Keep one-row displacement evidence, but
        # require the ordinary independent title predicates for any save.
        if any(w.jackets.pairs[name].get("phase_ambiguity") for name in
               ("expected", "above", "below")):
            return False
        return not w.source.sig.same_song(point.sig)

    def step(self, ob, *, tracking=None, candidate_identity=None):
        guard(self.finished_reason is None, "route already finished")
        self.variant_authorized = False
        self.adjacency_unverified = False
        action = self.waiting
        if action != "DOWN":
            self.adjacency_outcome = "not_applicable"
            self.adjacency_detail = {}
        title_motion = getattr(self, "_next_title_motion", set())
        self._next_title_motion = set()
        earlier_motion = getattr(self, "_last_title_motion", set())
        stationary = getattr(self, "_next_titles_stationary", False)
        adjacent_consistent = getattr(self, "_next_adjacent_consistent", False)
        row_stable = getattr(self, "_next_row_stable", False)
        above_consistent = getattr(self, "_next_above_consistent", False)
        two_consistent = getattr(self, "_next_two_consistent", False)
        self._next_titles_stationary = self._next_adjacent_consistent = False
        self._next_row_stable = self._next_above_consistent = self._next_two_consistent = False
        if ob.kind == "folder":
            guard(self.last is not None and action == "DOWN",
                  "non-song selection before start or after horizontal move")
            guard(ob.geometry == self.last.geometry, "input geometry changed")
            self.adjacency_outcome = "folder_boundary"
            self.adjacency_detail = {}
            self.waiting, self.finished_reason = None, "folder_boundary"
            return False, None
        point = replace(self._point(ob), row_stable=row_stable,
                        tracking_identity=_tracking_identity(tracking) if _tracking_ready(tracking) else None,
                        adjacent_above=ob.adjacent_above if above_consistent else None,
                        adjacent_two_below=ob.adjacent_two_below if two_consistent else None)
        if (getattr(point.adjacent_below, "source_matches", None) is not None
                and not adjacent_consistent):
            # A useful-looking single frame is not independent evidence.
            point = replace(point, adjacent_below=None, adjacent_two_below=None)
        if self.last is not None:
            guard(point.geometry == self.last.geometry, "input geometry changed")
        w = self._arrow_witness
        if action not in (None, "DOWN") and w is not None:
            guard(w.quality_state not in ("pending","rejected"),
                  "unconfirmed destination image quality")
            # Independent last-save veto: never let an ordinary first
            # image followed by a coarse image pass an alternative direct,
            # tracked, or deadline-expired authorization path.
            from tools.select_collection_quality import center, detail_refinement
            if detail_refinement(center(ob), w.quality_source):
                w.quality_state = "rejected"
                w.quality_reason = "coarse_save_candidate"
                raise Halt("unconfirmed destination image quality: coarse save candidate")
            if w.quality_point is not None:
                guard(w.valid and w.static_failure is None and w.static_frames >= 3
                      and stationary and candidate_identity == w.identity,
                      "refined destination image quality not independently stable")
        if (action not in (None, "DOWN") and w is not None and (w.horizontal or w.quality_point is not None)
                and w.static_reference is not None and candidate_identity is not None
                and candidate_identity == w.identity and point.tracking_identity is None
                and w.static_failure is None and w.static_frames >= 3 and stationary
                and not point.variant_anchor and not w.source.variant_anchor):
            point = replace(point, static_arrival_identity=candidate_identity,
                            static_arrival_rows=w.horizontal_rows)
        link = self._arrival_link(point)
        # Reuse of an old track after an arrow is never a new selection.
        # The old pixels may remain during animation, but metadata must not
        # change under the same track ID.
        if action is not None and point.tracking_identity is not None and (
                point.tracking_identity == self.last.tracking_identity):
            guard(self.last.tracks(ob, tracking), "tracking identity reused after arrow")
        unchanged = action is not None and (
            self.last.unchanged(ob, self.variant_policy, tracking=tracking)
            or self.last.tracking_identity is not None
            and point.tracking_identity != self.last.tracking_identity
            and replace(self.last, tracking_identity=None).unchanged(ob, self.variant_policy))
        if unchanged and not (action == "DOWN" and w is not None and (w.skip or w.conflict is not None)):
            self._last_title_motion = earlier_motion | title_motion
            if action == "DOWN":
                self.adjacency_outcome = "no_movement"
                self.adjacency_detail = {}
                self.retain_down_row_witnesses(ob, tracking=tracking)
                if not self.last.down_evidence_unchanged(ob, tracking=tracking):
                    self.invalidate_down_evidence()
            return None  # Wait for change; do not repeat the previous arrow.
        guard(point.tracking_identity is None or
              point.tracking_identity not in self._used_tracking_identities,
              "tracking identity reused after arrow")
        if action in (None, "DOWN"):
            if self.mode == "all":
                guard(point.slot == 0, "All mode requires NOV at every song start")
            if action == "DOWN":
                # A different jacket is never sufficient evidence. Both title
                # panes must clearly change; a scroll or ambiguous title halts.
                detail = []
                tracked = (self.last.tracking_identity != point.tracking_identity
                           and (self.last.tracking_identity is not None or
                                getattr(self,"_last_titles_stationary",False))
                           and (point.tracking_identity is not None or stationary)
                           and not (self.last.variant_anchor or point.variant_anchor))
                for when, moving in (("before", earlier_motion), ("after", title_motion)):
                    if moving and not tracked:
                        detail.append(when + ": matching horizontal shift in " + ", ".join(sorted(moving)))
                different = self.last.sig.different_song(point.sig)
                ordinary_different = different
                adjacent = w.source.adjacent_below if w is not None and w.key == "DOWN" else self.last.adjacent_below
                self._assess_down_transition(point,tracked=tracked)
                art_ready = self._art_arrival_ready(point, candidate_identity, stationary)
                if self._arrow_witness and self._arrow_witness.skip:
                    raise Halt("song change uncertain; early adjacent rows show a two-row skip "
                               f"({self.adjacency_outcome})")
                if self._arrival_conflict or (self._arrow_witness and self._arrow_witness.conflict is not None):
                    self.adjacency_outcome = "contradiction"
                    raise Halt("song change uncertain; first and final row evidence conflict")
                if w is not None and w.down_provisional is not None:
                    # The driver skips stability credit for provisional
                    # frames. Defend the save gate as well: the ordinary
                    # late/direct fallback cannot bypass a missing or lost
                    # independent timely reference after a deferred departure.
                    if not w.arrived and w.link_reason != "arrival_expired":
                        self.adjacency_outcome = "unverified"
                        return None
                    guard(w.link_reason != "arrival_expired" and w.valid
                          and w.first is not None and w.identity is not None
                          and candidate_identity == w.identity,
                          "destination reference unestablished after provisional DOWN transition")
                linked_row = bool(link and link.key=="DOWN" and link.rows
                                  and link.rows["expected"] == link.rows["above"] == "match"
                                  and self.adjacency_detail["expected"] == self.adjacency_detail["above"] == "match")
                # Known row contradictions override the ordinary two-title
                # path. Missing or inconclusive evidence is not a conflict.
                guard(self.adjacency_outcome not in ("verified_skip", "suspected_skip", "contradiction"),
                      "song change uncertain; next song does not match the previous adjacent row"
                      + ({"verified_skip": "; verified two-row skip",
                          "suspected_skip": "; suspected two-row skip or competing rows",
                          "contradiction": "; observed row contradiction"}.get(
                              self.adjacency_outcome, "")))
                source_sig = w.source.sig if w is not None and w.key == "DOWN" else self.last.sig
                mixed_titles = self._mixed_down_titles(source_sig, point.sig)
                if mixed_titles:
                    self.adjacency_outcome = "mixed_titles"
                    self.adjacency_detail.update(left_title=mixed_titles[0],
                                                 right_title=mixed_titles[1])
                    # A transient split between left/right display may
                    # resolve. No save, new input, arrival re-arming or
                    # timeout extension while the old title is still visible.
                    return None
                if art_ready:
                    # Same-frame three-row displacement, independent fresh
                    # candidate, stable chart and no known text veto.
                    different = ordinary_different = True
                    self.adjacency_outcome = "verified_one_row"
                    self.adjacency_detail["art_evidence"] = "one_row"
                    detail = []
                if not different:
                    # Clipping alone is not measured motion, but absence of
                    # motion alone is not proof of song change. The narrow
                    # fallback requires continuous position evidence, two
                    # independently different title panes and a witnessed
                    # matching next row. No policy exception is used here.
                    diagnose = getattr(self.last.sig, "different_song_reason", None)
                    if diagnose is not None:
                        diagnostic = diagnose(point.sig)
                    else:
                        diagnostic = ""
                    check = getattr(adjacent, "clipped_transition_reason", None)
                    pinned = stationary and getattr(self, "_last_titles_stationary", False)
                    if not detail and (pinned or tracked) and check is not None:
                        reason = check(self.last.sig, point.sig, tracked=tracked, linked_row=linked_row)
                        different = reason is None
                        if reason:
                            detail.append(reason)
                    if not different:
                        if diagnostic:
                            detail.append(diagnostic)
                        if pinned:
                            detail.append("title positions held in consecutive observations")
                        elif tracked:
                            detail.append("continuous title tracking established")
                        else:
                            detail.append("stationary title positions not established")
                        if check is None:
                            detail.append("adjacent row unverified")
                guard(different and not detail,
                      "song change uncertain (both titles not independently different)"
                      + ("; " + "; ".join(detail) if detail else ""))
                guard(not any(p.sig.same_song(point.sig) for p in self.starts),
                      "returned to an earlier song")
                if adjacent is not None and getattr(adjacent, "compare_row", None) is None:
                    # Explicit older/mock adjacent signatures retain their
                    # previous match requirement.
                    guard(adjacent.same_song(point.sig),
                          "next song does not match the previous adjacent row")
                elif not ordinary_different:
                    # Clipped-title proof requires a matching row, not merely
                    # the absence of a contradiction.
                    guard(adjacent is not None and (linked_row or adjacent.same_song(point.sig, tracked=tracked))
                          and point.row_stable,
                          "next song does not match the previous adjacent row")
                    self.adjacency_unverified = self.adjacency_outcome != "verified_one_row"
                else:
                    self.adjacency_unverified = self.adjacency_outcome != "verified_one_row"
            self.starts.append(point)
            self.visited = {}
            self._lineage_complete = not point.variant_anchor
            self._last_title_motion = title_motion
        else:
            expected = self.last.slot + (1 if action == self.up else -1)
            guard(point.slot == expected,
                  f"unexpected difficulty after {action}: expected {expected}, got {point.slot}")
            guard(self.last.levels == point.levels,
                  "song or level list changed during difficulty movement; level list differs")
            intervals = w.horizontal_intervals if w is not None else None
            if intervals is not None and intervals.echo_conflict is not None:
                # Every endpoint authorization path must honor negative
                # evidence already observed in the same operation. No
                # direct/tracked comparison or later fresh frame clears it.
                w.link_reason = "readable_source_echo_conflict"
                raise Halt("horizontal source echo continuity lost: " +
                           intervals.echo_conflict["failure"])
            if (w is not None and w.horizontal and w.static_reference is not None
                    and candidate_identity is not None and candidate_identity == w.identity
                    and (w.static_failure is not None or not w.valid)):
                moving_proof = (point.tracking_identity == w.identity and w.valid
                                and (w.static_frames < 2 or w.source.sig.same_song(w.first.sig)))
                if not moving_proof:
                    w.link_reason = "stationary_arrival_lost"
                    raise Halt("stationary arrival proof lost: " + (w.static_failure or "destination continuity lost"))
            direct = same_song = self.last.sig.same_song(point.sig)
            if w is not None and w.reset_quality_fade_seen:
                guard(direct and w.quality_point is not None and w.reset_source_continuous,
                      "refined direct reset not independently confirmed")
            tracked = (self.last.tracking_identity != point.tracking_identity
                       and (self.last.tracking_identity is not None or
                            getattr(self,"_last_titles_stationary",False))
                       and (point.tracking_identity is not None or stationary)
                       and not (self.last.variant_anchor or point.variant_anchor))
            if not same_song and tracked:
                compare = getattr(self.last.sig, "tracked_song_matches", None)
                same_song = bool(compare and compare(point.sig))
            bridged = bool(link and link.key==action and link.horizontal)
            if self._arrow_witness is not None:
                if self._arrow_witness.link_reason == "linked" and not bridged:
                    self._arrow_witness.link_reason = "final_track_or_rows_unverified"
                self._arrow_witness.decision = dict(
                    direct=bool(direct), tracked=bool(same_song) if tracked and not direct else None,
                    tracked_eligible=bool(tracked), bridge=bridged,
                    chained_bridge=bool(bridged and w.horizontal_intervals is not None
                                        and w.horizontal_intervals.chained),
                    stationary_bridge=bool(bridged and point.static_arrival_identity is not None),
                    stationary_failure=w.static_failure if w else None)
            same_song = same_song or bridged
            self._lineage_complete &= bridged and not (self.last.variant_anchor or point.variant_anchor)
            crossing = self._crossing_anchors(point, action)
            if not same_song or crossing:
                # A configured, already verified crossing cannot silently
                # fall back to ordinary similarity after losing its reference.
                authorized = not title_motion and self._authorize_crossing(point, action)
                guard(authorized,
                      "song or level list changed during difficulty movement; "
                      + ("observed title motion: " + ", ".join(sorted(title_motion))
                         if title_motion else "same song unverified; approval not applicable"
                         if {self.last.slot, point.slot} != {2, 3} else self._variant_reason(ob)))
                self.variant_authorized = not same_song
            if action == self.back:
                previous = self.visited.get(point.slot)
                guard(previous is not None, "return did not match an earlier checked chart")
                compare = getattr(previous.sig, "tracked_chart_matches", None)
                returned = (tracked and not previous.variant_anchor
                            and compare and compare(point.sig)
                            and previous.geometry == point.geometry
                            and previous.slot == point.slot and previous.levels == point.levels)
                if not returned and self._lineage_complete:
                    # Every edge since the first saved slot has independently
                    # matched all three text panes across the actual key.
                    # Retain the historic chart's image, all level/slot
                    # evidence and geometry checks; only its stale phase
                    # comparison is supplied by the verified chain.
                    returned = (not previous.variant_anchor and not point.variant_anchor
                                and previous.geometry==point.geometry
                                and previous.slot==point.slot and previous.levels==point.levels
                                and _nontext_support(previous.sig,point.sig))
                if not returned:
                    # The prior slot's track is historic only; recheck the
                    # actual chart, never reuse its tracking identity.
                    replace(previous, tracking_identity=None).require_unchanged(
                        ob, self.variant_policy, "return did not match an earlier checked chart")
            self._last_title_motion = earlier_motion | title_motion
        saving = action != self.back
        if saving:
            self.visited[point.slot] = point
        top = 2 if point.levels[3] is None else 3
        if self.mode == "all" and saving and point.slot < top:
            key = self.up
        elif len(self.starts) >= self.limit:
            key = None
        elif self.mode == "all" and point.slot > 0:
            key = self.back
        else:
            key = "DOWN"
        self.waiting, self.last = key, point
        self._arrow_witness = None
        if point.tracking_identity is not None:
            self._used_tracking_identities.append(point.tracking_identity)
        if point.static_arrival_identity is not None:
            self._used_tracking_identities.append(point.static_arrival_identity)
        self._last_titles_stationary = stationary
        if key is None:
            self.finished_reason = "count_limit"
        return saving, key


class _Stability:
    """Consecutive observations; compare against both first and previous."""

    def __init__(self, settle, variant_policy=None):
        self.seconds = settle
        self.variant_policy = variant_policy
        self.reset()

    def reset(self):
        self.first = self.previous = None
        self.start = self.last = None
        self.count = 0
        self.title_motion = set()
        self.anchor = False
        self.titles_stationary = self.adjacent_consistent = False
        self.row_stable = self.above_consistent = self.two_consistent = False
        self.tracking_identity = None

    @staticmethod
    def _same_row(a, b):
        check = getattr(a, "same_position", None)
        return bool(check and check(b))

    def push(self, ob, at, *, assessed_anchor=None, tracking=None):
        anchor = (bool(self.variant_policy and self.variant_policy.establishes(ob))
                  if assessed_anchor is None else assessed_anchor)
        # Every fresh frame in an approved window must independently match.
        # A similar but unapproved sample cannot contribute to an approved
        # window; nor can two approved samples at different text positions.
        valid_interval = self.first is not None and 0 < at-self.last <= .40
        tracking_id = _tracking_identity(tracking)
        bridge = (valid_interval and _tracking_continuous(tracking)
                  and self.tracking_identity == tracking_id and not anchor and not self.anchor
                  and _same_selection_geometry(self.previous, ob)
                  and _same_selection_geometry(self.first, ob)
                  and _nontext_support(self.previous.sig, ob.sig)
                  and _nontext_support(self.first.sig, ob.sig))
        compatible = valid_interval and (
            bridge or self.previous.stable_with(ob) and self.first.stable_with(ob))
        if tracking is not None and (not _tracking_continuous(tracking)
                                     or self.tracking_identity != tracking_id):
            compatible = False
        moving = set()
        if compatible and ob.kind == "song":
            for earlier in (self.first, self.previous):
                moving.update(_text_motion(earlier.sig, ob.sig))
        if not compatible or anchor != self.anchor or (anchor and moving):
            self.reset()
            self.first, self.start, self.anchor = ob, at, anchor
            self.tracking_identity = tracking_id
            check = getattr(ob.sig, "stationary_title_positions", None)
            self.titles_stationary = bool(ob.kind == "song" and check and check(ob.sig))
            adjacent = getattr(ob, "adjacent_below", None)
            check = getattr(adjacent, "source_matches", None)
            self.adjacent_consistent = bool(
                self.titles_stationary and check and check(ob.sig, ob.sig, adjacent))
            row = getattr(ob.sig, "row", None)
            above = getattr(ob, "adjacent_above", None)
            two = getattr(ob, "adjacent_two_below", None)
            self.row_stable = self._same_row(row, row)
            self.above_consistent = self._same_row(above, above)
            self.two_consistent = self._same_row(two, two)
        elif ob.kind == "song":
            # Only matching shifts across distinct fresh acquisitions in the
            # same stability window are observed motion. A static edge-heavy
            # title remains mere clipping risk, never proof of movement.
            self.title_motion.update(moving)
            for earlier in (self.first, self.previous):
                if self.titles_stationary:
                    self.titles_stationary = earlier.sig.stationary_title_positions(ob.sig)
                row_a, row_b = getattr(earlier.sig, "row", None), getattr(ob.sig, "row", None)
                art = getattr(row_a, "same_art", None)
                row_same = bool(art and art(row_b)) if bridge else self._same_row(row_a, row_b)
                if self.adjacent_consistent:
                    self.adjacent_consistent = (
                        row_same and self._same_row(earlier.adjacent_below, getattr(ob, "adjacent_below", None))
                        if bridge else earlier.adjacent_below.source_matches(
                            earlier.sig, ob.sig, getattr(ob, "adjacent_below", None)))
                self.row_stable &= row_same
                self.above_consistent &= self._same_row(getattr(earlier, "adjacent_above", None),
                                                        getattr(ob, "adjacent_above", None))
                self.two_consistent &= self._same_row(getattr(earlier, "adjacent_two_below", None),
                                                      getattr(ob, "adjacent_two_below", None))
        self.previous, self.last = ob, at
        self.count += 1
        return (self.count >= 3 and at-self.start >= self.seconds
                and (tracking is None or _tracking_ready(tracking)
                     and (not anchor or not bool(getattr(tracking, "moving", False)))))


class Walk:
    """Drive a Route from fresh samples using injected callbacks.

    save(ob) -> 'saved' or 'duplicate' (or (status, path)); no callback
    return other than an explicit durable outcome permits a key.  After
    save/return, a later acquisition strictly newer than operation completion
    must corroborate the last selection before tap(key) is invoked once.
    """

    def __init__(self, route, now, *, log=lambda msg: None,
                 clock=time.monotonic, settle=.60):
        guard(isfinite(now) and settle >= .60, "invalid start time/stability window")
        self.route, self.clock, self.log = route, clock, log
        self.started_at = now
        self.last_frame = now
        self.deadline = now + 8.0
        self.pending = None
        self._after = now
        self._identity = None
        self._geometry = None
        self._stable = _Stability(settle, route.variant_policy)
        self._last_unknown = ""
        self._waiting_reference = False
        self.done = False
        self.reason = None
        self.completed = False
        self.saved = self.duplicates = 0
        self.last_confirmed = None
        self.adjacency_warnings = 0
        self.last_key = None
        self._row_logged = None
        self._tracking_required = False
        self._initial_track_identity = None
        self._initial_continuity = False

    @property
    def songs(self):
        # A route's starts can temporarily include a failed save; only count
        # songs that have a durable result, never a folder/failed first save.
        return self.last_confirmed.song_number if self.last_confirmed else 0

    @property
    def stable_frames(self):
        return self._stable.count

    @property
    def stable_since(self):
        return self._stable.start

    def stop(self, reason):
        if not self.done:
            self.pending = None
            self.route.waiting = None
            self.route.finished_reason = "stopped"
            self._stable.reset()
            self.reason, self.done = str(reason), True
            self.log(f"[STOP] {self.reason}; songs={self.songs}, saved={self.saved}, "
                     f"duplicates={self.duplicates}; 手動で位置を確認して再開してください")
        return self.reason

    def _halt(self, reason):
        self.stop(reason)
        raise Halt(reason)

    def _finish(self, reason):
        self.pending = None
        self._stable.reset()
        self.reason, self.done, self.completed = reason, True, True
        message = "フォルダ境界を検出" if reason == "folder_boundary" else "指定曲数に到達"
        self.log(f"[DONE] {message}; songs={self.songs}, saved={self.saved}, "
                 f"duplicates={self.duplicates}")

    def check(self, now=None):
        if self.done:
            return False
        now = self.clock() if now is None else now
        if now - self.last_frame > 1.2:
            self._halt("video stalled; no retry")
        if now > self.deadline:
            if self._last_unknown:
                self._halt("selection indeterminate; " + self._last_unknown)
            self._halt("timeout waiting for verified selection/change; no retry")
        return True

    def disconnect(self, now=None):
        if not self.done:
            self._halt("capture disconnected; explicit restart required")

    def _fresh(self, generation, sequence, timestamp, now):
        guard(generation is not None and type(sequence) is int and sequence >= 0
              and type(timestamp) in (int, float) and isfinite(timestamp)
              and timestamp <= now + .000001,
              "invalid acquisition identity/time")
        previous = self._identity
        if previous is not None:
            old_gen, old_seq, old_at = previous
            guard(generation == old_gen, "capture generation changed")
            if sequence == old_seq:
                guard(timestamp == old_at, "cached acquisition identity changed")
                return False
            guard(sequence > old_seq and timestamp > old_at,
                  "capture sequence/time regressed")
        # Never count a frame cached before the explicit start gesture.
        if timestamp <= self.started_at:
            return False
        self._identity = generation, sequence, timestamp
        if now - timestamp > .35:
            self.route.break_horizontal_echo_history()
            self._stable.reset()
            return False
        self.last_frame = timestamp
        return True

    def begin_checkpoint(self, generation, sequence, timestamp, now):
        """Admit a verification-only publication while a write is pending."""
        guard(self.route.waiting is not None and self._fresh(generation, sequence, timestamp, now),
              "invalid save checkpoint")

    def require_pending(self, ob, tracking, *, checkpoint):
        if checkpoint:
            # Continuity suffices only for evidence that cannot send a key.
            guard(self.pending is not None and self.route.last.tracks(ob, tracking, checkpoint=True),
                  "selection tracking lost at save checkpoint")
        if not checkpoint or self.route.last.variant_anchor:
            self.route.last.require_unchanged(ob, self.route.variant_policy,
                  "selection or approved variant evidence changed after save/before arrow",
                  tracking=tracking)
        if self.pending == "DOWN":
            self.route.require_down_evidence(ob,
                  "adjacent row or title position changed after save/before arrow",
                  tracking=tracking, checkpoint=checkpoint)

    def restart_stationary_window(self, identity):
        """Discard provisional credit when the driver proved the original position."""
        guard(self.pending is None and self._stable.tracking_identity in (None,identity),
              "cannot replace a committed or different track")
        self._stable.reset()
        self._tracking_required = False
        if self.route.last is None:
            self._initial_track_identity = None
            self._initial_continuity = False

    def frame(self, ob, *, generation, sequence, timestamp, save, tap, now=None, tracking=None,
              checkpoint=False, candidate_identity=None):
        now = self.clock() if now is None else now
        if not self.check(now):
            return
        try:
            # Source/geometry change must halt even when classification fails.
            # Acquisition-token duplicates are ignored, not stability samples.
            if not self._fresh(generation, sequence, timestamp, now):
                return
            if ob.geometry is not None:
                guard(self._geometry is None or self._geometry == ob.geometry,
                      "input geometry changed")
                self._geometry = ob.geometry
            if ob.kind not in ("song", "folder"):
                self._stable.reset()
                if self.pending is None:
                    self._tracking_required = False
                self._last_unknown = ob.reason or "unknown screen"
                guard(not self._waiting_reference, "selection lost while awaiting approved reference")
                guard(self.pending is None, "selection lost before arrow")
                return
            self._last_unknown = ""
            if tracking is not None:
                self._tracking_required = True
            if self._tracking_required and ob.kind == "song":
                guard(tracking is not None, "continuous title tracking lost")
                if self.route.last is None:
                    identity = _tracking_identity(tracking)
                    if self._initial_track_identity is None:
                        self._initial_track_identity = identity
                    else:
                        guard(identity == self._initial_track_identity
                              and (not self._initial_continuity or _tracking_continuous(tracking)),
                              "initial selection tracking lost; explicit restart required")
                    self._initial_continuity |= _tracking_continuous(tracking)
            if checkpoint:
                self.require_pending(ob, tracking, checkpoint=True)
                return
            if self.pending is not None:
                self.require_pending(ob, tracking, checkpoint=False)
                # Timestamp, not merely a distinct token, must be later than
                # the completion of the save/check that caused this key.
                if timestamp <= self._after:
                    return
                current = self.clock()
                if current - timestamp > .35:
                    return
                self.check(current)
                key = self.pending
                self.pending = None
                tap(key)  # one attempt; exceptions never schedule a retry
                self.last_key = key
                # A new slot/row must establish its own proof. A short,
                # static destination need not inherit the previous track.
                self._tracking_required = False
                if key == "DOWN":
                    self.route.adjacency_outcome = "unverified"
                    self.route.adjacency_detail = {}
                    self._row_logged = None
                self.log(f"[KEY] {key}")
                self._stable.reset()
                self._after = self.clock()
                self.deadline = self._after + 5.0
                return
            # After a horizontal key, do not retain an anchor that is still
            # visible but has lost its evidence while awaiting the next slot.
            last = self.route.last
            if last is not None and self.route.waiting == "DOWN":
                # Fresh same-source observations still must preserve optional
                # row witnesses, even before the new selection stabilizes.
                old_visible = (last.unchanged(ob, self.route.variant_policy, tracking=tracking)
                               or last.tracking_identity is not None
                               and replace(last, tracking_identity=None).unchanged(ob, self.route.variant_policy))
                if old_visible:
                    self.route.retain_down_row_witnesses(ob, tracking=tracking)
                    if getattr(last.adjacent_below, "source_matches", None) and not (
                            last.down_evidence_unchanged(ob, tracking=tracking)):
                        self.route.invalidate_down_evidence()
            if (last is not None and last.variant_anchor and ob.kind == "song"
                    and ob.slot == last.slot
                    and self.route.waiting in (self.route.up, self.route.back)):
                replace(last, tracking_identity=None).require_unchanged(ob, self.route.variant_policy,
                      "approved variant evidence lost while awaiting movement")
            if timestamp <= self._after:
                return
            assessment = None
            assess = getattr(self.route.variant_policy, "assess", None)
            if (assess is not None and ob.kind == "song" and
                    self.route._crossing_anchors(Point.from_observation(ob), self.route.waiting)):
                assessment = assess(ob)
                if not assessment.approved and assessment.trackable:
                    # No stable-time credit, no durable capture and no key
                    # while the independently tracked title is off reference.
                    # The existing movement deadline is never extended.
                    self._stable.reset()
                    if not self._waiting_reference:
                        self.log("[WAIT] " + assessment.reason)
                    self._waiting_reference = True
                    self._last_unknown = "timeout awaiting reference position; " + assessment.reason
                    return
                if self._waiting_reference:
                    guard(assessment.approved,
                          "approved reference tracking lost; " + assessment.reason)
            elif self._waiting_reference:
                self._halt("expected slot/reference tracking lost while waiting")
            if not self._stable.push(ob, timestamp,
                    assessed_anchor=None if assessment is None else assessment.approved,
                    tracking=tracking if ob.kind == "song" else None):
                if assessment is not None:
                    self._last_unknown = ("timeout waiting for continuous approved stability"
                        if assessment.approved else "timeout waiting for reference; " + assessment.reason)
                return
            current = self.clock()
            if current - timestamp > .35:
                self._stable.reset()
                return
            self.route._next_title_motion = self._stable.title_motion.copy()
            self.route._next_titles_stationary = self._stable.titles_stationary
            self.route._next_adjacent_consistent = self._stable.adjacent_consistent
            self.route._next_row_stable = self._stable.row_stable
            self.route._next_above_consistent = self._stable.above_consistent
            self.route._next_two_consistent = self._stable.two_consistent
            try:
                if self.route._arrow_witness is not None:
                    self.route._arrow_witness.settled_at = timestamp
                result = self.route.step(ob, tracking=tracking if ob.kind == "song" else None,
                                         candidate_identity=candidate_identity)
            finally:
                outcome = self.route.adjacency_outcome
                if outcome != "not_applicable" and outcome != self._row_logged:
                    self._row_logged = outcome
                    detail = " ".join(f"{k}={v}" for k,v in self.route.adjacency_detail.items())
                    self.log(f"[ROW] frame={sequence} outcome={outcome} {detail}".rstrip())
            if result is None:
                return
            self._waiting_reference = False
            self.route.last_checked_frame = (sequence,timestamp)
            saving, key = result
            if self.route.adjacency_unverified:
                self.adjacency_warnings += 1
                self.log("[REVIEW] 隣接行の同一性は未照合。飛ばし/網羅の有無は要確認")
            if saving:
                outcome = save(ob)
                if isinstance(outcome, tuple) and len(outcome) == 2:
                    status, path = outcome
                else:
                    status, path = outcome, None
                guard(status in ("saved", "duplicate"),
                      "save did not confirm a durable capture/duplicate")
                self.saved += int(status == "saved")
                self.duplicates += int(status == "duplicate")
                self.last_confirmed = Confirmed(len(self.route.starts), ob.slot,
                                                tuple(ob.levels), status, path, sequence, timestamp)
                self.log(f"[{status.upper()}] song={self.songs}, slot={SLOTS[ob.slot]}")
            if self.done:  # Callback may explicitly request a stop.
                return
            self._stable.reset()
            self._after = self.clock()
            if key is None:
                self._finish(self.route.finished_reason)
                return
            self.pending = key
            self.deadline = self._after + 2.0
            self.log(f"[WAIT] 次の新しい選曲フレームで {key} の前提を再確認")
        except (Exception, KeyboardInterrupt) as exc:
            self.stop("Ctrl+C" if isinstance(exc, KeyboardInterrupt) else str(exc))
            raise


class Win:
    """Opt-in x64 Windows foreground adapter, exclusively extended arrows.

    No focus manipulation, selection/decision/purchase keys, or retries of
    key-down. Always attempt key-up even if key-down/hold was interrupted.
    Windows SendInput is system-global; checking the foreground reduces but
    cannot atomically eliminate the race with a separate app stealing focus.
    """

    F8, F9 = 0x77, 0x78

    def __init__(self):
        guard(os.name == "nt", "Windows input adapter is Windows-only")
        import ctypes as c
        from ctypes import wintypes as w

        self.c = c
        self.dword = w.DWORD
        self.u = c.WinDLL("user32", use_last_error=True)
        self.k = c.WinDLL("kernel32", use_last_error=True)

        class Key(c.Structure):
            _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                        ("stamp", w.DWORD), ("extra", c.c_size_t)]

        class Mouse(c.Structure):
            _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD),
                        ("flags", w.DWORD), ("stamp", w.DWORD), ("extra", c.c_size_t)]

        class Payload(c.Union):
            _fields_ = [("ki", Key), ("mi", Mouse)]

        class Input(c.Structure):
            _fields_ = [("kind", w.DWORD), ("data", Payload)]

        self.Input = Input
        guard(c.sizeof(Input) == 40, "x64 Windows required")

        def api(f, result, *types):
            f.restype, f.argtypes = result, types

        api(self.u.GetForegroundWindow, w.HWND)
        api(self.u.GetWindowThreadProcessId, w.DWORD, w.HWND, c.POINTER(w.DWORD))
        api(self.u.GetAsyncKeyState, c.c_short, c.c_int)
        api(self.u.SendInput, w.UINT, w.UINT, c.POINTER(Input), c.c_int)
        api(self.k.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        api(self.k.QueryFullProcessImageNameW, w.BOOL, w.HANDLE, w.DWORD,
            w.LPWSTR, c.POINTER(w.DWORD))
        api(self.k.CloseHandle, w.BOOL, w.HANDLE)
        api(self.k.CreateMutexW, w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
        self.target = None
        self._image_path = None
        self.last_tap_receipt = None

    @contextmanager
    def exclusive(self):
        """Reserve the live controller across output directories in this Windows session."""
        self.c.set_last_error(0)
        handle = self.k.CreateMutexW(None, False, r"Local\sdvx_helper.select_collection")
        error = self.c.get_last_error()
        guard(handle, "cannot reserve live controller")
        try:
            guard(error != 183, "another live controller is already running")
            yield
        finally:
            self.k.CloseHandle(handle)

    def pressed(self, vk):
        return bool(self.u.GetAsyncKeyState(vk) & 0x8000)

    def foreground(self):
        hwnd = self.u.GetForegroundWindow()
        pid = self.dword()
        if not hwnd or not self.u.GetWindowThreadProcessId(hwnd, self.c.byref(pid)):
            return None
        return hwnd, pid.value

    def process_path(self, pair):
        h = self.k.OpenProcess(0x1000, False, pair[1])
        guard(h, "cannot verify foreground process")
        try:
            buf = self.c.create_unicode_buffer(32768)
            n = self.dword(len(buf))
            guard(self.k.QueryFullProcessImageNameW(h, 0, buf, self.c.byref(n)),
                  "cannot verify foreground process executable")
            return buf.value
        finally:
            self.k.CloseHandle(h)

    def arm(self):
        guard(self.target is None, "already armed; restart explicitly")
        guard(self.pressed(self.F8), "explicit F8 press required")
        pair = self.foreground()
        guard(pair is not None, "no foreground game window")
        image_path = self.process_path(pair)
        guard(Path(image_path).name.casefold() == "sv6c.exe",
              "expected foreground sv6c.exe; no input sent")
        self.target = pair
        self._image_path = image_path
        try:
            self.check()
        except BaseException:
            self.disarm()
            raise

    def disarm(self):
        self.target = self._image_path = None

    def _check_target(self):
        guard(not self.pressed(self.F9), "F9 stop")
        guard(self.target is not None and self.foreground() == self.target,
              "game lost focus")

    def check(self):
        self._check_target()
        guard(not any(self.pressed(v) for v in (0x10, 0x11, 0x12, 0x5B, 0x5C,
                                                 0x25, 0x26, 0x27, 0x28)),
              "arrow or modifier held; stop and restart")

    def tap(self, key):
        """Request one arrow, retaining a local API receipt even on failure.

        The receipt is memory-only. Callers may record it after tap returns
        or raises, never during the key-down interval. A successful API
        return is not proof that the game consumed the event.
        """
        begun = time.monotonic()
        receipt = {"key": key, "status": "stopped", "started_at": begun,
                   "press": {"attempted": False, "status": "not_attempted",
                             "at_ms": None, "completed_ms": None, "error": None},
                   "release_attempts": [], "requested_hold_ms": HOLD_MS.get(key),
                   "hold_ns": None, "hold_ms": None,
                   "error": None, "reason": None}
        self.last_tap_receipt = receipt

        def elapsed_ms():
            return (time.monotonic() - begun) * 1000

        def emit(up):
            if up:
                event = {"attempted": False, "status": "not_attempted",
                         "at_ms": None, "completed_ms": None, "error": None}
                receipt["release_attempts"].append(event)
            else:
                event = receipt["press"]
            try:
                inp = self.Input()
                inp.kind = 1
                inp.data.ki.scan = scan
                inp.data.ki.flags = 0x0008 | 0x0001 | (0x0002 if up else 0)
                # Mark API invocation, rather than claiming an event merely
                # because the caller requested one.
                event["at_ms"] = elapsed_ms()
                event["at"] = begun + event["at_ms"]/1000
                event["attempted"] = True
                event["status"] = "unknown"
                accepted = self.u.SendInput(1, self.c.byref(inp), self.c.sizeof(inp)) == 1
                event["status"] = "accepted" if accepted else "rejected"
                return accepted
            except BaseException as exc:
                event["error"] = type(exc).__name__
                raise
            finally:
                event["completed_ns"] = time.perf_counter_ns()
                event["completed_ms"] = elapsed_ms()
                event["completed_at"] = begun + event["completed_ms"]/1000

        try:
            guard(key in ARROWS, "only DOWN/LEFT/RIGHT are supported")
            self.check()
            guard(not self.pressed(self.F8), "release F8 before sending arrows")
            guard(self.process_path(self.target) == self._image_path,
                  "foreground process identity changed")
            # Recheck actual focus immediately before emitting a key-down.
            self.check()
            guard(not self.pressed(self.F8), "F8 held")
            scan = ARROWS[key]

            try:
                guard(emit(False), "arrow press rejected")
                time.sleep(HOLD_MS[key] / 1000)
            finally:
                try:
                    released = emit(True)
                except BaseException:
                    # Even an interrupted release gets one more release
                    # attempt, never another press.
                    emit(True)
                    raise
                if not released:
                    guard(emit(True), "key release failed; release manually and stop")
            self._check_target()
            receipt["status"] = "completed"
        except BaseException as exc:
            receipt["error"] = type(exc).__name__
            if isinstance(exc, Halt):
                receipt["reason"] = str(exc)
            raise
        finally:
            # Elapsed adapter-side interval between acknowledged API
            # events; no claim about hardware/game consumption or motion.
            press = receipt["press"]
            if press["status"] == "accepted" and press.get("completed_ns") is not None:
                for release in receipt["release_attempts"]:
                    if release["status"] == "accepted" and release.get("completed_ns") is not None:
                        receipt["hold_ns"] = max(0, release["completed_ns"] - press["completed_ns"])
                        receipt["hold_ms"] = receipt["hold_ns"] / 1_000_000
                        break
