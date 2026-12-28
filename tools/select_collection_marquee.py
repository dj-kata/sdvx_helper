"""Text-only diagnostics for scrolling selection titles.

These are *candidate* witnesses, never capture, registration or input
authorization.  A gap/period, a repeated title, or two matching fragments can
occur in distinct songs.  Keep the real frame and the caller's independent
same-selection guards.  In particular, never re-anchor an F8 selection using
the reconstructed period.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

import numpy as np


@dataclass(frozen=True)
class Fragment:
    start: int
    width: int
    correlation: float
    relative_error: float


@dataclass(frozen=True)
class LoopWitness:
    gap_start: int
    gap_end: int
    tail: Fragment
    head: Fragment
    period: int

    @property
    def phase(self):
        # Offset of the visible left fragment relative to the reference.
        return self.tail.start


@dataclass(frozen=True)
class LoopPair:
    left: LoopWitness
    right: LoopWitness

    @property
    def period(self):
        return (self.left.period+self.right.period)/2


def _mask(data):
    return (isinstance(data, np.ndarray) and data.ndim == 2
            and 5 <= data.shape[0] <= 64 and 64 <= data.shape[1] <= 1024
            and (np.issubdtype(data.dtype, np.integer) or np.issubdtype(data.dtype,np.floating))
            and np.isfinite(data).all()
            and data.min() >= 0 and data.max() <= 255)


def internal_gaps(mask):
    """Only whitespace enclosed by actual ink, never outside-pane margins."""
    if not _mask(mask):
        return ()
    cols = np.flatnonzero((mask > 20).any(axis=0))
    return tuple((int(x+1), int(y)) for x, y in zip(cols, cols[1:]) if y>x+1)


def _ink_support(mask):
    y, x = np.nonzero(mask > 20)
    return len(x) >= 45 and np.ptp(x) >= 12 and np.ptp(y) >= 4


def _common_ink_support(a, b):
    """Require jointly supported, spatially distributed glyphs, not background."""
    if a.shape != b.shape or not _ink_support(a) or not _ink_support(b):
        return False
    common = (a > 20) & (b > 20)
    either = (a > 20) | (b > 20)
    y, x = np.nonzero(common)
    return (len(x) >= 45 and np.ptp(x) >= .55*a.shape[1] and np.ptp(y) >= 4
            and len(x) >= .76*np.count_nonzero(either))


def _score(a, b):
    """Require jointly supported glyphs and broad overlap, not background."""
    if not _common_ink_support(a, b):
        return None
    # Pearson correlation supports small brightness differences, but residual
    # and glyph agreement also matter (constant/sparse/repeated traces fail).
    x, y = a.astype(float).ravel(), b.astype(float).ravel()
    energy = float(x.sum()+y.sum())
    if energy < 1000:
        return None
    error = float(np.abs(x-y).sum()/energy)
    if error > .13:
        return None
    x -= x.mean()
    y -= y.mean()
    den = float(np.linalg.norm(x)*np.linalg.norm(y))
    if den == 0:
        return None
    corr = float((x @ y)/den)
    if corr < .94:
        return None
    return corr, error


def _unique(fragments):
    # High-score repeats are ambiguous. Don't pick whichever happens to sort
    # first or rely on a guessed period to resolve a common prefix.
    ordered = sorted(fragments, key=lambda x: x.correlation, reverse=True)
    if not ordered or ordered[0].correlation < .96:
        return None
    if len(ordered)>1 and ordered[0].correlation-ordered[1].correlation < .035:
        return None
    return ordered[0]


def _head_like(mask):
    ink = np.flatnonzero((mask > 20).any(axis=0))
    # Only compare a reference with a visible beginning candidate and a
    # clipped-looking end. This is not proof of the true first character.
    return len(ink)>0 and ink[0]<=12 and ink[-1]>=mask.shape[1]-7


def loop_witness(reference, current):
    """Trace two disjoint fragments on either side of an interior gap.

    An inferred period is possible evidence for continued tracking only.
    No title permit is returned. Reject multiple candidates and inconsistent
    overlaps; a single partial suffix/prefix is insufficient.
    """
    if (not _mask(reference) or not _mask(current)
            or reference.shape != current.shape or not _head_like(reference)):
        return None
    width = reference.shape[1]
    min_overlap = max(64, round(.22*width))
    min_gap = max(25, round(.055*width))
    eligible = [(end, again) for end, again in internal_gaps(current)
                if again-end >= min_gap and end >= min_overlap
                and width-again >= min_overlap]
    if len(eligible)!=1:
        return None
    end, again = eligible[0]
    tails = []
    for dx in range(1, width-min_overlap+1):
        n = min(end, width-dx)
        score = _score(reference[:, dx:dx+n], current[:, :n])
        if score is not None:
            tails.append(Fragment(dx,n,*score))
    tail = _unique(tails)
    if tail is None:
        return None
    heads = []
    n = width-again
    for start in range(0, width-n+1):
        score = _score(reference[:,start:start+n], current[:,again:])
        if score is not None:
            heads.append(Fragment(start,n,*score))
    head = _unique(heads)
    if head is None or head.start>12 or head.start+head.width>tail.start:
        return None
    period = tail.start+again-head.start
    if period<=width:
        return None
    return LoopWitness(end,again,tail,head,period)


@dataclass(frozen=True)
class HeadWitness:
    gap_start: int
    gap_end: int
    reference_start: int
    suffix_start: int
    width: int
    correlation: float
    relative_error: float


@dataclass(frozen=True)
class PaneCandidate:
    loop: LoopWitness | None = None
    head: HeadWitness | None = None


def head_candidate(reference,current):
    """A single broad post-gap fragment may suggest a beginning.

    The anchor can start mid-word, and the new suffix can include glyphs
    that were outside it. A partial match alone never supplies a period,
    identity, or wait/save permission; this is a diagnostic clue only.
    """
    if (not _mask(reference) or not _mask(current)
            or reference.shape!=current.shape):
        return None
    width=current.shape[1]
    eligible=[(lo,hi) for lo,hi in internal_gaps(current)
              if hi-lo>=max(25,round(.055*width))
              and lo>=20 and width-hi>=65]
    if len(eligible)!=1:
        return None
    lo,hi=eligible[0]
    suffix=current[:,hi:]
    nmin=max(65,round(.65*suffix.shape[1]))
    candidates=[]
    for dx in range(nmin-suffix.shape[1],width-nmin+1):
        x,y=max(0,dx),max(0,-dx)
        n=min(width-x,suffix.shape[1]-y)
        score=_score(reference[:,x:x+n],suffix[:,y:y+n])
        if score is not None:
            candidates.append(Fragment(dx,n,*score))
    best=_unique(candidates)
    if best is None:
        return None
    return HeadWitness(lo,hi,max(0,best.start),max(0,-best.start),
                       best.width,best.correlation,best.relative_error)


def pane_candidates(reference,current):
    """Three independent candidates; there is deliberately no period/phase equality."""
    if (not isinstance(reference,(tuple,list)) or not isinstance(current,(tuple,list))
            or len(reference)!=3 or len(current)!=3):
        return ()
    candidates=[]
    for a,b in zip(reference,current):
        loop=loop_witness(a,b)
        # Two-fragment proof already contains the unique head match.
        head=(HeadWitness(loop.gap_start,loop.gap_end,loop.head.start,0,
                          loop.head.width,loop.head.correlation,loop.head.relative_error)
              if loop else head_candidate(a,b))
        candidates.append(PaneCandidate(loop,head))
    return tuple(candidates)


def loop_pair(reference, current):
    """Legacy two-title equal-period diagnostic used by older local comparisons.

    Do not use this helper as a general scrolling constraint: the three
    panes may have unrelated periods and one or more may be static.
    Prefer pane_candidates()/loop_witness() independently per pane.
    """
    if (not isinstance(reference,(tuple,list)) or not isinstance(current,(tuple,list))
            or len(reference)!=3 or len(current)!=3):
        return None
    left = loop_witness(reference[0], current[0])
    right = loop_witness(reference[2], current[2])
    if left is None or right is None:
        return None
    if abs(left.period-right.period)>max(3,.015*max(left.period,right.period)):
        return None
    return LoopPair(left,right)


def translation_limit(width):
    """Existing per-interval signed search extent, not a cumulative search."""
    return min(96, width//4)


def travel_overlap_supported(a, b, displacement):
    """Check a known cumulative position for usable shared glyphs.

    This does not estimate a shift, compare a different shift, or identify a
    title. It only makes the rejection-only source residual test meaningful
    when the signed travel was independently established interval by interval.
    """
    if not _mask(a) or not _mask(b) or a.shape != b.shape or not displacement:
        return False
    if a.shape[1] - abs(displacement) < 64:
        return False
    if displacement > 0:
        a, b = a[:, displacement:], b[:, :-displacement]
    else:
        a, b = a[:, :displacement], b[:, -displacement:]
    return _common_ink_support(a, b)


def translation(a,b):
    """Return unique signed horizontal movement, or None if not established.

    Positive means glyphs moved left. Do not use this instead of the stricter
    R39 motion veto: it can return None for ambiguous real movement. Zero
    requires the existing <=3 pixel notion of the original position.
    """
    if not _mask(a) or not _mask(b) or a.shape!=b.shape:
        return None
    a,b = a.astype(np.int16,copy=False),b.astype(np.int16,copy=False)
    if not _ink_support(a) or not _ink_support(b):
        return None
    zero=np.abs(a-b)
    if np.max(zero)<=3:
        return 0
    nstrong=np.count_nonzero(zero>20)
    if nstrong<6:
        return None
    width=a.shape[1]
    candidates=[]
    for dx in range(1,translation_limit(width)+1):
        for sign,x,y,z in ((1,a[:,dx:],b[:,:-dx],zero[:,dx:]),
                           (-1,a[:,:-dx],b[:,dx:],zero[:,:-dx])):
            delta=np.abs(x-y)
            if (delta.sum()>.40*z.sum()
                    or np.count_nonzero(delta>20)>.25*np.count_nonzero(z>20)
                    or x.sum()<.7*a.sum() or y.sum()<.7*b.sum()):
                continue
            score=_score(x,y)
            if score is not None:
                candidates.append(Fragment(sign*dx,x.shape[1],*score))
    best=_unique(candidates)
    return best.start if best else None



@dataclass(frozen=True)
class PaneTrace:
    motion: int | None = None
    period: int | None = None
    stable_seconds: float = 0.
    stable_frames: int = 0
    at_origin: bool = False
    progressed: bool = False
    recurred: bool = False
    status: str = "unknown"
    latest_positive: bool = False
    qualified: bool = False
    movement_steps: int = 0
    travel: int = 0
    direction: int = 0
    confirmed_frames: int = 0
    elapsed: float = 0.


@dataclass(frozen=True)
class Trace:
    motion: tuple[int|None,int|None,int|None] | None = None
    # Legacy aggregate period for old same-period diagnostics only.
    # Independent evidence always lives in panes[].
    period: float | None = None
    stable_seconds: float = 0.
    stable_frames: int = 0
    progressed: bool = False
    recurred: bool = False
    status: str = "tracking"
    panes: tuple[PaneTrace,...] = ()
    candidates: tuple[PaneCandidate,...] = ()
    # A text-only prerequisite. Caller independently enforces the selection,
    # geometry/source, visual core, focus, and route proof before any action.
    ready: bool = False


class _PaneTracker:
    def __init__(self,anchor,at):
        self.anchor=anchor.copy()
        self.previous=anchor.copy()
        self.started_at=at
        self.confirmed_frames=1
        self.stationary_at=at
        self.stationary_frames=1
        self.travel=0
        self.direction=0
        self.period=None
        self.steps=0
        self.recurred=False
        self.broken=False

    def initial(self):
        supported=bool(_ink_support(self.anchor))
        return PaneTrace(stable_frames=int(supported),at_origin=supported,
                         status="anchor" if supported else "unknown",
                         latest_positive=supported,confirmed_frames=int(supported))

    def observe(self,current,at,candidate):
        d=translation(self.previous,current)
        self.previous=current.copy()
        origin=translation(self.anchor,current)==0
        status="stationary" if d==0 else "moving"
        if self.broken:
            return self._trace(d,at,origin,"continuity unavailable",positive=False)
        if d is None:
            self.broken=True
            # A head-only or wrap clue is informative but not temporal proof.
            status=("wrap candidate, continuity unverified" if candidate.loop else
                    "head candidate, continuity unverified" if candidate.head else
                    "motion unverified")
            return self._trace(d,at,origin,status,positive=False)
        if d:
            self.stationary_at=at
            self.stationary_frames=1
            sign=1 if d>0 else -1
            if self.direction not in (0,sign):
                self.broken=True
                return self._trace(d,at,origin,"direction ambiguous",positive=False)
            self.direction=sign
            self.steps+=1
            self.travel+=d
        else:
            self.stationary_frames+=1
        witness=candidate.loop
        if witness is not None and self.direction==1 and self.steps>=2:
            tol=max(4,.02*witness.period)
            if abs((witness.phase-self.travel+witness.period/2)%witness.period-
                   witness.period/2)<=tol:
                if self.period is not None and abs(self.period-witness.period)>tol:
                    self.broken=True
                    return self._trace(d,at,origin,"period conflict",positive=False)
                self.period=witness.period
                status="wrap candidate"
        elif candidate.head is not None and d:
            status="head candidate"
        # Record recurrence for this pane alone after a near-integral period
        # of measured travel, not merely an appearance of similar glyphs.
        if self.period and origin and self.steps>=2:
            tol=max(4,.02*self.period)
            if (self.travel>=self.period-tol and
                    abs(self.travel-round(self.travel/self.period)*self.period)<=tol):
                self.recurred=True
        self.confirmed_frames+=1
        return self._trace(d,at,origin,status,positive=True)

    def _trace(self,d,at,origin,status,*,positive):
        elapsed=max(0.,at-self.started_at)
        # Static at the original position, or a sustained track of the
        # original glyph sequence. A single isolated shift—even a good
        # match—or a short motion followed by stillness is insufficient.
        # A verified still frame at an already tracked phase is allowed.
        qualified=(positive and not self.broken and self.confirmed_frames>=3
                   and elapsed>=.60-1e-9
                   and ((self.steps==0 and origin)
                        or (self.steps>=3 and abs(self.travel)>=6)))
        return PaneTrace(d,self.period,
                         max(0.,at-self.stationary_at) if positive and d==0 else 0.,
                         self.stationary_frames if positive else 0,
                         origin,self.steps>=2,self.recurred,status,
                         positive,qualified,self.steps,self.travel,self.direction,
                         self.confirmed_frames,elapsed)


class MarqueeTracker:
    """Track three independently moving title/artist panes on new observations.

    A caller must reset on loss/change of independent selection evidence.
    No pane advances another pane's period/phase; one may be motionless or
    move in another direction. Common stationarity is only a diagnostic:
    each pane must have its own current continuity to be text-ready.
    This is never sufficient by itself to authorize input or capture.
    """

    def __init__(self,*,measure_candidates=True):
        self.measure_candidates=measure_candidates
        self.reset()

    def reset(self):
        self.anchor=None
        self.trackers=None
        self.generation=self.sequence=self.at=None
        self.stationary_at=None
        self.stationary_frames=0
        self.broken=False
        self.continuity_lost=False

    def observe(self,titles,*,generation,sequence,at):
        if (type(sequence) is not int or not isinstance(at,(float,int))
                or not isfinite(at) or generation is None
                or not isinstance(titles,(tuple,list)) or len(titles)!=3
                or not all(_mask(x) for x in titles)):
            self.broken=True
            return Trace(status="invalid acquisition")
        if self.anchor is None:
            self.anchor=tuple(x.copy() for x in titles)
            self.trackers=tuple(_PaneTracker(x,at) for x in titles)
            self.generation,self.sequence,self.at=generation,sequence,at
            # An arbitrary first frame is a reference, not a guaranteed head.
            panes=tuple(t.initial() for t in self.trackers)
            self.stationary_frames=int(all(p.at_origin for p in panes))
            self.stationary_at=at if self.stationary_frames else None
            return Trace(stable_frames=self.stationary_frames,status="anchor",panes=panes,
                         candidates=tuple(PaneCandidate() for _ in panes))
        if (generation!=self.generation or sequence<self.sequence
                or (sequence==self.sequence and at!=self.at)
                or (sequence>self.sequence and at<=self.at)):
            self.broken=True
            return Trace(status="acquisition changed")
        if sequence==self.sequence:
            return Trace(status="cached")
        if self.broken:
            return Trace(status="continuity unavailable")
        if at-self.at>.35:
            self.broken=True
            return Trace(status="acquisition gap")
        self.sequence,self.at=sequence,at
        candidates=(pane_candidates(self.anchor,titles) if self.measure_candidates else
                    tuple(PaneCandidate() for _ in titles))
        panes=tuple(t.observe(x,at,c) for t,x,c in zip(self.trackers,titles,candidates))
        motion=tuple(p.motion for p in panes)
        if any(t.broken for t in self.trackers):
            self.stationary_frames=0
            # Keep independent measurements for this frame; don't silently
            # recover a broken common trace later.
            status=("continuity unavailable" if self.continuity_lost else
                    next(p.status for p,t in zip(panes,self.trackers) if t.broken))
            self.continuity_lost=True
            return Trace(motion,status=status,panes=panes,candidates=candidates)
        origins=all(p.at_origin for p in panes)
        if not origins:
            self.stationary_at=None
            self.stationary_frames=0
        elif any(motion) or self.stationary_at is None:
            self.stationary_at=at
            self.stationary_frames=1
        else:
            self.stationary_frames+=1
        seconds=0. if self.stationary_at is None else max(0.,at-self.stationary_at)
        moving=[p for p,t in zip(panes,self.trackers) if t.steps]
        recurred=bool(moving) and origins and all(p.recurred for p in moving)
        periods=[panes[0].period,panes[2].period]
        legacy=(float(periods[0]) if periods[0] is not None and periods[0]==periods[1]
                else None)
        return Trace(motion,legacy,seconds,self.stationary_frames,
                     any(p.progressed for p in panes),recurred,"tracking",panes,candidates,
                     all(p.latest_positive and p.qualified for p in panes))
