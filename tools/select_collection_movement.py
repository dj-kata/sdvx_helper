"""Local movement evidence. No key monitoring, image output or authorization."""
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


class MovementTrace:
    def __init__(self, log, run_id, number, witness, up):
        self.log = log
        self.tags = dict(run_id=run_id, id=number, passive=number is None)
        self.w = witness
        self.expected = witness.source.slot + (1 if witness.key == up else -1)
        self.first_valid = self.pin = None

    def emit(self, event, **fields):
        self.log("[MOVE] " + json.dumps(dict(self.tags, event=event, **fields), allow_nan=False))

    def start(self):
        w = self.w
        s = w.source
        self.emit("source", sequence=w.sequence, at=w.at, slot=s.slot, levels=s.levels,
                  selected=s.row_stable, above=s.adjacent_above is not None,
                  below=s.adjacent_below is not None, two_below=s.adjacent_two_below is not None,
                  pane_states=pane_summary(w.source_panes,w.generation))

    def observe(self, sample, ob, track, rejected, elapsed):
        w = self.w
        s = w.source
        frame = dict(sequence=sample.sequence, at=sample.at, ms=round((sample.at-w.at)*1000),
                     slot=ob.slot, levels=ob.levels)
        ref = track.reference if track is not None else None
        if ref is ob and self.pin is None:
            self.pin = frame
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
        elif rejected and ref is not None and ref.parts and ob.parts:
            diff = _changes(ref.parts, ob.parts)
        self.emit("frame", **frame, kind=ob.kind, status=status, rows=rows,
                  processing_ms=round(elapsed*1000), pin=self.pin, rejected=rejected, changes=diff,
                  tracking=trace.status if trace else None,
                  panes=[dict(status=p.status, dx=p.motion, positive=p.latest_positive)
                         for p in trace.panes] if trace else None,
                  link=w.link_reason, valid=w.valid, conflict=w.conflict, skip=w.skip,
                  stationary_frames=w.static_frames, stationary_failure=w.static_failure,
                  displacement=w.jackets.as_dict() if w.jackets is not None else None,
                  horizontal_intervals=w.horizontal_intervals.diagnostic() if w.horizontal_intervals else None,
                  stationary_failure_detail=detail if first_failure else None,
                  pane_comparison=w.pane_comparison.diagnostic() if w.pane_comparison else None,
                  mixed_title_veto=mixed_title_veto,
                  pane_states=pane_summary(track.pane_snapshot if track is not None else w.passive_panes,
                                           w.generation))

    def finish(self):
        w = self.w
        self.emit("end", first_valid=self.first_valid, pin=self.pin, settled_at=w.settled_at,
                  settled_ms=round((w.settled_at-w.at)*1000) if w.settled_at is not None else None,
                  comparison=w.decision, link=w.link_reason, conflict=w.conflict, skip=w.skip,
                  horizontal_intervals=(w.horizontal_intervals.diagnostic()
                                        if w.horizontal_intervals is not None else None),
                  stationary_frames=w.static_frames, stationary_failure=w.static_failure,
                  stationary_failure_detail=w.static_failure_detail,
                  pane_comparison=w.pane_comparison.diagnostic() if w.pane_comparison else None)
