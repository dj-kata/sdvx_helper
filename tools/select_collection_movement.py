"""Local movement evidence. No key monitoring, image I/O or authorization."""
import json

import numpy as np

from tools import select_collection_capture as cap


def _row(a, b, tracked=False):
    info = {"result": "unverified"}
    if isinstance(a, cap.RowEvidence) and isinstance(b, cap.RowEvidence):
        info["result"] = a.compare_row(b, tracked=tracked, details=info)
    else:
        info["missing"] = "source" if a is None else "current"
    return info


def pane_summary(snapshot, generation):
    if snapshot is None:
        return None
    result = snapshot.diagnostic()
    # A sender generation may include a private sender name.
    result.pop("generation",None)
    result["same_generation"] = snapshot.generation == generation
    return result


def _changes(reference, current):
    """Bounding box (right/bottom exclusive) relative to each compared crop."""
    out = {}
    crops = {name: (name, None) for name in cap.BOXES}
    crops["center"] = ("jacket", cap._RECAPTURE_CENTER)
    crops.update({
        label: (file.removesuffix(".png"), box)
        for label, (file, box) in zip(("left_title", "artist", "right_title"),
                                      cap.TITLE_BOXES, strict=True)
    })
    for name, (key, box) in crops.items():
        def crop(parts):
            image = parts[key]
            if box is None:
                return image
            if not (0 <= box[0] < box[2] <= image.width and
                    0 <= box[1] < box[3] <= image.height):
                raise ValueError("crop outside image")
            return image.crop(box)
        # A missing/incompatible crop is not a measured zero difference.
        try:
            a, b = crop(reference), crop(current)
            if a.size != b.size or a.mode != b.mode:
                raise ValueError("incompatible")
            delta = np.abs(np.asarray(a, dtype=np.int16) - np.asarray(b, dtype=np.int16))
            if delta.ndim == 3:
                delta = delta.max(axis=2)
            if delta.ndim != 2 or not delta.size:
                raise ValueError("incompatible")
            y, x = np.nonzero(delta)
            bounds = [int(x.min()), int(y.min()), int(x.max()+1), int(y.max()+1)] if x.size else None
            out[name] = dict(changed=int(x.size), maximum=int(delta.max()), box=bounds)
        except (KeyError, TypeError, ValueError, AttributeError):
            out[name] = {"incompatible": True}
    return out


_NON_TITLE = ("center", "difficulty", "levels")


def _non_title_pixels(parts):
    """Compare only raw non-title evidence, not expected marquee motion."""
    try:
        if parts is None:
            return None
        center = parts["jacket"].crop(cap._RECAPTURE_CENTER)
        return tuple((image.size, image.mode, image.tobytes())
                     for image in (center, parts["difficulty"], parts["levels"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _measured_change(changes, names):
    return any(changes[name].get("changed", 0) > 0 for name in names)


class MovementTrace:
    def __init__(self, log, run_id, number, witness, up, *, archive=None):
        self.log = log
        self.tags = dict(run_id=run_id, id=number, passive=number is None)
        self.w = witness
        self.expected = witness.source.slot + (1 if witness.key == up else -1)
        self.first_valid = self.pin = self.first_provisional = None
        self.archive = archive
        self.basis = self._basis_ob = self._basis_pixels = None
        self.first_raw_difference = self.first_nontext_difference = None
        self.first_rejection = None
        self.last_observed = self._last_ob = self._last_generation = None
        self._comparison_frame = self._comparison_ob = self._comparison_value = None

    def _frame_token(self, sequence, at):
        return dict(sequence=sequence, at=at, ms=round((at-self.w.at)*1000))

    def _token(self, token):
        return (self._frame_token(*token)
                if token is not None and None not in token else None)

    def _quality(self):
        w = self.w
        first_arrival = getattr(w,"quality_arrival_time",None)
        return dict(state=getattr(w,"quality_state","not_evaluated"),
                    reason=getattr(w,"quality_reason",None),
                    checks=getattr(w,"quality_checks",{}),
                    arrival_checks=getattr(w,"quality_arrival_checks",{}),
                    **({"reset_quality_revocation": w.reset_quality_revocation}
                       if getattr(w,"reset_quality_revocation",None) is not None else {}),
                    first_arrival=self._token(first_arrival),
                    within_arrival_deadline=(first_arrival[1]-w.at <= .40
                                             if first_arrival is not None else None),
                    refined_candidate=self._token(getattr(w,"quality_refined_time",None)),
                    ready_at=w.settled_at if getattr(w,"quality_point",None) is not None
                             and w.decision is not None else None,
                    stability_frames=w.static_frames)

    def _final_pane_matches(self):
        # Numeric booleans only. The already-saved/checked endpoint and the
        # validated final pre-key frame are independent comparison origins.
        w = self.w
        current = getattr(self._last_ob,"sig",None)
        if not isinstance(current,cap.Signature) or w.key == "DOWN":
            return None
        def compare(point):
            sig = getattr(point,"sig",None)
            if not isinstance(sig,cap.Signature):
                return None
            return {name: bool(cap.text_matches(x,y))
                    for name,x,y in zip(("left_title","artist","right_title"),
                                        sig.titles,current.titles,strict=True)}
        return dict(pre_send=compare(w.source), saved_or_checked=compare(getattr(w,"endpoint_source",None)))

    def _note(self, stage, sample, ob):
        if self.archive is not None:
            self.archive.note(stage, sample, ob)

    def _comparison(self, frame, ob, changes=None):
        # Only numeric statistics and acquisition metadata. Deliberately
        # omit hashes, sender identities, paths and raw observation reasons.
        if (self._comparison_frame is frame and self._comparison_ob is ob
                and self._comparison_value is not None):
            return self._comparison_value
        if changes is None:
            changes = _changes(getattr(self._basis_ob, "parts", None), ob.parts)
        result = dict(reference=self.basis, observed=frame, changes=changes)
        self._comparison_frame, self._comparison_ob, self._comparison_value = frame, ob, result
        return result

    def emit(self, event, **fields):
        self.log("[MOVE] " + json.dumps(dict(self.tags, event=event, **fields), allow_nan=False))

    def start(self):
        w = self.w
        s = w.source
        self.emit("source", sequence=w.sequence, at=w.at, slot=s.slot, levels=s.levels,
                  selected=s.row_stable, above=s.adjacent_above is not None,
                  below=s.adjacent_below is not None, two_below=s.adjacent_two_below is not None,
                  pane_states=pane_summary(w.source_panes,w.generation),
                  saved_or_checked_frame=self._token(getattr(w,"endpoint_source_time",None)),
                  last_confirmed_frame=self._token(getattr(w,"confirmed_time",None)))

    def observe(self, sample, ob, track, rejected, elapsed, *, rejection_code=None):
        w = self.w
        s = w.source
        frame = dict(self._frame_token(sample.sequence, sample.at), slot=ob.slot, levels=ob.levels)
        ref = track.reference if track is not None else None
        if ref is ob and self.pin is None:
            self.pin = frame
        # The tracker pin and the independent stationary arrival proof are
        # different references. Retain the actual original basis, even if
        # a later frame is stable or the operation finally refuses to save.
        if self.basis is None:
            if ref is not None:
                token = getattr(track, "reference_token", None)
                basis_kind = "destination_candidate"
            else:
                ref, token = w.static_reference, w.static_reference_time
                basis_kind = "stationary_proof"
            if ref is not None and token is not None:
                self.basis = dict(self._frame_token(*token), kind=basis_kind,
                                  slot=ref.slot, levels=ref.levels)
                self._basis_ob = ref
                self._basis_pixels = _non_title_pixels(ref.parts)
        self.last_observed, self._last_ob = frame, ob
        self._last_generation = getattr(sample, "generation", None)
        self._comparison_frame = self._comparison_ob = self._comparison_value = None
        self._note("last", sample, ob)
        rows = {}
        status = "unreadable"
        if ob.kind == "song" and ob.sig is not None:
            selected = getattr(s.sig, "row", None)
            current = getattr(ob.sig, "row", None)
            upper = getattr(ob, "adjacent_above", None)
            lower = getattr(ob, "adjacent_below", None)
            rows["selected"] = _row(selected, current, True)
            if w.key == "DOWN":
                rows.update(expected=_row(s.adjacent_below, current, True),
                            above=_row(selected if s.row_stable else None, upper, True),
                            two_below=_row(s.adjacent_two_below, current, True),
                            skip_above=_row(s.adjacent_below, upper),
                            below=_row(s.adjacent_two_below, lower))
                status = ("source_echo" if rows["selected"]["result"] == "match" else
                          "destination" if rows["expected"]["result"] == "match" else "unverified")
                if self.tags["passive"]:
                    status = w.passive_state or "unverified"
                elif w.down_token == (sample.sequence, sample.at):
                    status = w.down_status or "unverified"
            else:
                rows.update(above=_row(s.adjacent_above, upper), below=_row(s.adjacent_below, lower))
                status = ("source_echo" if ob.slot == s.slot else
                          "destination" if ob.slot == self.expected and tuple(ob.levels) == s.levels
                          else "wrong_slot_or_levels")
            if status == "destination" and self.first_valid is None:
                self.first_valid = frame
                self._note("first_valid", sample, ob)
            if status == "candidate" and self.first_provisional is None:
                self.first_provisional = frame
                self._note("first_provisional", sample, ob)
        mixed_title_veto = None
        if status == "mixed_titles" and ob.sig is not None:
            compare = getattr(s.sig, "mixed_fixed_titles", None)
            relation = compare(ob.sig, source_panes=w.source_panes) if compare else ()
            if relation:
                mixed_title_veto = dict(left=relation[0], right=relation[1],
                    source_right_status_separated=getattr(s.sig, "mixed_veto_right", None) is not None,
                    current_right_status_separated=getattr(ob.sig, "mixed_veto_right", None) is not None)
        trace = track.evaluated_trace if track is not None else None
        diff = None
        detail = w.static_failure_detail
        first_failure = (detail is not None
                         and detail["observed"]["sequence"] == sample.sequence
                         and detail["observed"]["at"] == sample.at)
        if first_failure:
            # This is the measured failure even if the tracker did not reject.
            diff = detail["changes"]
            if (self.basis is not None
                    and detail["reference"]["sequence"] == self.basis["sequence"]
                    and detail["reference"]["at"] == self.basis["at"]):
                self._comparison(frame, ob, changes=diff)
            self._note("first_stationary_failure", sample, ob)
        elif rejected and ref is not None and ref.parts and ob.parts:
            diff = _changes(ref.parts, ob.parts)
            if ref is self._basis_ob:
                self._comparison(frame, ob, changes=diff)
        # A stationary proof may never have existed (e.g. horizontal source
        # text continuity was unverified), so its first failure is NOT the
        # first measured image change. Compare against the actual shift's
        # pinned destination. Once a difference is found, leave it latched.
        new_raw = new_nontext = None
        if (self._basis_ob is not None and ob.kind == "song" and ob.sig is not None
                and ob.parts is not None and self._basis_ob.parts is not None
                and ob.geometry == self._basis_ob.geometry and ob.slot == self._basis_ob.slot
                and ob.levels == self._basis_ob.levels):
            raw_changed = self._basis_ob.sig.exact_key != ob.sig.exact_key
            if raw_changed and self.first_raw_difference is None:
                comparison = self._comparison(frame, ob)
                if _measured_change(comparison["changes"], comparison["changes"]):
                    self.first_raw_difference = new_raw = comparison
            if raw_changed and self.first_nontext_difference is None:
                pixels = _non_title_pixels(ob.parts)
                if self._basis_pixels is not None and pixels is not None and pixels != self._basis_pixels:
                    comparison = new_raw or self._comparison(frame, ob)
                    if _measured_change(comparison["changes"], _NON_TITLE):
                        self.first_nontext_difference = new_nontext = comparison
                        self._note("first_difference", sample, ob)
        if rejected and self.first_rejection is None:
            self.first_rejection = dict(stage="observation", observed=frame, reference=self.basis,
                                        reason_code=rejection_code or "route_or_tracking_rejected",
                                        changes=self._comparison(frame, ob)["changes"]
                                        if self._basis_ob is not None else None)
            self._note("first_rejected", sample, ob)
        # Absence of a pin is not evidence of a stable selection. Report
        # the observed classifier and route reason separately from the pin.
        candidate = dict(state="rejected" if rejected else "fixed" if track is not None else "withheld",
                         classifier=status, route_reason=w.link_reason,
                         provisional=getattr(w, "down_provisional", None))
        static_reference = (self._frame_token(*w.static_reference_time)
                            if w.static_reference_time is not None else None)
        self.emit("frame", **frame, kind=ob.kind, status=status, rows=rows,
                  processing_ms=round(elapsed*1000), pin=self.pin, rejected=rejected, changes=diff,
                  tracking=trace.status if trace else None,
                  panes=[dict(status=p.status, dx=p.motion, positive=p.latest_positive)
                         for p in trace.panes] if trace else None,
                  link=w.link_reason, valid=w.valid, conflict=w.conflict, skip=w.skip,
                  stationary_frames=w.static_frames, stationary_failure=w.static_failure,
                  quality=self._quality(),
                  displacement=w.jackets.as_dict() if w.jackets is not None else None,
                  horizontal_intervals=w.horizontal_intervals.diagnostic() if w.horizontal_intervals else None,
                  stationary_failure_detail=detail if first_failure else None,
                  pane_comparison=w.pane_comparison.diagnostic() if w.pane_comparison else None,
                  mixed_title_veto=mixed_title_veto,
                  candidate=candidate, basis=self.basis, static_reference=static_reference,
                  first_raw_difference=new_raw, first_nontext_difference=new_nontext,
                  rejection_code=rejection_code,
                  pane_states=pane_summary(track.pane_snapshot if track is not None else w.passive_panes,
                                           w.generation))

    def reject_decision(self, sample):
        """A post-observation Walk gate refused the same operation.

        The observation comparison may have succeeded; this is a distinct
        decision-stage failure. Don't infer pixel rejection from external
        F9/timeout/disconnect, and don't attach stale pixels to a new token.
        """
        if self.first_rejection is not None:
            return
        observed = self._frame_token(sample.sequence, sample.at)
        same = (self.last_observed is not None
                and observed["sequence"] == self.last_observed["sequence"]
                and observed["at"] == self.last_observed["at"]
                and getattr(sample, "generation", None) == self._last_generation)
        changes = (self._comparison(self.last_observed, self._last_ob)["changes"]
                   if same and self._basis_ob is not None else None)
        self.first_rejection = dict(stage="walk_decision", observed=observed,
                                    reference=self.basis, reason_code="walk_rejected", changes=changes)
        if same:
            self._note("first_rejected", sample, self._last_ob)

    def finish(self, *, decision_sample=None, failed=False):
        w = self.w
        decision_frame = (self._frame_token(decision_sample.sequence, decision_sample.at)
                          if decision_sample is not None else None)
        # The loop may stop on timeout/F9/disconnect without evaluating a
        # new frame. Never represent missing decision pixels as zero change.
        same = (decision_frame is not None and self.last_observed is not None
                and decision_frame["sequence"] == self.last_observed["sequence"]
                and decision_frame["at"] == self.last_observed["at"]
                and getattr(decision_sample, "generation", None) == self._last_generation)
        last_comparison = (self._comparison(self.last_observed, self._last_ob)
                           if self._basis_ob is not None and self._last_ob is not None else None)
        self.emit("end", first_valid=self.first_valid, pin=self.pin, settled_at=w.settled_at,
                  first_provisional=self.first_provisional,
                  down_provisional=getattr(w, "down_provisional", None),
                  basis=self.basis, first_raw_difference=self.first_raw_difference,
                  first_nontext_difference=self.first_nontext_difference,
                  first_rejection=self.first_rejection, last_observed=self.last_observed,
                  terminal_failure=(dict(stage="operation_end", reason_code="operation_stopped",
                                         decision_frame=decision_frame)
                                    if failed else None),
                  last_comparison=last_comparison, decision_frame=decision_frame,
                  decision_comparison=last_comparison if same else None,
                  decision_comparison_basis=("not_observed" if not same else
                                             "reference_unavailable" if last_comparison is None
                                             else "last_observed"),
                  settled_ms=round((w.settled_at-w.at)*1000) if w.settled_at is not None else None,
                  comparison=w.decision, link=w.link_reason, conflict=w.conflict, skip=w.skip,
                  horizontal_intervals=(w.horizontal_intervals.diagnostic()
                                        if w.horizontal_intervals is not None else None),
                  stationary_frames=w.static_frames, stationary_failure=w.static_failure,
                  stationary_failure_detail=w.static_failure_detail,
                  quality=self._quality(), final_pane_matches=self._final_pane_matches(),
                  saved_or_checked_frame=self._token(getattr(w,"endpoint_source_time",None)),
                  last_confirmed_frame=self._token(getattr(w,"confirmed_time",None)),
                  pane_comparison=w.pane_comparison.diagnostic() if w.pane_comparison else None)
