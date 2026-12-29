"""Pinned F8 selection evidence, separate from traversal and duplicate rules.

Corroborated title motion can delay the original explicit start.
No moving observation can authorize a save, and there is no re-arming.
"""
from __future__ import annotations

from math import isfinite
from dataclasses import dataclass

import numpy as np

from tools import select_collection_capture as cap
from tools.select_collection_route import Point, guard, Halt
from tools.select_propose_image import DIGIT_BLANK_MAX, DIGIT_HEIGHT, DIGIT_WIDTH, DIGIT_X

START_MOTION_WAIT = 2.8
_NAMES = ("left title", "artist", "right title")


def _same_position(a, b):
    return (a.shape == b.shape and cap._ink(a) and cap._ink(b)
            and np.max(np.abs(a-b)) <= 3)


def _complete(a):
    ys, xs = np.where(a > 20)
    return (len(xs) >= 45 and np.ptp(xs) >= 12 and np.ptp(ys) >= 5
            and xs.min() >= 2 and xs.max() < a.shape[1]-22)


def _position_shift(a, b):
    """Classify strong displacement evidence independently of coarse match.

    A near match at zero offset must not hide a much better nonzero alignment.
    Inspect the *entire* overlapping pane, not a substring or edge-column
    contact. Require broad supported ink, most of the energy, and substantial
    differences at zero offset inside the overlap. Multiple comparable
    translations are ambiguous, not evidence of a particular motion.
    """
    if a.shape != b.shape or not cap._ink(a) or not cap._ink(b):
        return None
    zero = np.abs(a-b)
    if np.count_nonzero(zero > 20) < 6:
        # Tiny stationary photometric differences do not establish movement.
        return None
    width = a.shape[1]
    energy_a, energy_b = int(a.sum()), int(b.sum())
    _, ax = np.nonzero(a > 20)
    _, bx = np.nonzero(b > 20)
    if len(ax) < 45 or len(bx) < 45:
        return None
    span = min(int(np.ptp(ax)), int(np.ptp(bx)))
    # The part carrying ink must be broad relative to the observed title.
    # The full canvas overlap remains at least 75%; don't accept a tiny
    # trailing fragment of a longer visible title.
    required_span = max(16, .70*span)
    matches = 0
    suspect = False
    for dx in range(1, min(96, width//4)+1):
        if np.count_nonzero(zero[:, dx:width-dx] > 20) < 6:
            continue
        for x, y, stationary in ((a[:, dx:], b[:, :-dx], zero[:, dx:]),
                                  (a[:, :-dx], b[:, dx:], zero[:, :-dx])):
            delta = np.abs(x-y)
            strict = np.max(delta) <= 3
            if not strict:
                # This is a veto, not a more permissive position witness.
                # Compare residuals on equally sized overlaps: a broad
                # improvement despite photometric/noise differences means
                # the original position cannot safely be called stationary.
                strong = stationary > 20
                strong_count = np.count_nonzero(strong)
                if (strong_count < 6
                        or np.count_nonzero(delta > 20) > .25*strong_count
                        or int(delta.sum()) > .40*int(stationary.sum())):
                    continue
            ys, xs = np.where(x > 20)
            if (len(xs) < 45 or np.ptp(xs) < required_span or np.ptp(ys) < 5
                    or int(x.sum()) < .70*energy_a or int(y.sum()) < .70*energy_b):
                continue
            if strict:
                matches += 1
                if matches > 1:
                    return "ambiguous"
                continue
            # Require substantial mutually aligned glyph support, not
            # a matching short fragment, scattered noise, or blank space.
            common_y, common_x = np.where((x > 20) & (y > 20))
            _, changing_x = np.where(strong)
            if (len(common_x) >= 45 and np.ptp(common_x) >= required_span
                    and np.ptp(common_y) >= 5
                    and np.ptp(changing_x) >= max(12, .25*span)
                    and int(delta.sum()) <= .10*int(x.sum()+y.sum())):
                suspect = True
    if matches == 1:
        return "unique"
    # A possible marquee with no unique, stringent position witness is not
    # a stationary observation. Do not call it a measured displacement.
    if suspect or cap._matching_text_shift(a, b):
        return "ambiguous"
    return None


def _edge_shading(a, b, contour):
    """Recognize a connected light/shadow change, not a free border mask."""
    changed = a != b
    if np.any(a < b) and np.any(a > b):
        return False
    height, width = a.shape
    y, x = np.indices(a.shape)
    distance = np.minimum(np.minimum(y, height-1-y), np.minimum(x, width-1-x))
    # A panel edge cannot explain changes in solid strokes in the interior.
    outside = changed & ~contour
    if np.any(outside & (distance >= min(height, width) / 8)):
        return False
    crossing = (a >= .5) != (b >= .5)
    if np.any(crossing & ~contour & (distance > 0)):
        return False
    # Keep the same strong interior foreground, even on glyphs reaching
    # the cell edge. A flat new patch in the corner is not shading.
    core = (distance > 0) & ~contour & (np.maximum(a, b) >= .8)
    if not core.any() or np.any(core & (np.minimum(a, b) < .5)):
        return False

    # Label the sparse differences with 8-connectivity. Off-contour
    # fragments must each follow an edge. Interior threshold crossings
    # need support from adjacent changes on the existing glyph.
    remaining = set(zip(*np.nonzero(changed)))
    total = len(remaining)
    # Quantization can leave scattered rounding differences on solid
    # foreground at the rim. They cannot establish shading themselves.
    rounded_ink = (distance == 0) & (np.minimum(a, b) >= .8) & (np.maximum(a, b) < 1)
    # digit_crop uses 85 levels of contrast. Compare integer steps so
    # floating-point rounding is symmetric at both ends of the range.
    quantized = np.all(np.abs(np.rint(a*85) - np.rint(b*85)) <= 1)
    detached = 0
    largest = 0
    while remaining:
        group = [remaining.pop()]
        for row, col in group:
            for yy in range(row-1, row+2):
                for xx in range(col-1, col+2):
                    if (yy, xx) in remaining:
                        remaining.remove((yy, xx))
                        group.append((yy, xx))
        index = tuple(zip(*group))
        border = np.count_nonzero(distance[index] == 0)
        if outside[index].any() and border < 2:
            if not (quantized and rounded_ink[index].all()):
                return False
            detached += len(group)
        if crossing[index].any() and len(group) < 3:
            return False
        if (border >= 3 and len(group) >= max(6, total / 4)
                and np.ptp(index[0]) and np.ptp(index[1])
                and min(np.ptp(a[index]), np.ptp(b[index])) >= .125):
            largest = max(largest, len(group))
    return largest > 0 and (not detached or largest > total / 2)


def _panel_shading(before, after, index):
    """Find one illumination change supported by both ends of a digit pair.

    Work before min-channel clipping. Rounding can leave almost no signal
    in one normalized digit even when the RGB gradient spans both corners.
    """
    x = DIGIT_X[index]
    box = (x, 20, x + 2 * DIGIT_WIDTH, 20 + DIGIT_HEIGHT)
    a, b = (np.asarray(im.crop(box).convert("RGB"), dtype=np.int16) for im in (before, after))
    diff = b - a
    if diff.min() < 0 < diff.max():
        return None
    strength = np.abs(diff)
    peak = strength.max()
    # Stay below a quarter of the digit contrast range. Require evidence
    # across the spectrum and exclude broad overlays on the panel.
    if not 0 < peak < .25 * 85 or not strength.any(axis=(0, 1)).all():
        return None
    changed = strength.any(axis=2)
    if changed.sum() > changed.size / 4:
        return None
    neighbors = np.lib.stride_tricks.sliding_window_view(np.pad(changed, 1), (3, 3)).sum(axis=(2, 3))
    radius = min(changed.shape) // 4

    def gradient(region):
        mask = changed[region]
        return (mask[0].sum() >= 3 and neighbors[region].max() >= 6
                and strength[region].max() >= peak / 2
                and strength[region].any(axis=(0, 1)).sum() >= 2
                and min(np.ptp(im[region].min(axis=2)[mask]) for im in (a, b)) >= .125 * 85)

    for rows in (slice(0, radius), slice(None, -radius-1, -1)):
        corners = ((rows, slice(0, radius)), (rows, slice(-radius, None)))
        if all(gradient(region) for region in corners):
            supported = np.zeros_like(changed)
            for region in corners:
                supported[region] = True
            if strength[supported].max() == peak:
                return supported, neighbors
    return None


def _supported_contour(a, b, contour, corners, neighbors):
    """Corroborate rounding at the stroke boundary and at the lit rim."""
    low, high = np.minimum(a, b), np.maximum(a, b)
    changed = low != high
    crossing = (low < .5) & (high >= .5)
    y, x = np.indices(a.shape)
    distance = np.minimum.reduce((y, x, a.shape[0]-1-y, a.shape[1]-1-x))
    core = (distance > 0) & ~contour & (high >= .8)
    if not core.any() or np.any(core & (low < .5)):
        return False
    # A flip still needs nearby stable foreground and background. Neither
    # an isolated dot nor an unrelated change inside a stroke qualifies.
    def nearby(mask):
        return np.lib.stride_tricks.sliding_window_view(np.pad(mask, 3), (7, 7)).any(axis=(2, 3))

    if crossing.any() and np.any(crossing & ((neighbors < 3) | ~nearby(low >= .5) | ~nearby(high < .5))):
        return False
    # As in the single-digit check, rounding on already solid ink cannot
    # establish shading. Restrict it to the edge between the two witnesses.
    rounded = np.rint(high*85) - np.rint(low*85) <= 1
    lit_edge = corners.any(axis=1)[:, None] & ((y == 0) | (y == a.shape[0]-1))
    rounded_ink = rounded & lit_edge & (low >= .8) & (high < 1)
    outside = changed & ~contour & ~rounded_ink
    if np.any(outside & (~corners | (distance >= min(a.shape)/8))):
        return False
    isolated = changed & (neighbors == 1)
    return not np.any(isolated & ~(rounded_ink | (rounded & contour)))


def _outline_difference(a, b, *, panel=None):
    """Reject unless both normalized digits describe the same strokes in place.

    There is no translation search. Check panel shading separately from
    antialiasing on the shared contour. Both must preserve stroke position.
    """
    left, right = a >= .5, b >= .5
    common = left & right
    if not common.any() or not (a.max() >= .8 and b.max() >= .8):
        return "insufficient shared ink"
    delta = np.abs(a - b)
    if delta.max() >= .5:
        return "strong contrast change"
    if np.count_nonzero(left ^ right) > .08 * common.sum():
        return "stroke shape changed"
    # The shared contour needs both stable ink and stable background.
    def touches(mask):
        windows = np.lib.stride_tricks.sliding_window_view(np.pad(mask, 1), (3, 3))
        return windows.any(axis=(2, 3))

    changed = delta > 0
    contour = touches(common) & touches(~(left | right))
    outside = changed & ~contour
    edge = (_supported_contour(a, b, contour, *panel) if panel is not None
            else outside.any() and _edge_shading(a, b, contour))
    if outside.any() and not edge:
        # Only a distributed background fluctuation below the existing
        # blank signal floor may extend beyond a stroke's contour.
        background = np.maximum(a, b) <= DIGIT_BLANK_MAX
        if np.any(outside & ~background) or outside.sum() < .5 * background.sum():
            return "change outside shared contour"
        delta = np.where(contour, delta, 0)
        if not delta.any():
            return None
    # A rendering pulse is distributed along the glyph. Reject isolated
    # defects and opposite-edge changes that move the center of mass.
    y, x = np.nonzero(common)
    dy, dx = np.nonzero(delta >= .25 * delta.max())
    if not edge and (np.ptp(dy) < .5 * np.ptp(y) or np.ptp(dx) < .5 * np.ptp(x)):
        # A weak rim gradient can be entirely inside the shared contour.
        # Require the same connected tonal evidence and a stable silhouette.
        if (outside.any() or np.any(left ^ right) or delta.max() >= .125
                or not _edge_shading(a, b, contour)):
            return "localized contour change"
    ink_a = np.where(a > DIGIT_BLANK_MAX, a, 0)
    ink_b = np.where(b > DIGIT_BLANK_MAX, b, 0)
    for axis in (0, 1):
        weights = np.arange(a.shape[1-axis])
        shift = (np.average(weights, weights=ink_a.sum(axis=axis))
                 - np.average(weights, weights=ink_b.sum(axis=axis)))
        if abs(shift) > .25:
            return "stroke position changed"
    return None


def _glow_erases_detail(dim, bright, light):
    """Test local RGB structure before discounting the measured highlight.

    A light pulse can cross the ink threshold, but a uniform replacement
    of a textured stroke is not evidence of illumination. Check both
    endpoints, including neighborhoods straddling the highlight boundary.
    """
    def tiles(image):
        return np.lib.stride_tricks.sliding_window_view(image, (2, 2), axis=(0, 1))

    affected = tiles(light).any(axis=(-1, -2))
    a, b = tiles(dim), tiles(bright)
    for flat, other in ((a, b), (b, a)):
        # Allow rounding and clipping to the blank signal floor. Detect
        # texture collapse across any channel, not just the minimum RGB.
        uniform = np.ptp(flat, axis=(-1, -2)).max(axis=2) <= 2
        ink = flat.min(axis=2)
        visible = ink.max(axis=(-1, -2)) > 155
        textured = np.ptp(other, axis=(-1, -2)).max(axis=2) >= .125 * 85
        # The digit mask uses the minimum channel. A color gradient in
        # a non-limiting channel cannot restore erased stroke contrast.
        erased = ((np.ptp(ink, axis=(-1, -2)) == 0)
                  & (np.ptp(other.min(axis=2), axis=(-1, -2)) >= .125 * 85))
        if np.any(affected & visible & ((uniform & textured) | erased)):
            return True
    return False


def _departed_crossing_support(band, digits, crossing, light, tail):
    """Raw column path and unchanged-class neighboring support for a fade."""
    strength = digits.max(axis=2)
    edge = band[-1].max(axis=1) > 0
    flow = np.logical_and.accumulate(
        np.vstack((edge, strength > 0)), axis=0)[1:]
    stable_flow = np.logical_and.accumulate(
        np.vstack((edge, (strength > 0) & ~crossing)), axis=0)[1:]
    adjacent = np.zeros_like(crossing)
    adjacent[:, 1:] |= (stable_flow[:, :-1]
                        & (strength[:, 1:] <= strength[:, :-1])
                        & np.all(digits[:, 1:] <= digits[:, :-1]+1, axis=2))
    adjacent[:, :-1] |= (stable_flow[:, 1:]
                         & (strength[:, :-1] <= strength[:, 1:])
                         & np.all(digits[:, :-1] <= digits[:, 1:]+1, axis=2))
    return flow, adjacent, (light & tail & flow) | (flow & adjacent)


def _glow_preserves_digits(before, after, index, *, departed=False):
    """Corroborate a selected-frame pulse independently of both glyphs.

    The exterior strip supplies direction, channel amplitudes and scale.
    Neither the digit readings nor the size of a corner delta prove a pulse.
    """
    x = DIGIT_X[index]
    top = 20
    depth = DIGIT_HEIGHT // 5
    box = (x, top-depth, x+2*DIGIT_WIDTH, top+DIGIT_HEIGHT)
    a, b = (np.asarray(im.crop(box).convert("RGB"), dtype=np.int16) for im in (before, after))
    if a[:depth].sum() > b[:depth].sum():
        a, b = b, a
    diff = b - a
    if diff.min() < 0:
        return False
    band, digits = diff[:depth], diff[depth:]
    scale = band.max(axis=(0, 1))
    peak = scale.max()
    width = digits.shape[1]
    if (not peak or np.any(band.sum(axis=(0, 1)) < width/6)
            or band.any(axis=(0, 2)).sum() < width/6):
        return False

    # Both ends must carry the dominant colors of the exterior illumination.
    # Allow integer rounding and attenuation, not an unrelated color spike.
    channels = np.argsort(scale)[-2:]
    if np.any(digits > scale * 1.25 + 1):
        return False
    radius = DIGIT_WIDTH // 2
    strength = digits.max(axis=2)
    for side in (digits[:radius, :radius], digits[:radius, -radius:]):
        amplitude = side.max(axis=(0, 1))
        # Strong, flat blocks are not a fading highlight. For small
        # signals integer rounding can eliminate intermediate shades.
        intensity = side.max(axis=2)
        if peak > .2*85 and not np.any((intensity >= peak/4) & (intensity < .75*peak)):
            return False
        if (side.any(axis=2).sum() < 4 or amplitude.max() < peak/2
                or np.any(amplitude[channels] + 1 < .75 * scale[channels])):
            return False

    # A saturated corner can change the apparent center of mass. Separate
    # only the measured, edge-connected highlight from the interior shape.
    y, x = np.indices(strength.shape)
    distance = np.minimum.reduce((y, x, width-1-x, DIGIT_HEIGHT-1-y))
    corners = (y < radius) & ((x < radius) | (x >= width-radius))
    rim = corners & (distance < DIGIT_WIDTH/8)
    light = (strength >= .25 * peak) & rim
    if not light[:, 0].any() or not light[:, -1].any():
        return False
    low, high = (np.clip(im[depth:].min(axis=2)-155, 0, 85) for im in (a, b))
    delta = high-low
    strong = delta > .2*85
    if np.any(strong & ~light):
        return False
    # A fading tail is only evidence in a column that remains illuminated
    # all the way from the band. It cannot justify a detached highlight.
    tail = rim & np.logical_and.accumulate(strength > 0, axis=0)
    if np.any(strong & ~tail):
        return False
    if departed:
        # A weak change can cross the binary stroke boundary without
        # exceeding the strong-delta limit. In a departed slot this is
        # potential glyph damage, not necessarily the old tab's fade.
        # Outside the measured corner light require an uninterrupted
        # raw-RGB path from the exterior strip, corroborated by a
        # neighboring column whose binary class remains unchanged.
        crossing = (low < .5*85) & (high >= .5*85)
        _, _, crossing_supported = _departed_crossing_support(
            band, digits, crossing, light, tail)
        if np.any(crossing & ~crossing_supported):
            return False
    # A strong change cannot have a different color from the pulse
    # across a whole neighborhood. Individual channels can clip locally.
    unsupported = strong & (digits[:, :, channels].min(axis=2) + 1 < strength/2)
    if (np.any(unsupported[:, 1:] & unsupported[:, :-1])
            or np.any(unsupported[1:] & unsupported[:-1])
            or _glow_erases_detail(a[depth:], b[depth:], light)):
        return False
    # The strongest changes must taper into the surrounding gradient.
    local = np.lib.stride_tricks.sliding_window_view(np.pad(strength, 1), (3, 3))
    supported = (local >= strength[:, :, None, None]/3).sum(axis=(2, 3)) >= 3
    if np.any(strong & ~supported):
        return False
    for pos in (0, DIGIT_WIDTH):
        region = np.s_[:, pos:pos+DIGIT_WIDTH]
        lo, hi, lit = low[region], high[region], light[region]
        stable = lo == hi
        ink, background = lo >= .5*85, hi < .5*85
        if (stable.mean() < .8 or not (stable & (lo >= .8*85) & ~lit).any()
                or not (stable & background & ~lit).any()
                or (~(ink | background)).sum() > .08*ink.sum()):
            return False

        def touches(mask):
            return np.lib.stride_tricks.sliding_window_view(np.pad(mask, 1), (3, 3)).any(axis=(2, 3))

        contour = touches(ink) & touches(background)
        # At the fringe of a highlight the same stroke can remain
        # solid while its intensity varies less than the edge peak.
        solid = lo >= .8*85
        rounding = solid & (((distance[region] == 0) & (hi-lo <= DIGIT_BLANK_MAX*85))
                            | touches(lit))
        # The fading tail may lie on already solid ink or on background.
        # Require the same binary class and a locally supported falloff.
        fading = np.zeros_like(lit)
        fading[1:] = lit[:-1] & (strength[region][1:] < strength[region][:-1])
        rounding |= tail[region] & (ink | background) & (supported[region] | fading)
        if np.any(~stable & ~lit & ~contour & ~rounding):
            return False
        for axis in (0, 1):
            weights = np.arange(lo.shape[1-axis])
            centers = [np.average(weights, weights=np.where(lit, 0, im).sum(axis=axis))
                       for im in (lo, hi)]
            if abs(centers[0]-centers[1]) > .25:
                return False
    return True


class SelectionRejected(Halt):
    """Machine-readable comparison failure separate from the console message."""
    def __init__(self, message, code, digits=None):
        super().__init__(message)
        self.code = code
        self.digits = digits


def _departed_glow_fades(before, after, index):
    """A decreasing, independently witnessed selected-tab illumination.

    Only a route-proven horizontal departure can supply the old slot.
    The unselected glyph check is otherwise unchanged. The existing glow
    proof checks both glyphs, exterior illumination, color and occlusion.
    """
    x = DIGIT_X[index]
    box = (x, 20-DIGIT_HEIGHT//5, x+2*DIGIT_WIDTH, 20+DIGIT_HEIGHT)
    a, b = (np.asarray(im.crop(box).convert("RGB"), dtype=np.int16) for im in (before, after))
    return bool(np.all(b <= a) and _glow_preserves_digits(before, after, index, departed=True))


def departed_glow_state(reference, current, index):
    """Raw equality or the existing decreasing illumination proof."""
    try:
        before, after = reference.parts["levels"], current.parts["levels"]
        x = DIGIT_X[index]
        box = (x, 20-DIGIT_HEIGHT//5, x+2*DIGIT_WIDTH, 20+DIGIT_HEIGHT)
        if (before.size != after.size or before.mode != "RGB" or after.mode != "RGB"
                or before.width < box[2] or before.height < box[3]):
            return "unverified"
        if before.crop(box).tobytes() == after.crop(box).tobytes():
            return "unchanged"
        return "fade" if _departed_glow_fades(before, after, index) else "unverified"
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return "unverified"


def departed_glow_evidence(reference, current, index):
    """Numeric, advisory comparison of a real pair, never an acceptance gate.

    Coordinates are local to levels.png (not screen or saved-art coordinates).
    Measure the binary crossings and the raw-RGB continuity test separately,
    even when another part of the full glow proof rejects this pair.
    """
    try:
        before, after = reference.parts["levels"], current.parts["levels"]
        width, top, depth = 2 * DIGIT_WIDTH, 20, DIGIT_HEIGHT // 5
        left = DIGIT_X[index]
        box = (left, top-depth, left+width, top+DIGIT_HEIGHT)
        if (before.size != after.size or before.mode != "RGB" or after.mode != "RGB"
                or before.width < box[2] or before.height < box[3]):
            return {"state": "unavailable"}
        a, b = (np.asarray(im.crop(box), dtype=np.int16) for im in (before, after))
        signed = a-b
        monotonic = bool(np.all(signed >= 0))
        digit_equal = all(np.array_equal(cap.digit_crop(before, cap.SLOTS[index], place),
                                         cap.digit_crop(after, cap.SLOTS[index], place))
                          for place in ("tens", "ones"))
        result = dict(state="measured", digit_unchanged=digit_equal,
                      raw_unchanged=not bool(signed.any()), monotonic=monotonic,
                      brighter_pixels=int(np.count_nonzero(np.any(signed < 0, axis=2))),
                      darker_pixels=int(np.count_nonzero(np.any(signed > 0, axis=2))),
                      fade_proof=_departed_glow_fades(before, after, index),
                      exterior_peak=None, crossings=None, unsupported=None, columns=None)
        if not monotonic:
            return result  # Do not describe reversed/mixed changes as fading flow.
        band, digits = signed[:depth], signed[depth:]
        strength = digits.max(axis=2)
        scale = band.max(axis=(0, 1))
        peak = scale.max()
        y, x = np.indices(strength.shape)
        distance = np.minimum.reduce((y, x, width-1-x, DIGIT_HEIGHT-1-y))
        radius = DIGIT_WIDTH // 2
        rim = ((y < radius) & ((x < radius) | (x >= width-radius))
               & (distance < DIGIT_WIDTH/8))
        light = (strength >= .25 * peak) & rim
        tail = rim & np.logical_and.accumulate(strength > 0, axis=0)
        low, high = (np.clip(im[depth:].min(axis=2)-155, 0, 85) for im in (b, a))
        crossing = (low < .5*85) & (high >= .5*85)
        flow, adjacent, supported = _departed_crossing_support(band, digits, crossing, light, tail)
        columns = []
        for col in np.flatnonzero(crossing.any(axis=0)):
            rows = np.flatnonzero(crossing[:, col])
            # The first gap is measured from the last row of the exterior
            # band; a later zero below the crossing is not its explanation.
            raw_path = np.r_[bool(band[-1, col].any()), strength[:rows[-1]+1, col] > 0]
            gaps = np.flatnonzero(~raw_path)
            columns.append(dict(x=int(left+col),
                                crossing_y=[int(top+row) for row in rows],
                                flow_missing_y=[int(top+row) for row in rows if not flow[row, col]],
                                neighbor_missing_y=[int(top+row) for row in rows if not adjacent[row, col]],
                                unsupported_y=[int(top+row) for row in rows if not supported[row, col]],
                                first_zero_y=int(top-1+gaps[0]) if gaps.size else None))
        result.update(exterior_peak=[int(value) for value in scale],
                      crossings=int(crossing.sum()), unsupported=int((crossing & ~supported).sum()),
                      columns=columns)
        return result
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return {"state": "unavailable"}


def digit_failures(reference, current, *, locations=None, fading_slot=None):
    """Collection continuity only. Decoding, approvals and dedup stay independent."""
    before, after = reference.parts["levels"], current.parts["levels"]
    if before.tobytes() == after.tobytes():
        return []
    failures = []
    for index, slot in enumerate(cap.SLOTS):
        panel = None
        glow = None
        for position, place in enumerate(("tens", "ones")):
            a = cap.digit_crop(before, slot, place)
            b = cap.digit_crop(after, slot, place)
            if np.array_equal(a, b):
                continue
            if index != reference.slot or index != current.slot:
                reason = "unselected digit"
                if (index == fading_slot and reference.slot == current.slot
                        and abs(index-current.slot) == 1
                        and reference.levels == current.levels and reference.levels[index] is not None):
                    if glow is None:
                        glow = _departed_glow_fades(before, after, index)
                    if glow:
                        reason = None
            elif reference.levels != current.levels or reference.levels[index] is None:
                reason = "level unavailable or changed"
            else:
                reason = _outline_difference(a, b)
                if reason:
                    if panel is None:
                        panel = _panel_shading(before, after, index)
                    if panel is not None:
                        columns = slice(position * DIGIT_WIDTH, (position+1) * DIGIT_WIDTH)
                        evidence = tuple(field[:, columns] for field in panel)
                        reason = _outline_difference(a, b, panel=evidence)
                if reason and glow is None:
                    glow = _glow_preserves_digits(before, after, index)
                if glow:
                    reason = None
            if reason:
                if locations is not None:
                    locations.append({"slot": slot, "place": place})
                failures.append(f"level digit image changed ({slot}.{place}: {reason})")
    return failures


def _raw_stationary_support(reference, current, *, locations=None, fading_slot=None):
    # A shared jacket alone never permits waiting: this is only one of
    # several independent guards used in addition to both title panes.
    a, b = reference.parts, current.parts
    if a is None or b is None:
        return ["raw image evidence unavailable"]
    reasons = []
    try:
        if (cap.crop_digest(a) != reference.sig.exact_key
                or cap.crop_digest(b) != current.sig.exact_key):
            return ["stale image signature"]
        center = a["jacket"].crop(cap._RECAPTURE_CENTER)
        if center.tobytes() != b["jacket"].crop(cap._RECAPTURE_CENTER).tobytes():
            reasons.append("jacket center/BEST image changed")
        if np.std(np.asarray(center.convert("L"))) < 12:
            reasons.append("jacket center evidence insufficient")
        if a["difficulty"].tobytes() != b["difficulty"].tobytes():
            reasons.append("difficulty badge image changed")
        reasons.extend(digit_failures(reference, current, locations=locations, fading_slot=fading_slot))
        return list(dict.fromkeys(reasons))
    except (KeyError, TypeError, ValueError, AttributeError):
        return ["raw image evidence unavailable"]


def stationary_arrival_failure(reference, current, rows, *, validated_reference=False, fading_slot=None):
    """Strict position and independent non-text proof for one new slot.

    A capture/tracker identity is not proof of stationary continuity.
    This deliberately checks all three raw panes and the same retained
    neighboring rows, including the artist, without translation.
    """
    if (current.kind != "song" or current.sig is None
            or reference.geometry != current.geometry or reference.slot != current.slot
            or reference.levels != current.levels
            or reference.parts is None or current.parts is None):
        return "destination_geometry_or_selection_lost"
    for name in rows:
        row = getattr(reference, name, None)
        check = getattr(row, "same_position", None)
        if check is None or not check(getattr(current, name, None)):
            return name + "_lost"
    if not InitialSelection._row_support(reference, current, require_retained=True):
        return "destination_row_lost"
    if validated_reference and reference.sig.exact_key == current.sig.exact_key:
        return None  # the original full crop digest and all row witnesses still match
    a = cap._collection_text_masks(reference.parts, clipped_status=False)
    b = a if reference.sig.exact_key == current.sig.exact_key else cap._collection_text_masks(
        current.parts, clipped_status=False)
    if not all(_same_position(x, y) for x, y in zip(a, b, strict=True)):
        return "destination_title_position_lost"
    if reference.sig.exact_key != current.sig.exact_key:
        failures = _raw_stationary_support(reference, current, fading_slot=fading_slot)
        if failures:
            return "; ".join(failures)
    return None


def _difference_details(a, b, shifts=()):
    """Separate failed old signature comparisons into named evidence."""
    result = []
    if a.exact_key == b.exact_key:
        return result
    for i, (name, x, y) in enumerate(zip(_NAMES, a.titles, b.titles)):
        evidence = shifts[i] if shifts else None
        if evidence == "unique":
            result.append(name + " motion")
        elif evidence == "ambiguous":
            result.append(name + " shift ambiguous")
        elif not cap._similar_text_position(x, y):
            result.append(name + (" motion" if cap._matching_text_shift(x, y) else " mismatch"))
    if cap.mae(a.jacket, b.jacket) > 6:
        result.append("jacket image mismatch")
    delta = np.abs(a.level-b.level)
    if delta.mean() > 9 or np.count_nonzero(delta > 80) >= 6:
        result.append("difficulty digit image mismatch")
    if cap.mae(a.label, b.label) > 10:
        result.append("difficulty badge image mismatch")
    columns = np.array_split(np.abs(a.levels-b.levels), 4, axis=1)
    if max(c.mean() for c in columns) > 12:
        result.append("level panel image mismatch")
    return result


@dataclass(frozen=True)
class FrameTracking:
    """Trusted, current per-selection proof, never reused across a key."""
    identity: object
    continuous: bool
    ready: bool
    moving: bool


class InitialSelection:
    def __init__(self, observation, sample, *, track_temporal=True):
        self.reference = observation
        self.point = Point.from_observation(observation)
        self.generation = sample.generation
        self.size = sample.image.size
        self.seq, self.at = sample.sequence, sample.at
        self.deadline = None
        self.wait_detail = ""
        self.last_observation = observation
        self.reference_token = self.last_observation_token = (self.seq, self.at)
        self.pane_tracker = None
        self.pane_snapshot = None
        self.tracker = None
        self.last_periods = None
        self.identity = object()
        self.tracking = None
        self.tracked_authorized = False
        self._had_provisional = False
        self.restored_static = False
        self.static_arrival_rows = None
        self.evaluated_trace = None
        self._cached_trace = None
        self._trace_token = None
        if track_temporal and observation.parts is not None:
            from tools.select_collection_marquee import MarqueeTracker
            masks = cap._collection_text_masks(observation.parts, clipped_status=False)
            if any(cap._may_scroll(mask) for mask in masks):
                self.tracker = MarqueeTracker(measure_candidates=False)
                self._cached_trace = self.tracker.observe(masks, generation=self.generation,
                                                          sequence=self.seq, at=self.at)
            from tools.select_collection_panes import PaneEvidence
            self.pane_tracker = PaneEvidence()
            self.pane_snapshot = self.pane_tracker.observe(
                masks,generation=self.generation,sequence=self.seq,at=self.at,trace=self._cached_trace)
            self._trace_token = (self.seq,self.at,observation.sig.exact_key)

    def check_deadline(self, now):
        guard(self.deadline is None or now <= self.deadline,
              "initial title motion/position timeout; explicit restart required")

    def poll(self, sample, generation, now, *, unconfirmed):
        self.check_deadline(now)
        if generation is not None:
            guard(generation == self.generation, "capture generation changed during arm")
        # A fallback readback is not evidence; interleaving is allowed but
        # it must not extend the last verified acquisition's deadline.
        if sample is not None and not unconfirmed:
            guard(sample.generation == self.generation, "capture generation changed during arm")
            guard(sample.image.size == self.size, "input dimensions changed during arm")
            guard(type(sample.sequence) is int and isinstance(sample.at, (int, float))
                  and isfinite(sample.at), "invalid acquisition identity/time during arm")
            guard(0 <= now-sample.at <= .35, "stale capture during arm")
            guard(sample.sequence >= self.seq
                  and (sample.at == self.at if sample.sequence == self.seq else sample.at > self.at),
                  "capture sequence/time regressed during arm")
            if self.static_arrival_rows is not None:
                guard(sample.at-self.at <= .40, "stationary arrival acquisition gap; no arrow")
            self.seq, self.at = sample.sequence, sample.at
        guard(now-self.at <= 1.2,
              "initial capture stalled or sender notification unavailable; explicit restart required")

    def _remember(self, observation):
        self.last_observation = observation
        self.last_observation_token = (self.seq,self.at)

    @staticmethod
    def _row_support(a, b, *, require_retained=False, tracked_selected=False):
        # A missing optional neighbor is not a contradiction on the ordinary
        # path. During marquee tracking do not resurrect previously observed
        # structural evidence once it has disappeared.
        rows = [(getattr(a.sig, "row", None), getattr(b.sig, "row", None))]
        rows += [(getattr(a, k, None), getattr(b, k, None)) for k in
                 ("adjacent_above", "adjacent_below", "adjacent_two_below")]
        retained_neighbors = 0
        for index, (x, y) in enumerate(rows):
            compare = getattr(x, "compare_row", None)
            if compare is None:
                if tracked_selected and index == 0:
                    return False
                continue
            if y is None:
                if require_retained:
                    return False
            elif index == 0 and tracked_selected:
                if not x.same_art(y):
                    return False
            elif tracked_selected:
                if not x.same_position(y):
                    return False
                retained_neighbors += 1
            elif compare(y) == "contradiction":
                return False
        return not tracked_selected or retained_neighbors > 0

    @staticmethod
    def _motion_pair(a, b, x, y, same, shifts):
        """Each of the three panes has to corroborate its own position/motion.

        No fixed artist, common phase/period or opposite-title margin is
        assumed. A nonzero alignment permits waiting, never a save.
        """
        from tools.select_collection_marquee import translation
        if not same or not InitialSelection._row_support(a,b,require_retained=True):
            return False
        return all(same[i] or shifts[i] == "unique"
                   or translation(x[i], y[i]) is not None for i in range(3))

    def _trace(self, masks, log, key):
        token = (self.seq,self.at,key)
        if token == self._trace_token:
            self.evaluated_trace = self._cached_trace
            return self._cached_trace
        trace = (self.tracker.observe(masks, generation=self.generation,
                                     sequence=self.seq, at=self.at) if self.tracker is not None else None)
        self.evaluated_trace = trace
        self._trace_token,self._cached_trace = token,trace
        if self.pane_tracker is not None:
            self.pane_snapshot = self.pane_tracker.observe(
                masks, generation=self.generation, sequence=self.seq, at=self.at, trace=trace)
        panes = getattr(trace, "panes", ())
        periods = tuple(getattr(p, "period", None) for p in panes)
        if periods and any(p is not None for p in periods) and periods != self.last_periods:
            self.last_periods = periods
            log("[MARQUEE] independent period candidates " + str(periods))
        return trace

    def observe_pane_sample(self, observation, sample):
        """Record a successfully verified pre-send publication separately.

        Legacy equal-time probes do not create positive new pane evidence.
        This does not mutate the original tracker or its safety deadlines.
        """
        if self.pane_tracker is None or observation.parts is None:
            return
        previous = self.pane_snapshot
        if previous is not None and (previous.sequence,previous.at)==(sample.sequence,sample.at):
            return
        masks = cap._collection_text_masks(observation.parts,clipped_status=False)
        self.pane_snapshot = self.pane_tracker.observe(
            masks,generation=sample.generation,sequence=sample.sequence,at=sample.at)

    def _track_current(self, trace, *, moving):
        if trace is None or trace.status != "tracking":
            self.tracking = None
            return False
        panes = getattr(trace,"panes",())
        continuous = len(panes)==3 and all(getattr(p,"latest_positive",False) for p in panes)
        if not continuous:
            self.tracking = None
            return False
        ready = bool(getattr(trace,"ready",False))
        self.tracking = FrameTracking(self.identity,True,ready,moving)
        self._had_provisional = True
        return ready

    def observe_fresh(self, ob, sample, now, *, log, fading_slot=None):
        # This path is used for an already tracked selection and distinct
        # pre-send/current samples only. Keep the normal Walk stall clock for
        # non-tracked legacy observations.
        self.poll(sample,sample.generation,now,unconfirmed=False)
        return self.observe(ob,now,log=log,fading_slot=fading_slot)

    def observe(self, ob, now, *, log, fading_slot=None):
        """True = original position or current positive text proof; False = wait."""
        a, b = self.reference, ob
        if self.static_arrival_rows is not None:
            failure = stationary_arrival_failure(a, b, self.static_arrival_rows, validated_reference=True)
            if failure:
                raise SelectionRejected("stationary arrival proof lost: " + failure, "title_unverified")
        self.evaluated_trace = None
        self.tracking = None
        self.restored_static = False
        if self.static_arrival_rows is not None:
            if b.parts is not None:
                self._trace(cap._collection_text_masks(b.parts,clipped_status=False),log,b.sig.exact_key)
            self._remember(b)
            return True
        if b.kind != "song" or b.sig is None:
            raise SelectionRejected("song screen unavailable during arm", "song_unavailable")
        if a.geometry != b.geometry:
            raise SelectionRejected("input geometry changed during arm", "geometry_changed")
        if a.slot != b.slot:
            raise SelectionRejected("selected slot changed during arm", "slot_changed")
        if a.levels != b.levels:
            changed = []
            for slot, old, new in zip(cap.SLOTS, a.levels or (), b.levels or ()):
                if old != new:
                    for place, value in (("tens", 10), ("ones", 1)):
                        if old is None or new is None or old // value % 10 != new // value % 10:
                            changed.append({"slot": slot, "place": place})
            names = ", ".join(f"{d['slot']}.{d['place']}" for d in changed)
            raise SelectionRejected("level list changed during arm: " + names + "; tracking not evaluated",
                                    "levels_changed", changed)
        tracked_selected = False
        if not self._row_support(a,b):
            # Only an already authorized track with a fresh positive transition
            # can supersede selected-title clipping. Neighbors must remain
            # independently position-preserving, and nontext guards unchanged.
            previous = self.last_observation
            if (self.tracked_authorized and self.seq > self.last_observation_token[0]
                    and self.at > self.last_observation_token[1]
                    and not _raw_stationary_support(a,b)
                    and not _raw_stationary_support(previous,b)
                    and self._row_support(a,b,require_retained=True,tracked_selected=True)
                    and self._row_support(previous,b,require_retained=True,tracked_selected=True)):
                trace = self._trace(cap._collection_text_masks(b.parts,clipped_status=False),
                                    log,b.sig.exact_key)
                tracked_selected = bool(trace and trace.progressed and trace.status=="tracking"
                                        and trace.ready and len(trace.panes)==3
                                        and all(p.latest_positive for p in trace.panes))
            if not tracked_selected:
                raise SelectionRejected("neighboring row contradiction during arm", "row_contradiction")
        if self.deadline is None and a.sig.exact_key == b.sig.exact_key:
            if self.pane_tracker is not None:
                trace=self._trace(cap._collection_text_masks(b.parts, clipped_status=False),log,b.sig.exact_key)
                if self.tracked_authorized:
                    ready=self._track_current(trace,moving=False)
                    guard(self.tracking is not None,"initial tracked selection continuity lost; no arrow")
                    self._remember(b)
                    return ready
            self._remember(b)
            return True

        digit_locations = []
        ordinary = self.point.unchanged(ob)
        raw_a = cap._collection_text_masks(a.parts, clipped_status=False) if a.parts else None
        raw_b = cap._collection_text_masks(b.parts, clipped_status=False) if b.parts else None
        same = tuple(_same_position(x, y) for x, y in zip(raw_a, raw_b)) if raw_a and raw_b else ()
        shifts = tuple(_position_shift(x, y) for x, y in zip(raw_a, raw_b)) if same else ()
        details = _difference_details(a.sig, b.sig, shifts)
        # A strict nonzero alignment (even by one pixel, with blank edge
        # columns) outranks approximate zero-offset equality. Ambiguous
        # repeat/overlap evidence cannot allow the ordinary path to save.
        motion = any("motion" in text or "shift ambiguous" in text for text in details)
        shifted = tuple(i for i, status in enumerate(shifts) if status == "unique")
        ambiguous = "ambiguous" in shifts
        if self.deadline is None and ordinary and not (motion or shifted or ambiguous):
            if raw_a and raw_b:
                failures = digit_failures(a, b, locations=digit_locations, fading_slot=fading_slot)
                if failures:
                    raise SelectionRejected("initial selection changed: " + "; ".join(failures)
                                            + "; tracking not evaluated", "digit_changed", digit_locations)
            if raw_b:
                trace=self._trace(raw_b,log,b.sig.exact_key)
                if self.tracked_authorized:
                    ready=self._track_current(trace,moving=False)
                    guard(self.tracking is not None,"initial tracked selection continuity lost; no arrow")
                    self._remember(b)
                    return ready
            self._remember(b)
            return True

        support_failures = _raw_stationary_support(a, b, locations=digit_locations)
        # Artist is independent evidence, not necessarily stationary.
        # Raw selection invariants still have to hold throughout a wait.
        supported = not support_failures
        artist_fixed = bool(same and same[1] and _complete(raw_a[1]) and _complete(raw_b[1]))
        trace = self._trace(raw_b,log,b.sig.exact_key) if supported and raw_b else None
        stationary_titles = [i for i in (0, 2) if same and same[i]
                             and _complete(raw_a[i]) and _complete(raw_b[i])]
        # The original position must be fully re-established after waiting,
        # and Walk will still require its normal new-frame stability window.
        if (self.deadline is not None and supported and same and all(same)
                and self._row_support(a, b, require_retained=True, tracked_selected=tracked_selected)):
            if self.tracked_authorized:
                ready=self._track_current(trace,moving=False)
                guard(self.tracking is not None,"initial tracked selection continuity lost; no arrow")
                self._remember(b)
                return ready
            if self._had_provisional:
                # Legacy bounded return to the original position may still
                # use a wholly new stationary window. Discard all provisional
                # tracking credit; never authorize a moved position this way.
                self.restored_static = True
                self._had_provisional = False
                self.tracker = None
            self._remember(b)
            return True
        old_witness = (supported and artist_fixed and not ambiguous and len(shifted) == 1
                       and shifted[0] in (0, 2) and stationary_titles
                       and shifted[0] not in stationary_titles)
        motion_witness = False
        previous_failures = []
        if supported and same and not all(same) and shifts:
            # Check all three against the fixed F8 reference, and also against
            # the last new observation. When continuous independent monotonic
            # travel is established, the anchor may be outside the overlap;
            # that extends waiting only, never replaces the reference.
            previous = self.last_observation
            tracked = bool(trace and trace.progressed and trace.status=="tracking"
                           and len(getattr(trace,"panes",()))==3
                           and all(getattr(p,"latest_positive",False) for p in trace.panes))
            if tracked:
                # The tracker already established all current pane transitions
                # against the previous genuine frame. Preserve independent
                # selection/row witnesses across the same comparison.
                previous_failures = _raw_stationary_support(previous, b)
                motion_witness = (not previous_failures
                                  and self._row_support(previous,b,require_retained=True,tracked_selected=tracked_selected))
            else:
                direct = self._motion_pair(a,b,raw_a,raw_b,same,shifts)
                continuous = direct
                if direct and previous is not a and previous is not b:
                    prev_raw = cap._collection_text_masks(previous.parts,clipped_status=False)
                    prev_same = tuple(_same_position(x,y) for x,y in zip(prev_raw,raw_b))
                    prev_shifts = tuple(_position_shift(x,y) for x,y in zip(prev_raw,raw_b))
                    previous_failures = _raw_stationary_support(previous, b)
                    continuous = (not previous_failures
                                  and self._motion_pair(previous,b,prev_raw,raw_b,prev_same,prev_shifts))
                motion_witness = direct and continuous
            motion_witness = motion_witness and self._row_support(a,b,require_retained=True,tracked_selected=tracked_selected)
        if (old_witness and self._row_support(a, b, require_retained=True, tracked_selected=tracked_selected)) or motion_witness:
            qualified = self._track_current(trace,moving=True) if motion_witness else False
            if self.tracked_authorized and self.tracking is None:
                raise Halt("initial tracked selection continuity lost; no arrow")
            if self.deadline is None:
                self.deadline = now + START_MOTION_WAIT
                self.wait_detail = ", ".join(_NAMES[i] for i in range(3) if not same[i])
                log("[WAIT] initial title motion; verifying continuous scroll or pinned position (" + self.wait_detail + ")")
            self.check_deadline(now)
            self._remember(b)
            if qualified:
                if not self.tracked_authorized:
                    self.tracked_authorized = True
                    log("[READY_TO_CAPTURE] continuous evidence across all three panes")
                # No stationary-position substitution. The current real
                # observation may enter Walk only with its fresh tracking
                # proof and the independent selection guards above.
                return True
            return False
        # Neither a shifted fragment, approximate art, nor old approval
        # establishes the selected song. Do not re-arm or adopt new imagery.
        if shifted:
            details.extend(_NAMES[i] + " motion" for i in shifted)
            if not stationary_titles:
                details.append("no complete stationary title pane")
        if not artist_fixed and not motion_witness:
            details.append("artist position/ink not established")
        details.extend(support_failures)
        details.extend("previous: " + reason for reason in previous_failures)
        if support_failures:
            details.append("tracking not evaluated")
        if self.deadline is not None and not details:
            details.append("pinned position evidence lost")
        code = ("digit_changed" if digit_locations else
                "image_mismatch" if support_failures else "title_unverified")
        message = "; ".join(dict.fromkeys(details)) or "independent image evidence unavailable"
        raise SelectionRejected("initial selection changed: " + message, code, digit_locations)
