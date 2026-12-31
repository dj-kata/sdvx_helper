"""Bounded, offline-only comparison of the same acquisition stream.

No game, receiver, Recorder.record, catalog writes or actual tap callback is
available to the replay. Missing post-stop frames are never extrapolated.
"""
from copy import copy, deepcopy
from dataclasses import dataclass, replace
from math import isfinite
from time import perf_counter

from tools.select_collection_capture import apply_region
from tools.select_collection_route import Halt, Point, SLOTS, _Stability
from tools.select_collection_start import InitialSelection
from tools.select_collection_panes import compare_panes

MAX_FRAMES = 64
MAX_PIXELS_BYTES = 320 * 1024 * 1024


def successful_release(receipt, pre=None):
    """Only a normal accepted press and a single accepted release count."""
    if not isinstance(receipt, dict):
        return None
    press = receipt.get("press") or {}
    releases = receipt.get("release_attempts") or ()
    if (receipt.get("status") != "completed" or receipt.get("error") is not None
            or press.get("status") != "accepted" or press.get("attempted") is not True
            or press.get("error") is not None or len(releases) != 1
            or releases[0].get("status") != "accepted" or releases[0].get("attempted") is not True
            or releases[0].get("error") is not None):
        return None
    times = (receipt.get("started_at"), press.get("at"), press.get("completed_at"),
             releases[0].get("at"), releases[0].get("completed_at"))
    if (not all(type(x) in (int,float) and isfinite(x) for x in times)
            or any(a>b for a,b in zip(times,times[1:]))
            or pre is not None and times[1]<pre):
        return None
    return times[-1]


@dataclass
class Acquisition:
    sample: object
    now: float
    image: object
    observation: object = None
    processed_at: float | None = None
    decision_at: float | None = None
    gap_verified: bool = True
    passive_completed_at: float | None = None


def _catalog_snapshot(recorder):
    """Copy the pre-operation read-only index, never use post-save entries."""
    source = getattr(recorder, "catalog", None)
    if source is None or not hasattr(source, "_index"):
        return None
    c = copy(source)
    c._index = {k: tuple(v) for k, v in source._index.items()}
    c._recapture_index = {k: tuple(v) for k, v in source._recapture_index.items()}
    c.paths, c.issues, c.progress = list(source.paths), [], dict(source.progress)
    c._status = lambda *_: None
    return c


def snapshot_walk(walk):
    # Snapshot once, after key release. Preserve immutable observation
    # objects and copy their mutable route containers independently.
    # Never copy or invoke the real logging, clock, receiver or key adapter.
    memo = {id(walk.clock): walk.clock, id(walk.log): walk.log}
    if walk.route.variant_policy:
        memo[id(walk.route.variant_policy)] = walk.route.variant_policy
    return deepcopy(walk, memo)


class _SplitStability(_Stability):
    """One window for an offline split profile's strict Walk and report.

    The unchanged Walk still checks every eligible publication against the
    same first/previous images, tracking and approved reference. Gate only
    the stability credit, not the arrival/continuity checks preceding it.
    The duration is checked here on the original acquisition clock (no
    rounding or subtraction cancellation at large monotonic origins).
    """
    def __init__(self, settle, variant_policy):
        self.settle = settle
        self.eligible = False
        self.current_identity = None
        self.last_push = None
        super().__init__(0., variant_policy)

    def reset(self):
        super().reset()
        self.bound_identity = None
        self.completed_at = None

    def push(self, ob, at, *, assessed_anchor=None, tracking=None):
        if not self.eligible:
            self.reset()
            return False
        if self.bound_identity != self.current_identity:
            self.reset()
        # The base verifies >=3 distinct, compatible frames and the
        # current tracking/anchor proof. The split profile owns its clock.
        strict = super().push(ob, at, assessed_anchor=assessed_anchor, tracking=tracking)
        self.bound_identity = self.current_identity
        complete = strict and at >= self.start + self.settle
        if complete:
            if self.completed_at is None:
                self.completed_at = at
        else:
            self.completed_at = None
        # Walk resets its window after completing a route (also returns and
        # duplicates). Preserve the current-frame measurements, not a proof
        # that could subsequently be used for a different publication.
        self.last_push = (self.start, self.completed_at, self.count)
        return complete


class OfflineRouteReplay:
    """Apply the existing, unmodified decision machinery to a private Walk.

    B changes only the arrival origin. C/D may bind detailed evidence
    after a local candidate has been independently found; the model still
    enforces its candidate deadline and all hard stops. The only relaxed
    parameter is the hypothetical stable duration, never minimum frames.
    """
    def __init__(self, snapshot, t_up, *, candidate_window=.40, settle=.60, split=False,
                 duplicate_check=None):
        self.now = snapshot._after
        self.walk = snapshot_walk(snapshot)
        self.walk.clock = lambda: self.now
        self.walk.log = lambda *_: None
        if split:
            self.walk._stable = _SplitStability(settle, self.walk.route.variant_policy)
        else:
            self.walk._stable.seconds = settle
        self.witness = self.walk.route._arrow_witness
        self.witness.comparison_arrival_origin = t_up
        # Split profiles enforce the early local deadline independently,
        # then allow complete recognition to bind within the unchanged 5s
        # operation bound. No source, interval or raw-quality guard changes.
        self.witness.comparison_arrival_window = 5.0 if split else candidate_window
        self.track = None
        self.confirmed = self.captured = self.returned = False
        self.stable_started_at = self.stable_completed_at = None
        self.stable_frames = 0
        self.post_capture_confirmed_at = None
        self.post_route_confirmed_at = None
        self.terminal = None
        self.first_candidate = None
        self.duplicate_check = duplicate_check
        self.duplicate_status = None
        self.split, self.candidate_window = split, candidate_window
        self.t_up = t_up
        self.local_at = None

    def _would_capture(self, ob):
        # This is a hypothetical result only; no persisted path returned.
        if self.track is not None:
            self.track.check_deadline(self.now)
        if self.duplicate_check is None:
            raise Halt("duplicate_evidence_unavailable")
        self.duplicate_status = self.duplicate_check(ob)
        self.confirmed = True
        self.captured = self.duplicate_status == "saved"
        self.stable_started_at = self.walk.stable_since
        self.stable_completed_at = (self.walk._stable.completed_at if self.split
                                    else self.current_at)
        self.stable_frames = self.walk.stable_frames
        return self.duplicate_status

    @staticmethod
    def _no_tap(key):
        raise Halt("shadow_must_not_send")

    def process(self, acquisition, local, *, split_fresh=True, split_quality_pending=False):
        from tools.select_collection_shadow import Proof
        def report(**fields):
            # Split facts are the actual Walk window, not a second elapsed
            # time estimate in ShadowComparison.
            return Proof(authoritative_stability=self.split, **fields)
        s, ob = acquisition.sample, acquisition.observation
        if self.terminal is not None:
            return report(contradiction=self.terminal, reason=self.terminal)
        if self.confirmed or self.returned:
            # Check the available genuinely later publications independently
            # of a would-save. Never call tap or run the next operation. B
            # retains its ordinary completed route; C/D retain late vetoes.
            w=self.walk
            if w.done and not self.split:
                return report(reason="hypothetical_route_completed")
            try:
                if s.at <= w._after:
                    return report(reason="post_capture_new_publication_not_observed")
                self.now=acquisition.decision_at or acquisition.processed_at or acquisition.now
                if ob is None or ob.kind!="song" or not s.sender_new or not w._fresh(
                        s.generation,s.sequence,s.at,self.now):
                    raise Halt("post_capture_continuity_unverified")
                # The private Walk may have cleared its arrow witness on
                # completion. Re-check the original operation's retained
                # neighbors, not just the first destination (which may
                # have lacked a row). Never mint evidence after the key.
                if self.split:
                    conflict = w.route.horizontal_neighbor_conflict(self.witness, ob)
                    if conflict is not None:
                        raise Halt("neighboring row contradiction during difficulty movement: " + conflict)
                evidence=None
                if self.track is not None:
                    original=self.track.observe_fresh(ob,s,acquisition.now,log=lambda *_:None)
                    evidence=self.track.tracking
                    if not original and not (evidence and evidence.continuous):
                        raise Halt("post_capture_position_unverified")
                if w.pending is not None:
                    w.require_pending(ob,evidence,checkpoint=False)
                else:
                    w.route.last.require_unchanged(ob,w.route.variant_policy,
                        "post_capture_selection_changed",tracking=evidence)
                if self.captured:
                    if self.post_capture_confirmed_at is None:
                        self.post_capture_confirmed_at=s.at
                    return report(reason="post_capture_confirmation_observed")
                if self.post_route_confirmed_at is None:
                    self.post_route_confirmed_at=s.at
                return report(reason="post_no_save_route_confirmation_observed")
            except Exception as exc:
                self.terminal=str(exc) if isinstance(exc,Halt) else "post_capture_check_unavailable"
                return report(contradiction=self.terminal,reason=self.terminal)
        if self.split and local.state == "candidate" and self.local_at is None:
            if self.t_up < s.at <= self.t_up + self.candidate_window:
                self.local_at = s.at
        if ob is None:
            # Keep the existing temporal rejection on a cached/pre-release
            # probe. An otherwise genuine publication lacking its full
            # observation cannot become a positive route evaluation.
            try:
                if not self.walk.route.arrival_fresh(generation=s.generation,sequence=s.sequence,
                        at=s.at,after=self.walk._after):
                    return report(reason="pre_completion_publication")
            except Halt as exc:
                self.terminal=str(exc)
                return report(contradiction=self.terminal,reason=self.terminal)
            self.walk.route.break_horizontal_echo_history()
            self.walk._stable.reset()
            return report(reason="full_recognition_not_observed", stable_frames=0)
        try:
            self.now = acquisition.decision_at or acquisition.processed_at or acquisition.now
            self.current_at = s.at
            w, route = self.walk, self.walk.route
            if not s.sender_new:
                raise Halt("acquisition_unconfirmed")
            # This is the same route/track setup as the run_auto driver.
            down_status = None
            if route.waiting == "DOWN" and route._arrow_witness is not None:
                down_status = route.prepare_down_arrival(ob, generation=s.generation,
                    sequence=s.sequence, at=s.at, after=w._after)
            if self.track is None and route.waiting is not None and route.arrival_fresh(
                generation=s.generation,sequence=s.sequence,at=s.at,after=w._after
            ) and ob.kind == "song" and ob.parts is not None and route.last is not None:
                waiting, old = route.waiting, route.last
                candidate = (down_status == "destination" if waiting == "DOWN"
                    else ob.slot == old.slot + (1 if waiting == route.up else -1))
                if candidate and route.variant_policy and waiting != "DOWN":
                    candidate = not route._crossing_anchors(Point.from_observation(ob),waiting)
                if candidate:
                    self.track = InitialSelection(ob,s)
            identity = self.track.identity if self.track is not None else None
            changed = route.observe_arrival(ob,generation=s.generation,sequence=s.sequence,at=s.at,
                after=w._after,identity=identity,origin=self.track is not None and self.track.reference is ob,
                diagnose_departed_glow=True)
            witness = route._arrow_witness
            if changed == "quality_refined":
                if self.track is None or identity != witness.identity:
                    raise Halt("refined destination lost original arrival identity")
                self.track = InitialSelection(ob,s)
                self.track.identity = witness.identity
                w.restart_stationary_window(identity)
            original = True
            if self.track is not None:
                original = self.track.observe_fresh(ob,s,acquisition.now,log=lambda *_: None,
                    fading_slot=(witness.quality_fading_slot if witness and witness.quality_state == "pending"
                                 else None))
            if witness and witness.arrived and self.track is not None:
                witness.pane_comparison = compare_panes(witness.source_panes,self.track.pane_snapshot)
                if (witness.key != "DOWN" and not witness.source.variant_anchor
                        and witness.pane_comparison.contradiction):
                    raise Halt("fixed pane contradiction during difficulty movement")
            # The route retains sticky vetoes even before a stable frame.
            if self.split and witness and (witness.skip is not None or witness.conflict is not None
                or witness.reset_quality_revocation is not None or witness.static_failure is not None
                or witness.first is not None and not witness.valid
                or witness.horizontal_intervals is not None
                   and witness.horizontal_intervals.echo_conflict is not None):
                raise Halt("route_continuity_or_contradiction")
            if witness and witness.arrived and witness.first is not None and witness.valid:
                self.first_candidate = self.first_candidate or s.at
            evidence = self.track.tracking if self.track is not None else None
            if self.track is not None and self.track.restored_static:
                w.restart_stationary_window(self.track.identity)
            suppress = (down_status in ("source_echo","unverified","mixed_titles","candidate","arrival_expired")
                        and self.track is None and ob.kind == "song")
            quality = bool(witness and witness.quality_state != "pending"
                           and witness.quality_state != "rejected")
            full = (ob.kind == "song" and ob.parts is not None and ob.sig is not None
                    and (original or bool(evidence and evidence.continuous)) and not suppress)
            ready = full and quality
            pre_id = self.track.identity if self.track is not None else None
            stable_identity = (ob.slot, tuple(ob.levels), str(pre_id)) if ready else None
            identity_ready = bool((pre_id or (witness and witness.source.variant_anchor)) and ready)
            # A full observation of the old horizontal slot (or old DOWN
            # row) is not recognition of the destination. Keep this a
            # diagnostic distinction for B; do not change B's strict rule.
            detail_destination = False
            if full and witness is not None:
                if witness.key == "DOWN":
                    detail_destination = down_status == "destination"
                else:
                    target = witness.source.slot + (1 if witness.key == route.up else -1)
                    detail_destination = (ob.slot == target and tuple(ob.levels or ()) == witness.source.levels
                                          and 0 <= target < len(witness.source.levels)
                                          and witness.source.levels[target] is not None)
            if self.split:
                # Only same-frame, valid strict evidence can substitute for
                # a local fallback. The first candidate's deadline is fixed.
                route_candidate = bool(witness and witness.arrived and witness.first is not None and witness.valid)
                current_candidate = local.state == "candidate" or (local.state == "fallback" and route_candidate)
                if current_candidate and self.local_at is None and self.t_up < s.at <= self.t_up + self.candidate_window:
                    self.local_at = s.at
                quality = quality and not split_quality_pending
                # All readiness conditions must hold *before* the Walk may
                # earn any credit or complete; a recoverable local miss cuts
                # the window without restarting the route or its deadline.
                w._stable.last_push = None
                w._stable.current_identity = stable_identity
                w._stable.eligible = bool(self.local_at is not None and current_candidate
                    and s.at >= self.local_at and split_fresh and ready and detail_destination
                    and identity_ready and quality and self.duplicate_check is not None)
            else:
                route_candidate = self.first_candidate is not None
            frame = ob if ready or ob.kind == "folder" else replace(ob,kind="unknown",reason="comparison waiting")
            before_last = route.last
            w.frame(frame,generation=s.generation,sequence=s.sequence,timestamp=s.at,save=self._would_capture,
                    tap=self._no_tap,now=acquisition.now,tracking=evidence,candidate_identity=pre_id)
            self.returned = (not self.confirmed and route.last is not before_last
                             and route._arrow_witness is None and route.last is not None)
            # Only a real Route/Walk hypothetical result can certify all
            # final conditions, including approved variants and no re-save.
            stable_started = self.stable_started_at if self.confirmed else w.stable_since
            stable_complete = self.stable_completed_at
            stable_frames = self.stable_frames if self.confirmed else w.stable_frames
            if self.split and not self.confirmed:
                stable_complete = w._stable.completed_at
                if self.returned and w._stable.last_push is not None:
                    stable_started, stable_complete, stable_frames = w._stable.last_push
            return report(candidate=route_candidate,detail_ready=detail_destination,quality_ready=quality,
                         identity_ready=identity_ready,
                         guards_ready=ready and (not self.split or current_candidate and split_fresh),
                         duplicate_clear=ready and self.duplicate_check is not None,stable_identity=stable_identity,
                         stable_started_at=stable_started,stable_completed_at=stable_complete,
                         stable_frames=stable_frames,capture=self.captured,route_complete=self.confirmed or self.returned,
                         reason=("duplicate" if self.duplicate_status == "duplicate"
                         else "return_no_save" if self.returned else "hypothetical_capture" if self.captured
                         else "awaiting_full_route_proof"))
        except Exception as exc:
            self.terminal = str(exc) if isinstance(exc,Halt) else "comparison_replay_unavailable"
            return report(contradiction=self.terminal,reason=self.terminal)


class ComparisonSession:
    """Memory-only collection during a single existing diagnostic.

    Bounded copies of the same samples and actual full recognitions. If the
    recording cap or a failure is reached, report incomplete observation.
    Analysis begins only when the caller has disarmed.
    """
    def __init__(self, detector, region):
        self.detector, self.region = detector, region
        self.frames = []
        self.post_frames = []
        self.post_images = 0
        self.post_bytes = self.post_dropped = self.post_cached = self.post_missing = 0
        self.post_gap = False
        self.post_token = None
        self.pixels_bytes = 0
        self.dropped = self.cached = self.polls = 0
        self.missing = 0
        self.snapshot = self.source = self.witness = None
        self.passive = False
        self.operation = None
        self.catalog = None
        self.passive_start = None
        self.archive_reason = None
        self.receipt = None
        self.first_source = None
        self.source_pixels = None
        self.source_bytes = 0
        self.capture_region = None
        self.copy_seconds = 0.
        self.snapshot_seconds = 0.
        self.last_token = None
        self.active = False
        self.gap = False
        self.first_gap = None
        self.actual = {}
        self.run_id = None

    def start(self, walk, operation, recorder, source_observation=None):
        self.active = True
        self.operation = operation["id"]
        self.receipt = deepcopy(operation.get("api_receipt"))
        self.witness = walk.route._arrow_witness
        self.source = self.witness.source
        self.first_source = source_observation or self.witness.reset_source_observation
        self.up = walk.route.up
        self.back = walk.route.back
        t = perf_counter()
        try:
            self.snapshot = snapshot_walk(walk)
            self.catalog = _catalog_snapshot(recorder)
            self.capture_region = getattr(recorder,"capture_region",None)
            self.method = getattr(recorder,"method","spout")
            self.mode = getattr(recorder,"mode",walk.route.mode)
            self.force = bool(getattr(recorder,"force",False))
        except Exception:
            self.archive_reason = "comparison_snapshot_failed"
        self.snapshot_seconds = perf_counter()-t
        self.actual = {"saved_before": recorder.saved, "duplicates_before": recorder.duplicates,
                       "request_count": 1, "adapter_called": bool(operation.get("adapter_called")),
                       "api_receipt": self.receipt}

    def start_passive(self,witness,up,source_observation):
        self.active = self.passive = True
        self.witness, self.source, self.up = witness,witness.source,up
        self.back = "LEFT" if up == "RIGHT" else "RIGHT"
        self.first_source = source_observation
        self.actual = {"saved_before": 0, "duplicates_before": 0,
                       "request_count": 0, "adapter_called": False, "api_receipt": None}

    def mark_gap(self, reason, at):
        self.gap = True
        if self.first_gap is None:
            self.first_gap = dict(reason=reason,at=at if type(at) in (int,float) and isfinite(at) else None)

    def _retain_passive(self, sample, now, *, post=False, observation=None):
        """One passive budget, separate A-active and E-only timelines."""
        from tools.select_collection_e import MAX_TAIL, PassivePixels
        if len(self.frames) + len(self.post_frames) >= MAX_TAIL:
            return "record_count_limit"
        try:
            image = apply_region(sample.image, self.region)
            pixels = PassivePixels.capture(self.detector, image, self.source.geometry)
            n = sum(map(len, pixels.regions))
            timeline = self.post_frames if post else self.frames
            if timeline and pixels == timeline[-1].image:
                pixels = timeline[-1].image
                n = 0
            if self.pixels_bytes + self.post_bytes + self.source_bytes + n > MAX_PIXELS_BYTES:
                return "record_memory_limit"
            timeline.append(Acquisition(replace(sample,image=None), now, pixels,
                            observation=observation, processed_at=now if post else None,
                            gap_verified=not (self.post_gap if post else self.gap)))
            if post:
                self.post_bytes += n
                self.post_images += int(n > 0)
            else:
                self.pixels_bytes += n
        except Exception:
            return "comparison_copy_failed"
        return None

    def poll(self, sample, now):
        if not self.active:
            return
        self.polls += 1
        if sample is None or not sample.sender_new:
            self.missing += 1
            self.mark_gap("publication_missing_or_unconfirmed",now)
            return
        token = sample.generation,sample.sequence,sample.at
        if token == self.last_token:
            self.cached += 1
            return
        self.last_token = token
        if self.passive:
            t = perf_counter()
            failure = self._retain_passive(sample, now)
            self.copy_seconds += perf_counter()-t
            if failure:
                self.dropped += 1
                self.mark_gap(failure,now)
            return
        if len(self.frames) >= MAX_FRAMES:
            self.dropped += 1
            self.mark_gap("record_count_limit",now)
            return
        image = sample.image
        # Raw RGB/L/RGBA pixels retained only in bounded process memory.
        n = image.width*image.height*max(4,len(image.getbands()))
        # Do not reduce the existing A-D recording budget for the optional
        # E source ROIs. If their small memory reserve competes with a raw
        # frame, drop only those E source pixels and retain the A-D frame.
        if self.pixels_bytes+n+self.source_bytes > MAX_PIXELS_BYTES:
            self.source_pixels=None;self.source_bytes=0
        if self.pixels_bytes+n > MAX_PIXELS_BYTES:
            self.dropped += 1
            self.mark_gap("record_memory_limit",now)
            return
        t=perf_counter()
        try:
            pixels = image.copy()
            self.frames.append(Acquisition(replace(sample,image=pixels),now,pixels,gap_verified=not self.gap))
            self.pixels_bytes += n
        except Exception:
            self.mark_gap("comparison_copy_failed",now)
            self.archive_reason = "comparison_copy_failed"
        self.copy_seconds += perf_counter()-t

    def set_source_pixels(self,image,geometry=None):
        """Only retain the needed normalized ROIs, not another raw frame."""
        from tools.select_collection_e import source_rois
        geom=geometry or getattr(self.source,'geometry',None)
        if geom is not None:
            try:
                pixels=source_rois(self.detector,apply_region(image,self.region),geom)
                n=sum(x.nbytes for x in pixels if x is not None)
                if self.pixels_bytes+self.post_bytes+n <= MAX_PIXELS_BYTES:
                    self.source_pixels=pixels;self.source_bytes=n
                else:
                    self.source_pixels=None;self.source_bytes=0
            except Exception:
                self.source_pixels=None;self.source_bytes=0

    def observe_passive_record_only(self,sample,ob,now):
        """Explicit after-A-stop acquisition; never extends the A-D replay."""
        if not self.active or not self.passive:
            return
        if sample is None or not sample.sender_new:
            self.post_missing += 1
            self.post_gap = True
            return
        token = sample.generation,sample.sequence,sample.at
        if token == (self.post_token or self.last_token):
            self.post_cached += 1
            return
        self.post_token = token
        if self._retain_passive(sample, now, post=True, observation=ob):
            self.post_dropped += 1
            self.post_gap = True

    def complete_passive(self, sample, completed_at, *, post=False):
        """Seal only this acquisition for E. A-D keep the recognition timestamp."""
        timeline = self.post_frames if post else self.frames
        if not self.passive or not timeline:
            return
        entry = timeline[-1]
        sm = entry.sample
        if ((sm.generation, sm.sequence, sm.at) == (sample.generation, sample.sequence, sample.at)
                and entry.passive_completed_at is None):
            entry.passive_completed_at = completed_at

    def observe(self,sample,ob,now):
        if self.frames and (self.frames[-1].sample.generation,self.frames[-1].sample.sequence,
                            self.frames[-1].sample.at) == (sample.generation,sample.sequence,sample.at):
            # Passive DOWN uses only signature/row metadata. Keep the live
            # observation intact and retain no secondary copies of crops.
            self.frames[-1].observation=replace(ob,parts=None) if self.passive and ob is not None else ob
            self.frames[-1].processed_at=now

    def ready(self,sample,now,decision=False):
        if self.frames and self.frames[-1].sample.sequence == sample.sequence:
            if decision:
                self.frames[-1].decision_at=now
            elif self.frames[-1].decision_at is None:
                self.frames[-1].processed_at=now

    def record_stability(self,started,frames,completed):
        self.actual.update(stable_start_at=started,stable_frames=frames,stable_complete_at=completed)

    def trace_result(self,trace):
        """Copy actual movement timestamps before OperationTrace clears it."""
        self.actual.update(first_valid=trace.first_valid, pin=trace.pin,
            settled_at=trace.w.settled_at, first_rejection=trace.first_rejection,
            actual_arrival_reason=trace.w.link_reason,
            actual_quality_state=trace.w.quality_state,
            actual_quality_reason=trace.w.quality_reason)


    def duplicate(self, ob):
        if self.catalog is None:
            raise Halt("duplicate_evidence_unavailable")
        info = {"method": self.method, "collection_mode": self.mode,
                "geometry": ob.geometry, "capture_region": list(self.capture_region)
                if self.capture_region is not None else None, "still_input": self.method=="image"}
        old = None if self.force else self.catalog.duplicate(ob.sig,parts=ob.parts,info=info,
                                             slot=SLOTS[ob.slot],levels=ob.levels)
        return "duplicate" if old is not None else "saved"

    def end_actual(self,walk,recorder,reason):
        if not self.active:
            return
        self.actual.update(saved=recorder.saved,duplicates=recorder.duplicates,stop_reason=reason,
                           saved_during_operation=recorder.saved-self.actual["saved_before"],
                           duplicates_during_operation=recorder.duplicates-self.actual["duplicates_before"],
                           row_outcome=walk.route.adjacency_outcome,
                           actual_capture=(recorder.saved-self.actual["saved_before"]>0),
                           decision_frame=(None if walk.last_confirmed is None else
                                dict(sequence=walk.last_confirmed.sequence,at=walk.last_confirmed.at)))

    def finish(self,log,reason,observed_until=None):
        if not self.active:
            return
        self.active=False
        from tools.select_collection_shadow import (ShadowComparison,ShadowFrame,Proof,
                LocalEvidence, EvidenceTracker, local_evidence, PROFILES)
        t=perf_counter()
        w=self.witness
        if w is None:
            log("[MOVE_COMPARE] " + __import__("json").dumps(dict(comparison_only=True,
                actual_policy="unchanged",status="operation_witness_unavailable",actual=self.actual,
                stop_reason=reason),allow_nan=False))
            self.frames.clear(); self.post_frames.clear()
            return
        t_up=successful_release(self.receipt,w.at)
        comparison=ShadowComparison(w.key,w.generation,w.sequence,w.at,t_up,passive=self.passive,passive_start=getattr(self,"passive_start",None))
        tracker=EvidenceTracker(self.source,w.key,source_observation=self.first_source,up=self.up,
                                source_panes=w.source_panes)
        replays={}
        if self.snapshot is not None and t_up is not None and w.at <= t_up:
            for name,(deadline,settle) in PROFILES.items():
                replays[name]=OfflineRouteReplay(self.snapshot,t_up,candidate_window=deadline,
                            settle=.60 if settle is None else settle,split=name!="B",
                            duplicate_check=self.duplicate if self.catalog is not None else None)
        records=[]
        for entry in self.frames:
            sample,ob=entry.sample,entry.observation
            try:
                image = entry.image if self.passive else apply_region(entry.image,self.region)
                local=local_evidence(self.detector,image,self.source,
                            w.key,self.up,self.back,full_observation=ob)
                checked=tracker.observe(ob,sequence=sample.sequence,at=sample.at,local=local)
                if checked and checked.mixed and local.state=="candidate":
                    local=LocalEvidence("mixed","mixed_titles",local.detail)
                proofs={}
                if "B" in replays:
                    proofs["B"] = (replays["B"].process(entry,local) if entry.gap_verified else
                                   Proof(contradiction="acquisition_continuity_unverified"))
                def split_proof(name, fresh):
                    # The common timeline and sticky local vetoes run first.
                    # Pending quality is passed into the same-frame gate, not
                    # retroactively applied to an already accepted capture.
                    if name not in replays:
                        return Proof()
                    proofs[name] = replays[name].process(entry,local,split_fresh=fresh,
                        split_quality_pending=bool(checked and checked.quality_pending))
                    return proofs[name]
                comparison.observe(ShadowFrame(sample.generation,sample.sequence,sample.at,local,
                    proofs=proofs,processed_at=entry.decision_at or entry.processed_at or entry.now,
                    gap_verified=entry.gap_verified,contradiction=checked.contradiction if checked else None),
                    split_proof=split_proof if replays else None)
                for name in replays:
                    proofs.setdefault(name,Proof(reason="publication_not_eligible_for_replay"))
                records.append(dict(sequence=sample.sequence,at=sample.at,
                    same_generation=sample.generation==w.generation,acquisition_now=entry.now,
                    processed_at=entry.decision_at or entry.processed_at,
                    local=local.as_dict(),detail_kind=getattr(ob,"kind",None),
                    detail_slot=getattr(ob,"slot",None),
                    contradiction=checked.contradiction if checked else None,
                    profiles={name:dict(candidate=proof.candidate,detail_ready=proof.detail_ready,
                       quality_ready=proof.quality_ready,identity_ready=proof.identity_ready,
                       stable_start_at=proof.stable_started_at,stable_complete_at=proof.stable_completed_at,
                       stable_frames=proof.stable_frames,route_complete=proof.route_complete,
                       strict_capture=proof.capture,reason=proof.reason)
                       for name,proof in proofs.items()}))
            except Exception:
                self.archive_reason="comparison_analysis_failed"
                self.mark_gap("comparison_analysis_failed",entry.now)
                break
        actual=dict(self.actual)
        actual["stop_reason"] = actual.get("stop_reason",reason)
        summary=comparison.finish(actual=actual,observed_until=observed_until,stop_reason=reason)
        # Generation may contain a private sender name; local reports use a
        # same-generation marker, never reproduce its identity.
        summary.pop("generation",None)
        for name,replay in replays.items():
            profile=summary["profiles"][name]
            profile.update(post_capture_confirmed_at=replay.post_capture_confirmed_at,
                post_no_save_route_confirmed_at=replay.post_route_confirmed_at,
                next_key_permission="not_evaluated",
                would_duplicate=replay.duplicate_status=="duplicate",
                would_return_no_save=replay.returned,
                strict_row_outcome=replay.walk.route.adjacency_outcome)
        interrupted=any(x in str(reason).lower() for x in (
            "f9 stop","focus","ctrl+c","disconnect","generation changed","regressed","sender",
            "save failed","save did not confirm","cached source","cached acquisition",
            "acquisition identity","input geometry changed","capture sequence",
            "arrow or modifier","release failed","press rejected","checkpoint backlog",
            "write failed"))
        if self.gap or self.archive_reason or interrupted:
            for name,profile in summary["profiles"].items():
                if name!="A":
                    profile["capture_possible_at"]=None
                    profile["status"]="observation_incomplete"
                    profile["reason"]=self.archive_reason or ("actual_safety_interruption" if interrupted else "comparison_observation_gap")
        from tools.select_collection_badge_diagnostic import apply_badge_calibration_summary
        apply_badge_calibration_summary(summary,self.detector,self.source,w.key,self.up,self.back)
        # Method E consumes the retained acquisitions independently of all
        # legacy route results. Explicit record-only extension is visible to
        # E alone. A-D timing, gaps, counters and verdicts are unchanged.
        from tools.select_collection_e import MethodE, PassivePixels
        try:
            method_e=MethodE(self.detector,self.source,w.key,generation=w.generation,
                             sequence=w.sequence,at=w.at,t_up=t_up,passive=self.passive,
                             passive_start=self.passive_start,up=self.up,source_observation=self.first_source,
                             source_pixels=self.source_pixels)
            active_evaluated = post_evaluated = 0
            for index,entry in enumerate((*self.frames,*self.post_frames)):
                sm=entry.sample
                approved=False
                if self.snapshot is not None and self.source.variant_anchor and entry.observation is not None:
                    try:
                        route=self.snapshot.route
                        approved=route._authorize_crossing(route._point(entry.observation),w.key)
                    except Exception:
                        pass
                image = entry.image if isinstance(entry.image, PassivePixels) else apply_region(entry.image,self.region)
                completed = entry.passive_completed_at
                if completed is None:
                    completed = entry.decision_at or entry.processed_at or entry.now
                record = method_e.observe(image,generation=sm.generation,
                    sequence=sm.sequence,at=sm.at,now=completed,
                    sender_new=sm.sender_new,gap_verified=entry.gap_verified,
                    full_observation=entry.observation,
                    variant_approved=approved)
                if record is not None:
                    if index < len(self.frames):
                        active_evaluated += 1
                    else:
                        post_evaluated += 1
            post_reason=getattr(self,'passive_record_stop_reason','')
            post_interrupted=any(x in str(post_reason).lower() for x in (
                'f9','focus','ctrl+c','disconnect','generation','regressed','sender','gap','failed'))
            # A late copy or stalled poll at the end cannot be diagnosed by
            # the next acquisition's interval check. Check the suffix too.
            if self.passive and self.passive_start is not None and (
                    post_reason == 'passive_recording_deadline' or reason == 'passive_observation_complete'):
                from tools.select_collection_e import OBSERVATION_GAP, OPERATION_LIMIT
                end = self.passive_start + OPERATION_LIMIT
                if post_reason == 'passive_recording_deadline':
                    recorded = getattr(self, 'passive_recorded_until', None)
                    if recorded is None:
                        self.post_gap = True
                    else:
                        end = min(end,recorded)
                last = self.post_token or self.last_token
                if last is None or end > last[2] + OBSERVATION_GAP:
                    self.post_gap = True
            e_result=method_e.finish(incomplete=bool(self.gap or interrupted or self.post_gap or post_interrupted))
            e_result.update(operation_id=self.operation,run_id=self.run_id,
                            active_evaluated=active_evaluated,
                            record_only_retained=len(self.post_frames),record_only_bytes=self.post_bytes,
                            record_only_images=self.post_images,record_only_evaluated=post_evaluated,
                            record_only_missing=self.post_missing,record_only_dropped=self.post_dropped,
                            record_only_cached=self.post_cached,record_only_stop_reason=post_reason,
                            source_roi_bytes=self.source_bytes,
                            recorded_until=getattr(self,'passive_recorded_until',None))
            summary['method_e']=e_result
        except Exception:
            summary['method_e']={'method':'E','comparison_only':True,'status':'observation_unavailable',
                                 'reason':'method_e_analysis_failed'}
        summary.update(run_id=self.run_id,operation_id=self.operation,
                       buffer=dict(poll_count=self.polls,cached=self.cached,missing=self.missing,
                           dropped=self.dropped,retained=len(self.frames),bytes=self.pixels_bytes,
                           snapshot_ms=self.snapshot_seconds*1000,copy_ms=self.copy_seconds*1000,
                           analysis_ms=(perf_counter()-t)*1000,
                           observation_incomplete=bool(self.gap or self.archive_reason),
                           first_gap=self.first_gap),
                       actual_policy="unchanged", comparison_only=True,frames=records)
        log("[MOVE_COMPARE] " + __import__("json").dumps(summary,ensure_ascii=False,allow_nan=False))
        self.frames.clear(); self.post_frames.clear(); self.source_pixels=None; self.source_bytes=0
        return summary
