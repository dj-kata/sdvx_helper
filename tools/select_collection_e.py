"""Quality and static selection checks for explicit Manual CaptureOnly."""
from dataclasses import dataclass, field
from functools import lru_cache
from math import isfinite

import numpy as np
from PIL import Image

from tools import select_collection_capture as cap
from tools.select_collection_quality import detail_refinement, _gradient
from tools.select_propose_image import (levels_measure, right_measure, right_reference_coverage,
                                     tab_measure, title_features)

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


def inspect_frame(detector, image, geometry=None):
    norm, geometry = _normalize(detector, image, geometry)
    if norm is None:
        return FrameEvidence('unknown','selection_ui_or_geometry_unverified')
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
            folder = cap.classify(norm,detector.calibration,geometry)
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
        if a is not None and b is not None and (a.contradicts(b) or _internal_glyph_change(a.title,b.title)):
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
