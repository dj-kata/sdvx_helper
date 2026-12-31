"""Method E: isolated comparison and explicit manual single capture evidence.

This module receives pixels, acquisition identity and clock facts only. It
never invokes a key, a catalog, or the legacy Route/Walk. Pixel registration
is comparison-only; all five output crops are from the same normalization.
"""
from dataclasses import dataclass, field
from functools import lru_cache
from math import isfinite
from hashlib import sha256

import numpy as np
from PIL import Image

from tools import select_collection_capture as cap
from tools.select_collection_jackets import compare_jackets, evaluate_rows, observation_rows
from tools.select_collection_quality import detail_refinement, _gradient
from tools.select_propose_image import (levels_measure, right_measure, right_reference_coverage,
                                     tab_measure, title_features)
from tools.select_collection_badge_diagnostic import (expected_badge_coverage,observed_badge_diagnostic)

LEFT = (116, 263, 424, 450)
RIGHT = (578, 884, 724, 972)
ROWS = {"above": -174, "selected": 0, "below": 174, "two_below": 348}
MAX_GAP = .350  # processing/acquisition age, never arrival deadline
OBSERVATION_GAP = .400  # existing general route interval
OPERATION_LIMIT = 5.
# Only a local transition registration proposal, not a permitted row jump.
OFFSET_SEARCH = 12
# Conservative sharp-edge support (generated detailed/block art controls have
# ratio 1; their low-pass controls .0-.58). It is not a calibrated game-wide
# sharpness threshold. Smooth/unsupported artwork stays unconfirmed.
SHARP_RATIO = .65
STABLE_ART_MAE = 1.0
PROFILES = {f"E{int(arrival*1000)}_{int(settle*1000)}": (arrival, settle)
            for arrival in (.4, 1., 1.5) for settle in (.2, .3)}


def _finite_time(value):
    return type(value) in (int,float) and isfinite(value)


def _mae(a, b):
    if a is None or b is None or a.shape != b.shape:
        return None
    return float(np.abs(a.astype(np.int16)-b.astype(np.int16)).mean())


def _rgb(image, box):
    return np.asarray(image.crop(box).convert("RGB"), dtype=np.int16)


def _normalize(detector, image, geometry):
    """Mirror Detector's geometry rules without touching its caches/state."""
    if not isinstance(image, Image.Image):
        return None, None
    if geometry is not None:
        size, box, flip, angle = geometry
        if (size != image.size or flip != detector.flip_y or angle not in cap.TURN
                or box != cap.centered(size, angle in (90, 270))
                or detector.rotate != "auto" and int(detector.rotate) != angle):
            return None, None
        angles = [angle]
    elif detector.rotate != "auto":
        angles = [int(detector.rotate)]
    else:
        angles = [0, 180, 90, 270] if image.width <= image.height else [90, 270, 0, 180]
        if detector.last in angles:
            angles.remove(detector.last)
            angles.insert(0, detector.last)
    oriented = cap.oriented_pixels(image, detector.flip_y)
    for angle in angles:
        box = cap.centered(image.size, angle in (90, 270))
        if min(box[2]-box[0], box[3]-box[1]) < 320:
            continue
        candidate = (image.size, box, detector.flip_y, angle)
        norm = cap.normalized_rgb(oriented, candidate)
        if cap._ui_gate(norm):
            return norm, candidate
    return None, None


def _boundary(norm, row):
    """Broad light/dark junction independently visible within the row."""
    y = 1002 + row
    radius = OFFSET_SEARCH
    gray = np.asarray(norm.crop((748, y-radius-3, 1044, y+radius+3)).convert("L"))
    bright = (gray > 130).mean(axis=1) > .75
    dark = (gray < 90).mean(axis=1) > .75
    hits = [d for d in range(-radius, radius+1)
            if bright[radius+3+d-2:radius+3+d].all()
            and dark[radius+3+d:radius+3+d+2].all()]
    return hits[0] if len(hits) == 1 else None


def _shifted_row(norm, offset, dy):
    # Same original pitch and geometry/ink thresholds as the existing row
    # reader. Only the *common* offset is added; never search per title.
    if dy == 0:
        return cap._list_row_evidence(norm, offset, require_title=False)
    x, right = 748, 1044
    o = offset+dy
    gray = np.asarray(norm.crop((x,874+o,right,1053+o)).convert("L"))
    if (np.max((gray[:10] < 40).mean(axis=1)) < .90
            or np.count_nonzero((gray[123:127] > 130).mean(axis=1) > .75) < 2
            or np.median(gray[133:161]) > 90
            or (offset and np.max((gray[-9:] < 60).mean(axis=1)) < .90)):
        return None
    title = cap._right_title_mask(norm.crop((648,1002+o,1056,1044+o)))
    thumb = cap.small(norm.crop((578,884+o,724,972+o)), (24,16))
    if np.std(thumb.mean(axis=2)) < 12:
        return None
    return cap.RowEvidence(title, thumb)


def source_rois(detector,image,geometry):
    """Bounded source ROI evidence, no full-frame retention by this module."""
    norm,_=_normalize(detector,image,geometry)
    return (None,None) if norm is None else (_rgb(norm,LEFT),_rgb(norm,RIGHT))


def _rows(norm):
    boundaries = {name: _boundary(norm, offset) for name, offset in ROWS.items()}
    values = [v for v in boundaries.values() if v is not None]
    # Multiple disagreement is not evidence for any one offset. A zero
    # selected-row junction alone establishes a local stationary geometry,
    # never an inter-row movement. A nonzero shift needs >=2 boundaries.
    dy = (values[0] if values and len(set(values)) == 1
          and (len(values) >= 2 or boundaries['selected'] == 0) else None)
    rows = ({name: _shifted_row(norm, offset, dy) for name,offset in ROWS.items()}
            if dy is not None else {})
    return boundaries, dy, rows


@lru_cache(maxsize=48)
def _resampling_constraints(height, output, origin, source, cubic):
    """Project out the unknown source rows. Cache only geometry, never pixels."""
    block = 32
    rows = np.arange(height // block * block).reshape(-1, block)
    if height % block:
        rows = np.vstack((rows, np.arange(height-block,height)))
    # Keep the crop in its original output coordinates. No border RGB is read.
    pos = (origin + rows + .5) * source / output - .5
    columns = np.floor(pos[:,:1]) + np.arange(-1,block+2)
    distance = np.abs(pos[:,:,None] - columns[:,None,:])
    if cubic:
        # Catmull-Rom (Pillow BICUBIC). Truncate and renormalize at edges.
        x = distance
        weights = np.where(x < 1, 1 + x*x*(1.5*x-2.5),
                           np.where(x < 2, -.5*(x-1)*(x-2)**2, 0.))
    else:
        weights = np.maximum(0., 1.-distance)
    weights *= ((columns >= 0) & (columns < source))[:,None,:]
    weights /= weights.sum(axis=2, keepdims=True)
    residual = np.eye(block) - weights @ np.linalg.pinv(weights, rcond=1e-8)
    bound = np.abs(residual).sum(axis=2)
    # A cubic kernel's negative lobes can push a channel outside [0,255].
    # Bound the lost overshoot using the actual kernel at each output row.
    overshoot = -255 * np.minimum(weights, 0.).sum(axis=2)
    return rows, residual, bound, overshoot


def _fits_resampling(a, output, origin, source, cubic):
    rows, residual, bound, overshoot = _resampling_constraints(
        len(a), output, origin, source, cubic)
    if not np.any(bound > .5):
        return False
    # Reject a wrong hypothesis cheaply before checking every channel.
    for pixels in (a[:,::32], a):
        values = pixels[rows].reshape(*rows.shape,-1)
        error = residual @ values
        limit = .501 * bound[:,:,None] + 1e-8
        if cubic:
            # Saturated pixels allow one-sided clipping in addition to rounding.
            low = (values == 0) * overshoot[:,:,None]
            high = (values == 255) * overshoot[:,:,None]
            positive = np.maximum(residual,0.)
            negative = np.maximum(-residual,0.)
            if (np.any(error > limit + positive @ low + negative @ high)
                    or np.any(-error > limit + negative @ low + positive @ high)):
                return False
        elif np.any(np.abs(error) > limit):
            return False
    return True


def _resampling_fit(a, profile):
    """A spectral peak proposes a scale. Only a pixel fit can veto capture."""
    height = len(a)
    if height < 32 or not np.any(profile):
        return None
    _,top,_,bottom = cap._RECAPTURE_CENTER
    _,y,_,end = cap.BOXES['jacket']
    geometries = [(height,0)]
    if height == bottom-top:
        geometries.append((end-y,top))
    for output,origin in geometries:
        spectrum = np.abs(np.fft.rfft(profile, n=output))
        start = output // 8
        peak = start + int(spectrum[start:].argmax())
        # Above Nyquist the row frequency folds to output - source.
        for source in dict.fromkeys((output-peak, peak)):
            for cubic in (False,True):
                if _fits_resampling(a,output,origin,source,cubic):
                    return dict(source_height=source, output_height=output,
                                crop_top=origin, kernel='bicubic' if cubic else 'bilinear')
    return None


def _sharpness(art):
    a = np.asarray(art,dtype=np.float32)
    g = _gradient(a)
    strong, edge = g > 35, g > 8
    ratio = float(strong.sum()/max(1,edge.sum()))
    tiles = sum(float(tile.mean()) >= .008
                for r in np.array_split(strong,4,axis=0) for tile in np.array_split(r,4,axis=1))
    # Upsampling can preserve strong edges but impose a repeating grid
    # across unrelated rows/columns. Ignore broad composition (< 1/8 cycle per pixel).
    peaks, curvature, residuals = [], [], []
    for axis in (0, 1):
        delta = np.diff(a, axis=axis)
        magnitude = np.abs(delta)
        bend = np.abs(np.diff(delta,axis=axis))
        if axis == 0:
            vertical_profile = bend.mean(axis=(1,2))
        mean = max(.01, float(magnitude.mean()))
        curvature.append(float(bend.mean()/mean))
        # A 2x bilinear expansion has alternating slopes predictable
        # from their immediate neighbors, even without a spectral peak.
        d = np.moveaxis(delta,axis,0)
        residuals.append(float(np.abs(d[2:-1:2]-(d[1:-2:2]+d[3::2])*.5).mean()/mean))
        for band in (magnitude, bend):
            profile = band.max(axis=2).mean(axis=1-axis)
            spectrum = np.abs(np.fft.rfft(profile))
            peaks.append(float(spectrum[len(profile)//8:].max()/max(1., spectrum[0])))
    contrast, fraction = float(a.std()), float(strong.mean())
    checks = dict(contrast=contrast>=12, edges=fraction>=.0125, spread=tiles>=4,
                  no_grid=max(peaks)<.20, strong_edges=ratio>=SHARP_RATIO,
                  discrete_edges=ratio>=.95 and min(curvature)>=1.8,
                  no_linear_expansion=min(residuals)>.15,
                  native_detail=min(curvature)>=.80)
    sharp = (checks['contrast'] and checks['edges'] and checks['spread']
             and checks['no_linear_expansion'] and (checks['no_grid'] or checks['discrete_edges'])
             and (checks['strong_edges'] or checks['native_detail']))
    # Respect the existing discrete-edge exception. Repeated hard-edged
    # patterns can fit an aliased grid even without any interpolation.
    test_fit = sharp and not checks['discrete_edges']
    fit = _resampling_fit(a, vertical_profile) if test_fit else None
    linear = fit is not None and fit['kernel']=='bilinear'
    checks['no_bilinear_fit'] = not linear if test_fit else None
    checks['no_resampling_fit'] = (fit is None) if test_fit else None
    return sharp and fit is None, dict(resampling_fit=fit,
                       bilinear_source_height=fit['source_height'] if linear else None,
                       edge_ratio=ratio, strong_fraction=fraction, supported_tiles=tiles,
                       contrast=contrast, grid_peaks=peaks, curvature=curvature, residuals=residuals, checks=checks)


# Preserve every pixel read by inspect_frame, including the UI borders,
# four rows with registration margins, the badge and all five output crops.
_TAIL_BOXES = (cap.BOXES['jacket'], cap.BOXES['title'], cap.BOXES['levels'],
               (536, 688, 1056, 1413))
MAX_TAIL = 101  # five seconds at 50 ms, including both endpoints


@dataclass(frozen=True)
class PassivePixels:
    geometry: tuple
    regions: tuple

    @classmethod
    def capture(cls, detector, image, geometry):
        norm, geometry = _normalize(detector, image, geometry)
        if norm is None:
            raise ValueError('unverified passive geometry')
        return cls(geometry, tuple(norm.crop(box).tobytes() for box in _TAIL_BOXES))

    @property
    def jacket_rgb(self):
        return self.regions[_TAIL_BOXES.index(cap.BOXES['jacket'])]

    def restore(self):
        norm = Image.new('RGB', cap.SIZE)
        for box, data in zip(_TAIL_BOXES, self.regions):
            x,y,r,b = box
            norm.paste(Image.frombytes('RGB', (r-x,b-y), data), box)
        return norm


@dataclass(eq=False)
class FrameEvidence:
    kind: str
    reason: str
    geometry: tuple | None = None
    parts: dict | None = None
    slot: int | None = None
    levels: tuple | None = None
    tab_slot: int | None = None
    rows: dict = field(default_factory=dict)
    boundaries: dict = field(default_factory=dict)
    offset: int | None = None
    identity_ready: bool = False
    quality_ready: bool = False
    quality: dict = field(default_factory=dict)
    badge: dict = field(default_factory=dict)
    masks: tuple = ()
    left: np.ndarray | None = None
    right: np.ndarray | None = None
    registered_shift: bool = False

    @property
    def eligible(self):
        return self.kind == 'chart' and self.quality_ready and self.offset == 0

    @property
    def center(self):
        return None if self.parts is None else self.parts['jacket'].crop(cap._RECAPTURE_CENTER)


def inspect_frame(detector, image, geometry=None, *, full_observation=None):
    if isinstance(image, PassivePixels):
        norm, geometry = image.restore(), image.geometry
    else:
        norm, geometry = _normalize(detector, image, geometry)
    if norm is None:
        return FrameEvidence('unknown','selection_ui_or_geometry_unverified')
    if full_observation is not None and full_observation.kind == 'folder':
        return FrameEvidence('folder','explicit_folder',geometry)
    parts = cap.crops(norm)
    boundaries,dy,rows = _rows(norm)
    left,right = _rgb(norm,LEFT),_rgb(norm,RIGHT)
    sharp,quality = _sharpness(parts['jacket'].crop(cap._RECAPTURE_CENTER))
    name,_ = tab_measure(parts['levels'])
    tab = cap.SLOTS.index(name) if name in cap.SLOTS else None
    levels,details,_ = levels_measure(parts['levels'],detector.calibration['digits'])
    levels = tuple(levels)
    valid_numbers = (tab is not None and len(details)==4 and len(levels)==4
                     and all(d['status']=='recognized' for d in details[:3])
                     and details[3]['status'] in ('recognized','blank')
                     and all(v is None or 1<=v<=20 for v in levels)
                     and levels[tab] is not None
                     and (details[3]['status']!='blank' or cap._blank_cell(parts['levels'],(391,20,445,70))))
    badge = right_measure(parts['difficulty'],detector.calibration['right'],name,
                          levels[tab] if tab is not None else None)
    badge['coverage']=right_reference_coverage(detector.calibration['right'],name,
                                              levels[tab] if tab is not None else None)
    masks = cap._collection_text_masks(parts)
    identity_ready = (all(cap._ink(mask) for mask in masks)
                      and title_features({k+'.png':v for k,v in parts.items()}) is not None)
    state = FrameEvidence('unknown','chart_evidence_unverified',geometry,parts,tab,levels,tab,
                          rows,boundaries,dy,identity_ready,sharp,quality,badge,masks,left,right)
    if not valid_numbers:
        # Folder is independently recognized by the exact existing rule;
        # never turn a missing tab/empty panel into a playable chart.
        if tab is None:
            folder = cap._classify(norm,detector.calibration,geometry)
            if folder.kind == 'folder':
                state.kind,state.reason='folder','explicit_folder'
                return state
        state.reason='available_levels_or_tab_unverified';return state
    if badge['status']=='conflict':
        state.reason='badge_conflict';return state
    # Calibration absence alone does not disqualify. But a fully dark/blank
    # badge or no positive number ink cannot masquerade as an available chart.
    if (np.asarray(norm.crop((581,977,635,1021)).convert('L'))>180).sum()<60:
        state.reason='badge_number_ink_unverified';return state
    # A unique common registration permits negative evidence even when
    # offset rows cannot establish a positive capture or stable arrival.
    state.registered_shift = dy not in (None, 0) and rows.get('selected') is not None
    if dy != 0 or rows.get('selected') is None:
        state.reason='list_position_unverified';return state
    if not cap._thumbnail_match(norm):
        state.reason='left_right_art_mixed_or_unverified';return state
    state.kind='chart'
    state.reason=('quality_unverified' if not sharp else 'chart_verified' if identity_ready
                  else 'title_identity_unverified')
    if quality['resampling_fit'] is not None:
        state.reason=quality['resampling_fit']['kernel']+'_enlargement_detected'
    return state


def _internal_glyph_change(a,b):
    # Veto-only: same-position strong ink on both flanks of a contained
    # changed glyph. A translated marquee or common prefix alone is not a
    # matching flank, and an isolated pixel/photometric change is not ink.
    if a.shape!=b.shape or not cap._ink(a) or not cap._ink(b):return False
    x,y=a>35,b>35
    lost=x & ~y; gained=y & ~x
    if lost.sum()<8 or gained.sum()<8:return False
    delta=lost|gained
    cols=np.flatnonzero(delta.any(axis=0))
    if not len(cols) or cols[-1]-cols[0]>min(64,a.shape[1]//3):return False
    l,r=int(cols[0]),int(cols[-1])+1
    if l<12 or r+12>a.shape[1]:return False
    same=x&y
    return bool(same[:,:l].sum()>=35 and same[:,r:].sum()>=35
                and np.count_nonzero(same[:,:l].any(axis=0))>=10
                and np.count_nonzero(same[:,r:].any(axis=0))>=10)


def _fixed_conflict(a,b):
    return any(cap._different_text(x,y) or _internal_glyph_change(x,y) for x,y in zip(a,b))


def _same_center(a,b):
    # The thumbnail footprint covers only the upper jacket. A localized
    # overlay in the lower half must also veto a pinned capture.
    if a is b:
        return True
    left,right = a.center,b.center
    if left.tobytes()==right.tobytes():
        return True
    delta = np.abs(np.asarray(left,dtype=np.int16)-np.asarray(right,dtype=np.int16))
    return bool(delta.mean()<=STABLE_ART_MAE and np.count_nonzero(delta.max(axis=2)>35)<64)


def _same_state(a,b):
    return (a.geometry==b.geometry and a.slot==b.slot and a.levels==b.levels
            and a.offset==b.offset==0 and _mae(a.left,b.left)<=STABLE_ART_MAE
            and _mae(a.right,b.right)<=STABLE_ART_MAE and _same_center(a,b)
            and _mae(np.asarray(a.parts['levels']),np.asarray(b.parts['levels']))<=1.
            and _mae(np.asarray(a.parts['difficulty']),np.asarray(b.parts['difficulty']))<=1.)


def _neighbor_conflict(before,after,names):
    for name in names:
        a,b=before.get(name),after.get(name)
        if a is not None and b is not None and (a.compare_row(b)=='contradiction' or _internal_glyph_change(a.title,b.title)):
            return True
    return False


def same_static_selection(a,b):
    """Two independently eligible frames, no readable conflicting content."""
    return bool(a is not None and b is not None and a.eligible and b.eligible
                and _same_state(a,b) and not _fixed_conflict(a.masks,b.masks)
                and not _neighbor_conflict(a.rows,b.rows,ROWS))


def _detail_change(previous, current):
    """Directional evidence only for observations of the same slot."""
    if previous is None or previous.slot != current.slot or current.parts is None:
        return 'no_reference'
    if previous is current:
        return 'unchanged'
    before, after = previous.center, current.center
    if before.tobytes() == after.tobytes():
        return 'unchanged'
    # The gradient gain criterion makes these directions mutually exclusive.
    if detail_refinement(before, after):
        return 'refinement'
    if detail_refinement(after, before):
        return 'regression'
    return 'unverified_change'


class ManualCaptureWindow:
    """Explicit zero-key single capture; no fabricated Observation/song.

    A caller owns focus/F8/F9/receiver cancellation and must never use these
    facts to send a key. Only a current, eligible, independently stable frame
    can be returned. Once interrupted, this object cannot recover.
    """
    def __init__(self,detector,settle=.3):
        self.detector,self.settle=detector,settle
        self.geometry=self.generation=self.sequence=self.last_at=None
        self.first=self.previous=None
        self.count=0;self.start=self.last=None
        self.reason='awaiting_frame';self.failed=False;self.latest=None;self.accepted=None;self.last_chart=None;self.reference_sequence=None

    def _reset(self):
        self.first=self.previous=None
        self.count=0;self.start=self.last=None

    def _stop(self,reason):
        self.failed=True;self.reason=reason;self._reset()

    def observe(self,image,*,generation,sequence,at,now,sender_new=True):
        self.accepted=None
        if self.failed:return None
        if (generation is None or not sender_new or type(sequence) is not int or sequence<0
                or type(at) not in (int,float) or type(now) not in (int,float)
                or not isfinite(at) or not isfinite(now) or not at<=now<=at+MAX_GAP):
            self._stop('acquisition_unverified');return None
        if self.generation is not None and generation!=self.generation:
            self._stop('generation_changed');return None
        if self.sequence is not None:
            if sequence==self.sequence and at==self.last_at:return None
            if sequence<=self.sequence or at<=self.last_at or at>self.last_at+OBSERVATION_GAP:
                self._stop('acquisition_continuity_lost');return None
        self.generation,self.sequence,self.last_at=generation,sequence,at
        f=inspect_frame(self.detector,image,self.geometry)
        self.latest=f
        if self.geometry is not None and f.geometry!=self.geometry:
            self._stop('selection_geometry_or_ui_lost');return None
        if f.geometry is not None:self.geometry=f.geometry
        self.reason=f.reason
        change = _detail_change(self.last_chart, f)
        f.quality.update(reference_sequence=self.reference_sequence, direction=change)
        if change=='regression':
            self._stop('quality_regression');return None
        if f.kind=='chart':
            if change=='unverified_change' and not _same_center(self.last_chart,f):
                self._stop('refinement_unverified');return None
            self.last_chart,self.reference_sequence=f,sequence
        if not f.eligible:
            if f.reason=='badge_conflict' or f.kind=='folder':self._stop(f.reason)
            else:self._reset()
            return None
        if self.first is not None:
            if (_fixed_conflict(self.first.masks,f.masks) or _fixed_conflict(self.previous.masks,f.masks)
                    or _neighbor_conflict(self.first.rows,f.rows,ROWS)):
                self._stop('readable_row_or_title_conflict');return None
        if (change=='refinement' or self.first is None or not _same_state(self.first,f)
                or not _same_state(self.previous,f)):
            self._reset();self.first=f;self.start=at
        self.previous=f;self.last=at;self.count+=1
        if self.count>=3 and at>=self.start+self.settle:
            self.reason='stable_capture_only';self.accepted=f
            return f
        self.reason='awaiting_stability'
        return None


# A distinct title in a matched row remains a conflict even after a common
# offset has been established. Shared art needs independent text evidence.
def _mapped_pair(source,current):
    p=compare_jackets(source,current,include_text=True)
    if source is not None and current is not None and _internal_glyph_change(source.title,current.title):
        p.update(text='contradiction',text_checked=True,text_match=False)
    return p


def _row_hypotheses(before,after):
    # Use existing 0/1/2-row shape, additionally a reverse hypothesis.
    result=evaluate_rows(before,after,include_text=True).as_dict()
    maps={'zero':('selected','same_below','same_above','same_two_below'),
          'one':('above','expected','below'),
          'two':('skip_above','two_below')}
    pairs=result['pairs']
    for name,(a,b) in {'selected':('selected','selected'),'same_below':('below','below'),
                         'same_above':('above','above'),'same_two_below':('two_below','two_below'),
                         'above':('selected','above'),'expected':('below','selected'),
                         'below':('two_below','below'),'skip_above':('below','above'),
                         'two_below':('two_below','selected')}.items():
        old,new=before.get(a),after.get(b)
        if old is not None and new is not None and _internal_glyph_change(old.title,new.title):
            pairs[name].update(text='contradiction',text_checked=True,text_match=False)
    pairs.update(reverse_selected=_mapped_pair(before.get('above'),after.get('selected')),
                 reverse_below=_mapped_pair(before.get('selected'),after.get('below')))
    maps['reverse']=('reverse_selected','reverse_below')
    hypotheses={}
    for name,keys in maps.items():
        # Zero map requires selected and lower; optional if structurally
        # absent. Positive moved map still requires three explicit rows.
        if name=='zero':keys=tuple(k for i,k in enumerate(keys) if i<2 or pairs[k]['art_state']!='missing')
        states=[pairs[k] for k in keys]
        # A strong shared-art overlap is not sufficient; row text can reject
        # competing layouts even when art is identical.
        positive=all(p['art_state']=='match' and p['text']!='contradiction' for p in states)
        rejected=any(p['art_state']=='distinct' or p['text']=='contradiction' for p in states)
        hypotheses[name]={'pairs':list(keys),'art_matches':sum(p['art_state']=='match' for p in states),
                           'text_matches':sum(p['text']=='match' for p in states),
                           'positive':positive,'rejected':rejected}
    return result,hypotheses


def down_row_assessment(source,current_normalized):
    """Right-list displacement and common registration, no capture authority.

    ``source`` may be an existing pinned Point/Observation or a normalized
    image carrying the right rows. Images are not modified. Nonzero offsets
    cannot establish a final movement even when the compensated art agrees.
    """
    if isinstance(source,Image.Image):
        _,source_dy,before=_rows(source)
        if source_dy!=0:before={}
    else:
        before=observation_rows(source)
        if hasattr(source,'row_stable') and not source.row_stable:before['selected']=None
    boundaries,dy,after=_rows(current_normalized)
    return _down_assess(before,boundaries,dy,after)


def _down_assess(before,boundaries,dy,after):
    result,hyp=_row_hypotheses(before,after)
    one,zero,two,rev=(hyp[k] for k in ('one','zero','two','reverse'))
    detail={**result,'boundaries':boundaries,'offset':dy,'hypotheses':hyp,
            'outcome':'unknown','reason':'list_position_or_row_relation_unverified'}
    # Matching all three mapped artwork rows independently corroborates the
    # boundary offset; a single favorable title crop cannot shift its row.
    offset_supported=dy==0 or (dy is not None and (one['art_matches']==3 or any(
        hyp[name]['art_matches']>=2 for name in ('zero','two','reverse'))))
    detail['common_offset_supported']=bool(offset_supported)
    if not offset_supported:return detail
    # Strong positive skip/reverse evidence takes priority over any pending
    # aligned course. Zero/one competition must be ruled out independently.
    if two['positive'] and zero['rejected'] and one['rejected']:
        detail.update(outcome='skip',reason='two_row_match');return detail
    if rev['positive'] and zero['rejected'] and one['rejected']:
        detail.update(outcome='reverse',reason='reverse_row_match');return detail
    # A rejected mapping cannot veto an independently retained layout.
    if zero['positive']:
        if dy == 0 and one['rejected'] and two['rejected'] and not rev['positive']:
            detail.update(outcome='zero_row',reason='aligned_retained_source_layout')
        return detail
    # A true mismatch on a fully supported one-row artwork mapping is a
    # durable contradiction even if the list is registered off its origin.
    if one['art_matches']==3 and any(result['pairs'][k]['text']=='contradiction' for k in one['pairs']):
        detail.update(outcome='contradiction',reason='mapped_row_readable_title_conflict');return detail
    # At zero offset the legacy three-way row checks can independently veto
    # a readable contradiction even when art is uncertain. Do not propagate
    # raw unregistered title differences into this decision.
    if dy==0 and (one['art_matches']>=2 or result['distinct'] and zero['rejected']) and any(
            result['pairs'][k]['text']=='contradiction' for k in one['pairs']):
        detail.update(outcome='contradiction',reason='aligned_mapped_row_conflict');return detail
    if dy!=0:
        detail.update(outcome='transition',reason='common_list_registration_pending');return detail
    if one['positive'] and zero['rejected'] and two['rejected']:
        # Reject a positively competing reverse layout; absence of source
        # above is insufficient to prove reverse, but other pair rejections
        # and 3 distinct mapped rows make one-row displacement unique.
        if not rev['positive'] and (result['distinct'] or one['text_matches']>=2):
            detail.update(outcome='one_row',reason='aligned_three_row_relation');return detail
    return detail


class MethodE:
    """Replay one independent, bounded acquisition stream once for all windows."""
    def __init__(self,detector,source,key,*,generation,sequence,at,t_up=None,passive=False,
                 passive_start=None,up='RIGHT',source_observation=None,source_pixels=None):
        self.detector,self.source,self.key=detector,source,key
        self.generation,self.sequence,self.at=generation,sequence,at
        self.t_up,self.passive=t_up,passive
        self.origin=(passive_start if passive_start is not None else at) if passive else t_up
        self.up=up;self.source_observation=source_observation
        self.first_change=self.candidate=self.aligned=self.stable_start=self.quality_at=None
        self.first_failure=None;self.last_reason='awaiting_observation';self.last_outcome='unknown';self.seen_after=False
        self.current_linkage=None
        self.first=self.previous=None;self.previous_chart=None;self.detail_reference=None;self.count=0;self.records=[]
        self.results={name:{'candidate_at':None,'provisional_capture_at':None,
                           'movement_confirmed_at':None,'linkage':None} for name in PROFILES}
        self.cached=0;self.last_frame=None;self._raw_identity=None;self._last_move=None
        self.continuation_reason='not_evaluated';self.continuation_evidence=False
        self.source_left=None
        if source_observation is not None and source_observation.parts is not None:
            x,y,*_=cap.BOXES['jacket']
            self.source_left=_rgb(source_observation.parts['jacket'],(LEFT[0]-x,LEFT[1]-y,LEFT[2]-x,LEFT[3]-y))
        self.source_right_raw=None
        if source_pixels is not None:
            left,right=source_pixels
            if left is not None:self.source_left=left
            self.source_right_raw=right
        source_row=observation_rows(source).get('selected')
        self.source_right=source_row.thumbnail if source_row is not None else None
        self.source_masks=getattr(getattr(source,'sig',None),'titles',())
        if not _finite_time(self.origin) or not _finite_time(at) or self.origin<at or type(sequence) is not int:
            self.fail('release_or_time_unverified',at,sequence)

    def fail(self,reason,at=None,sequence=None):
        if self.first_failure is None:
            self.first_failure=dict(reason=reason,at=at if _finite_time(at) else None,
                                    sequence=sequence if type(sequence) is int else None)
        self.last_reason=self.first_failure['reason']

    def _reset(self):
        self.first=self.previous=None;self.count=0;self.stable_start=None

    def observe(self,image,*,generation,sequence,at,now,sender_new=True,gap_verified=True,
                full_observation=None,variant_approved=False):
        if self.first_failure is not None:
            if len(self.records)<64:self.records.append(dict(sequence=sequence if type(sequence) is int else None,
                                                            at=at if _finite_time(at) else None,ignored='after_sticky_stop'))
            return None
        if len(self.records)>=(MAX_TAIL if self.passive else 64):
            self.fail('observation_limit',at,sequence);return None
        if (generation!=self.generation or not sender_new or type(sequence) is not int
                or not all(_finite_time(x) for x in (at,now))
                or not at<=now<=at+MAX_GAP or not gap_verified):
            self.fail('acquisition_identity_or_freshness_unverified',at,sequence);return None
        if sequence==self.sequence and at==self.at:
            self.cached+=1;return None
        # The verified release divides pre-send evidence from acquisition
        # continuity after release. Host/key time is not a missing image.
        interval_origin=(max(self.at,self.origin) if not self.passive and not self.seen_after
                         and at>self.origin else self.at)
        if sequence<=self.sequence or at<=self.at or at>interval_origin+OBSERVATION_GAP:
            self.fail('acquisition_continuity_lost',at,sequence);return None
        self.sequence,self.at=sequence,at
        if at<=self.origin:return None
        self.seen_after=True
        if at>self.origin+OPERATION_LIMIT or now>self.origin+OPERATION_LIMIT:
            self.fail('operation_limit',at,sequence);return None
        # Byte-identical pixels may reuse *pure* readout work, not freshness.
        # An independent new sender publication has already been checked.
        old=self.last_frame
        raw_identity=(image.mode,image.size,sha256(image.tobytes()).digest()) if isinstance(image,Image.Image) else None
        if isinstance(image, PassivePixels):
            raw_identity = image
        same_pixels=(raw_identity is not None and raw_identity==self._raw_identity
                     and not (full_observation is not None and full_observation.kind=='folder'))
        f=old if same_pixels else inspect_frame(self.detector,image,getattr(self.source,'geometry',None),full_observation=full_observation)
        self._raw_identity=raw_identity;self.last_frame=f
        rec=dict(sequence=sequence,at=at,processed_at=now,kind=f.kind,reason=f.reason,
                 tab=f.tab_slot,slot=f.slot,levels=f.levels,offset=f.offset,boundaries=f.boundaries,
                 quality=f.quality,quality_ready=f.quality_ready,identity_ready=f.identity_ready,
                 badge_status=f.badge.get('status'),badge_reason=f.badge.get('reason'),
                 badge_coverage=f.badge.get('coverage'),badge_measured_slot=f.badge.get('matched_slot'),
                 badge_measured_level=f.badge.get('matched_level'),left_vs_source=_mae(self.source_left,f.left),
                 left_vs_previous=_mae(old.left if old else None,f.left),
                 right_vs_previous=_mae(old.right if old else None,f.right),
                 right_vs_source=_mae(self.source_right_raw,f.right),
                 left_vs_window_start=_mae(self.first.left if self.first else None,f.left),
                 right_vs_window_start=_mae(self.first.right if self.first else None,f.right))
        if self.passive and f.badge:
            # The left selection, label coverage and actual right pixels are distinct.
            rec['badge_components'] = {name: f.badge.get(name + '_details')
                                       for name in ('slot', 'level')}
        if self.key!='DOWN':
            coverage=expected_badge_coverage(self.detector,self.source,self.key,self.up,
                                              'LEFT' if self.up=='RIGHT' else 'RIGHT')
            rec['right_badge_diagnostic']=observed_badge_diagnostic(coverage,f.badge if f.badge else None)
        row=f.rows.get('selected')
        rec['right_vs_source_thumbnail']=_mae(self.source_right,row.thumbnail if row else None)
        if f.masks:
            from tools.select_collection_marquee import translation
            rec['pane_ink']=[bool(cap._ink(m)) for m in f.masks]
            rec['pane_motion']=[translation(a,b) if cap._ink(a) and cap._ink(b) else None
                                for a,b in zip(old.masks,f.masks)] if old is not None and old.masks else [None]*3
        self.records.append(rec)
        if f.kind=='folder':
            self.fail('folder_boundary',at,sequence);return rec
        if f.geometry is None:
            self.fail('selection_ui_or_geometry_lost',at,sequence);return rec
        if self.key=='DOWN':
            before=observation_rows(self.source)
            if hasattr(self.source,'row_stable') and not self.source.row_stable:before['selected']=None
            move=self._last_move if same_pixels and self._last_move is not None else _down_assess(before,f.boundaries,f.offset,f.rows)
            self._last_move=move
            rec['row']=move
            outcome=move['outcome']
            if self.first_change is None and ((rec['left_vs_source'] or 0)>=18
                    or (rec['right_vs_source_thumbnail'] or 0)>=18 or outcome in ('transition','one_row','skip','reverse','contradiction')):
                self.first_change=at
            if outcome in ('skip','reverse','contradiction'):
                self.fail(move['reason'],at,sequence);return rec
            if outcome=='zero_row' and self.candidate is not None:
                self.fail('source_layout_returned',at,sequence);return rec
            arrived=outcome=='one_row'
            if arrived and self.source_observation is not None and self.source_observation.sig is not None and f.parts is not None:
                current_sig=full_observation.sig if full_observation is not None and full_observation.sig is not None else cap.Signature.make(f.parts)
                if self.source_observation.sig.mixed_fixed_titles(current_sig):
                    self.fail('readable_old_new_title_mix',at,sequence);return rec
        else:
            target=self.source.slot+(1 if self.key==self.up else -1)
            old_slot=self.source.slot
            if f.tab_slot is not None and f.tab_slot!=old_slot and self.first_change is None:self.first_change=at
            if f.tab_slot is not None and f.tab_slot not in (old_slot,target):
                self.fail('unexpected_difficulty',at,sequence);return rec
            if f.tab_slot==old_slot and self.candidate is not None:
                self.fail('source_slot_returned',at,sequence);return rec
            if target<0 or target>=len(self.source.levels) or self.source.levels[target] is None:
                self.fail('expected_slot_unavailable',at,sequence);return rec
            arrived=f.tab_slot==target
            outcome='expected_slot' if arrived else 'zero_slot' if f.tab_slot==old_slot else 'unknown'
            levels_readable = f.kind=='chart' or f.registered_shift
            source_readable = f.tab_slot==old_slot and levels_readable
            if (arrived or f.tab_slot==old_slot) and levels_readable and f.levels!=tuple(self.source.levels):
                self.fail('destination_levels_changed' if arrived else 'source_levels_changed',at,sequence);return rec
            if ((arrived or f.tab_slot==old_slot) and self.source_masks and f.masks
                    and _fixed_conflict(self.source_masks,f.masks) and not (arrived and variant_approved)):
                self.fail('unapproved_readable_title_conflict',at,sequence);return rec
            if (arrived or source_readable) and _neighbor_conflict(
                    observation_rows(self.source),f.rows,('above','below','two_below')):
                self.fail('retained_neighbor_conflict',at,sequence);return rec
        # A future continue candidate needs identity/position evidence
        # independent of art stability and the hypothetical capture bit.
        self.continuation_evidence=False;self.continuation_reason='position_link_unverified'
        self.current_linkage=None
        if arrived:
            if self.key=='DOWN':
                self.continuation_evidence=True;self.continuation_reason='unique_aligned_row_relation'
                self.current_linkage=('proposal_candidate' if f.identity_ready and move['pairs']['expected']['text']=='match'
                                      else 'manual_link_required')
            else:
                before=observation_rows(self.source)
                retained=[_mapped_pair(before.get(k),f.rows.get(k)) for k in ('above','below','two_below')]
                row_links=sum(p['art_state']=='match' and p['text']=='match' for p in retained)
                pane_links=bool(self.source_masks and f.masks and all(cap.text_matches(x,y) for x,y in zip(self.source_masks,f.masks)))
                self.continuation_evidence=bool(row_links>=2 or pane_links or variant_approved)
                if self.continuation_evidence:self.continuation_reason='retained_independent_identity_or_position'
                self.current_linkage=('proposal_candidate' if f.identity_ready and (pane_links or variant_approved)
                                      else 'manual_link_required')
        self.last_outcome=outcome
        rec['movement']=outcome
        for name,(arrival,_) in PROFILES.items():
            r=self.results[name]
            if self.first_change is not None and r['candidate_at'] is None and (self.passive or self.first_change<=self.origin+arrival):
                r['candidate_at']=self.first_change
        if arrived and self.candidate is None:
            self.candidate=at;self.aligned=at
        change = 'no_reference'
        if arrived:
            ref, ref_seq = self.detail_reference or (None, None)
            change = _detail_change(ref, f)
            rec['quality'] = dict(f.quality, reference_sequence=ref_seq, direction=change)
            if change=='regression':
                self.fail('quality_regression',at,sequence);return rec
            if f.kind=='chart':
                if change=='unverified_change' and not _same_center(ref,f):
                    self.fail('refinement_unverified',at,sequence);return rec
                self.detail_reference = f, sequence
        # Passive DOWN has no capture/continuation authority. Its stable
        # row evidence remains meaningful without capture-grade artwork.
        position_only = self.passive and self.key=='DOWN' and f.kind=='chart' and f.offset==0
        if self.candidate is None or not arrived or not (f.eligible or position_only):
            if any(r['movement_confirmed_at'] is not None for r in self.results.values()):
                self.fail('post_stability_continuity_unverified',at,sequence);return rec
            if f.reason=='badge_conflict' and old is not None and old.reason=='badge_conflict':
                self.fail('persistent_badge_conflict',at,sequence);return rec
            self._reset();self.last_reason=f.reason if arrived else 'movement_or_alignment_unverified';return rec
        if self.previous_chart is not None:
            if _fixed_conflict(self.previous_chart.masks,f.masks) or _neighbor_conflict(self.previous_chart.rows,f.rows,ROWS):
                self.fail('stable_readable_content_conflict',at,sequence);return rec
            refining = (position_only and change=='refinement'
                        and self.previous_chart.levels==f.levels and self.previous_chart.slot==f.slot)
            if (any(r['movement_confirmed_at'] is not None for r in self.results.values())
                    and not refining and not _same_state(self.previous_chart,f)):
                self.fail('post_stability_content_change',at,sequence);return rec
        self.previous_chart=f
        if (change=='refinement' or self.first is None or not _same_state(self.first,f)
                or not _same_state(self.previous,f)):
            self._reset();self.first=f;self.stable_start=at
        self.previous=f;self.count+=1
        if f.eligible and self.quality_at is None:self.quality_at=at
        for name,(arrival,settle) in PROFILES.items():
            r=self.results[name]
            # Candidate clock uses independently observed first change, not
            # the time when all title fields were read. Manual DOWN has no
            # release time and does not evaluate arrival deadlines.
            arrival_at=self.first_change if self.first_change is not None else self.candidate
            if not self.passive and arrival_at>self.origin+arrival:continue
            if r['candidate_at'] is None:r['candidate_at']=arrival_at
            if self.count>=3 and at>=self.stable_start+settle:
                if r['movement_confirmed_at'] is None:
                    r['movement_confirmed_at']=at
                    r['stable_start_at']=self.stable_start;r['stable_complete_at']=at;r['stable_frames']=self.count
                    r['linkage']=self.current_linkage or 'manual_link_required'
                    if not self.passive:r['provisional_capture_at']=at
        self.last_reason='awaiting_stability'
        if any(r['movement_confirmed_at'] is not None for r in self.results.values()):
            self.last_reason='eligible_stability_observed' if f.eligible else 'movement_only_quality_unverified'
        return rec

    def finish(self,*,incomplete=False):
        profiles={}
        for name,(arrival,settle) in PROFILES.items():
            r=dict(self.results[name]);confirmed=r['movement_confirmed_at'] is not None and self.first_failure is None and not incomplete
            r.update(status=('observation_incomplete' if incomplete else 'folder_boundary' if self.first_failure and self.first_failure['reason']=='folder_boundary' else 'stopped' if self.first_failure is not None
                             else 'movement_confirmed' if confirmed else 'unconfirmed'),
                     movement_confirmed=confirmed,
                     capture_possible_at=r['provisional_capture_at'] if confirmed and not self.passive else None,
                     continue_candidate=bool(confirmed and not self.passive and self.continuation_evidence),
                     continue_reason=self.continuation_reason,
                     next_key_permission='not_authorized',
                     reason=self.first_failure['reason'] if self.first_failure else self.last_reason,
                     arrival_deadline=None if self.passive or not _finite_time(self.origin) else self.origin+arrival,
                     settle_seconds=settle)
            profiles[name]=r
        return dict(method='E',comparison_only=True,key=self.key,passive=self.passive,
                    first_change_at=self.first_change,candidate_at=self.candidate,aligned_at=self.aligned,
                    stable_start_at=self.stable_start,stable_frames=self.count,quality_at=self.quality_at,
                    first_failure=self.first_failure,last_outcome=self.last_outcome,cached_count=self.cached,
                    current_linkage=self.current_linkage,
                    profiles=profiles,frames=self.records)
