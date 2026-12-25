"""Read-only Spout selection-title trace. No game input or chart saving.

Run locally with the project's Windows Python. Inspect timing, relative
translation, interior whitespace, and possible repeated title periods.
Results are diagnostic candidates, not acceptance criteria; they contain no
pixels and do not prove same-song continuity or a safe input opportunity.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import time

import numpy as np

from tools import select_collection_capture as cap
from tools.select_collection_start import digit_failures
from tools.select_collection import SpoutSource, _sender_fresh, observe
from tools.select_collection_marquee import (
    internal_gaps, translation, MarqueeTracker,
)


def _core(anchor, current):
    """Report independent invariants without treating them as identity."""
    if anchor is None:
        return {}
    a,b=anchor.parts,current.parts
    raw=cap._collection_text_masks(a,clipped_status=False)
    new=cap._collection_text_masks(b,clipped_status=False)
    core= {
        "geometry": anchor.geometry==current.geometry,
        "slot": anchor.slot==current.slot,
        "levels": anchor.levels==current.levels,
        "artist_max_delta": int(np.abs(raw[1]-new[1]).max()),
        "center_exact": (a["jacket"].crop(cap._RECAPTURE_CENTER).tobytes()
                         == b["jacket"].crop(cap._RECAPTURE_CENTER).tobytes()),
        "badge_exact": a["difficulty"].tobytes()==b["difficulty"].tobytes(),
        "collection_digit_failures": digit_failures(anchor, current),
        "digits_exact": all(np.array_equal(cap.digit_crop(a["levels"],slot,place),
                                           cap.digit_crop(b["levels"],slot,place))
                            for slot in cap.SLOTS for place in ("tens","ones")),
    }
    for attr in ("adjacent_above","adjacent_below","adjacent_two_below"):
        old,new_row=getattr(anchor,attr,None),getattr(current,attr,None)
        if isinstance(old,cap.RowEvidence) and isinstance(new_row,cap.RowEvidence):
            core[attr+"_same_position"]=bool(old.same_position(new_row))
        else:
            core[attr+"_same_position"]=None
    return core


def diagnose(source,detector,stream,*,seconds,region=None,clock=time.monotonic,sleep=time.sleep):
    """Testable receiver loop. Only distinct, sender-confirmed fresh frames."""
    start=clock()
    tracker=MarqueeTracker()
    anchor=previous=None
    last_generation=last_sequence=last_at=None
    segment=0
    last_reason=None
    counts={"new":0,"song":0,"fallback_or_stale":0,"cached":0}

    def emit(payload):
        stream.write(json.dumps(payload,ensure_ascii=False,allow_nan=False)+"\n")
        stream.flush()

    while clock()-start<seconds:
        sample=source.poll()
        now=clock()
        if (sample is None or type(sample.sequence) is not int
                or not isinstance(sample.at,(int,float)) or not math.isfinite(sample.at)
                or sample.generation is None or not _sender_fresh(sample,now)):
            counts["fallback_or_stale"]+=1
            anchor=previous=None
            tracker.reset()
            if last_reason!="not sender-confirmed fresh":
                emit({"elapsed":round(now-start,6),"status":"not sender-confirmed fresh"})
            last_reason="not sender-confirmed fresh"
            sleep(.03)
            continue
        same_generation=sample.generation==last_generation
        if same_generation and sample.sequence==last_sequence and sample.at==last_at:
            counts["cached"]+=1
            sleep(.03)
            continue
        acquisition_break=(not same_generation
                           or (last_at is not None and (sample.at<=last_at or sample.at-last_at>.35))
                           or (last_sequence is not None and sample.sequence<=last_sequence))
        if acquisition_break:
            tracker.reset()
            anchor=previous=None
        last_generation,last_sequence,last_at=sample.generation,sample.sequence,sample.at
        counts["new"]+=1
        ob=observe(detector,sample,region)
        state={"elapsed":round(now-start,6),"acquired":round(sample.at-start,6),
               "sequence":sample.sequence,"kind":ob.kind,"acquisition_break":acquisition_break}
        if ob.kind!="song" or ob.sig is None or ob.parts is None:
            tracker.reset()
            anchor=previous=None
            state["status"]="song unavailable"
            emit(state)
            sleep(.03)
            continue
        counts["song"]+=1
        evidence=_core(anchor,ob)
        state["anchor_evidence"]=evidence
        if anchor is None or (not evidence["geometry"] or not evidence["slot"]
                or not evidence["levels"]
                or not evidence["center_exact"] or not evidence["badge_exact"]):
            # Segments are observation-only. Never carry old travel or
            # inferred period across a material independent change.
            segment+=1
            tracker.reset()
            anchor=ob
            previous=None
        # Digits and neighborhood are measured separately (they may change
        # without a decoded level change). No relaxed core acceptance follows.
        titles=ob.sig.titles
        trace=tracker.observe(titles,generation=sample.generation,
                              sequence=sample.sequence,at=sample.at)
        relative=trace.motion
        if relative is None and previous is not None:
            relative=[translation(previous.sig.titles[i],titles[i]) for i in (0,1,2)]
        trace_data=asdict(trace)
        candidates=trace_data.pop("candidates")
        state.update(segment=segment,slot=ob.slot,levels=ob.levels,
                     gaps=[internal_gaps(titles[i]) for i in (0,1,2)],
                     relative=relative,pane_candidates=candidates,
                     trace=trace_data)
        emit(state)
        previous=ob
        last_reason=None
        sleep(.03)
    emit({"status":"end","counts":counts,"input_requests":0,"captures":0})
    return counts


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path,
                        help="New private directory outside the repository/calibration.")
    parser.add_argument("--seconds",type=float,default=30)
    parser.add_argument("--sender",default="Spout_OBS_Filter")
    parser.add_argument("--rotate",choices=("auto","0","90","180","270"),default="auto")
    parser.add_argument("--flip-y",action="store_true")
    parser.add_argument("--region",nargs=4,type=int)
    args=parser.parse_args(argv)
    if not (math.isfinite(args.seconds) and 0<args.seconds<=600 and args.sender.strip()):
        parser.error("seconds must be finite, >0 and <=600; sender required")
    source=None
    try:
        cal=cap.load_calibration(args.calibration)
        refs=tuple(args.calibration.parent/ref["image"] for ref in cal["identity"]["templates"])
        root=cap._safe_collection(args.out,(args.calibration.parent,args.calibration,*refs))
        root.mkdir(parents=True,exist_ok=False)
        detector=cap.Detector(cal,args.rotate,args.flip_y)
        source=SpoutSource(args.sender,root/"receiver-logs",allow_fallback=False)
        with (root/"marquee-trace.jsonl").open("x",encoding="utf-8") as stream:
            counts=diagnose(source,detector,stream,seconds=args.seconds,region=args.region)
        print("Local text-only trace:",counts,"No keys or captures.")
        return 0 if counts["song"] else 1
    except (ValueError,OSError,RuntimeError,KeyError,ImportError,KeyboardInterrupt) as exc:
        print("[STOP]",str(exc))
        return 1
    finally:
        if source is not None:
            source.close()


if __name__=="__main__":
    raise SystemExit(main())
