"""Offline collection evidence and durable local capture storage (PR6).

The geometry/crop contract and the basic signature masks derive from the
maintainer's collection prototype. No game, network, UI or runtime code here.
PR4's calibration/recognition helpers are reused unchanged.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
import base64
from hashlib import sha256
import json
import math
import os
import re
from pathlib import Path
import shutil
import stat
import struct
import tempfile
import uuid

import numpy as np
from PIL import Image, ImageOps
from tools import select_propose as proposal
from tools.select_capture import capture_digest
from tools.select_collection_timing import mark
from tools.select_propose_image import (
    SLOTS, TAB_X, RIGHT_LEVEL_BOX, RIGHT_SLOT_BOX, TITLE_BOXES,
    analyze_images, digit_crop, tab_measure, title_features, load_calibration as _load_calibration,
)
from src.select_addon import parse

SIZE = (1080, 1920)
BOXES = {
    "jacket": (78, 225, 462, 609),
    "title": (148, 912, 532, 980),
    "difficulty": (564, 972, 648, 1044),
    "levels": (24, 1040, 512, 1152),
    "title_right": (648, 1002, 1056, 1044),
}
INNER = (32, 33, 352, 319)  # Unobstructed comparison area, not storage ROI.
TURN = {0: None, 90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
REVIEW_MARKER = "collection-review-round.json"
REVIEW_PREPARING = ".collection-review-preparing"
RECEIVER_LOGS = "receiver-logs"
MANUAL_CAPTURE_DIR = "capture-only"
MANUAL_CAPTURE_NAME = re.compile(r"capture_[0-9]{8}_[0-9]{6}_[0-9]{6}_[0-9a-f]{10}\Z")
MARKERS = (REVIEW_MARKER, REVIEW_PREPARING, "review_state.json", "proposals.json", "decisions.json",
           "demo-decisions.json", "addon.json", "addon.transaction", "addon.next",
           "local_approvals.json", "export.json")
PROGRESS = "collection-progress.json"
LOCK = ".collector.lock"


def load_calibration(path):
    return _load_calibration(path, proposal.read_png, read_bytes=proposal.read_bytes,
                             decode_png=proposal.decode_png)


def crops(image):
    return {name: image.crop(box).convert("RGB") for name, box in BOXES.items()}


_passive_poll = ContextVar("passive_poll", default=None)


@contextmanager
def passive_normalization(image, region):
    """Share only the current passive poll's pixels, never observations or times."""
    scope = {"raw": image, "region": region, "selected": image if region is None else None}
    token = _passive_poll.set(scope)
    try:
        yield
    finally:
        _passive_poll.reset(token)
        scope.clear()


def oriented_pixels(image, flip):
    """Flip once across auto-rotation attempts, including non-passive reads."""
    if not flip:
        return image
    scope = _passive_poll.get()
    if scope and scope["selected"] is image:
        if "flipped" not in scope:
            scope["flipped"] = ImageOps.flip(image)
        return scope["flipped"]
    return ImageOps.flip(image)


def normalized_rgb(oriented, geometry):
    """Keep the existing flip, crop, rotation, resize and RGB conversion order."""
    scope = _passive_poll.get()
    share = scope and oriented is scope.get("flipped" if geometry[2] else "selected")
    if share and scope.get("geometry") == geometry:
        return scope["rgb"]
    size, box, _, angle = geometry
    norm = oriented
    if box != (0, 0, *size):
        norm = norm.crop(box)
    if angle:
        norm = norm.transpose(TURN[angle])
    if norm.size != SIZE:
        norm = norm.resize(SIZE, Image.Resampling.BILINEAR)
    norm = norm.convert("RGB")
    if share:
        scope.update(geometry=geometry, rgb=norm)
    return norm


def apply_region(image, region):
    if region is None:
        return image
    x, y, w, h = region
    if not (x >= 0 and y >= 0 and w >= 320 and h >= 320
            and x + w <= image.width and y + h <= image.height):
        raise ValueError("capture region outside input")
    scope = _passive_poll.get()
    if scope and scope["raw"] is image and scope["region"] == region:
        if scope["selected"] is None:
            scope["selected"] = image.crop((x, y, x+w, y+h))
        return scope["selected"]
    return image.crop((x, y, x+w, y+h))


def small(image, size):
    return np.asarray(image.resize(size, Image.Resampling.BILINEAR), dtype=np.int16)


def mae(a, b):
    return float(np.abs(a - b).mean())


def _text_mask(image, size):
    gray = small(image.convert("L"), size)
    return np.clip((gray[:, :-2] + 2*gray[:, 1:-1] + gray[:, 2:]) // 4 - 70, 0, 140)


def _detached_right_badge(image):
    """Find a small outlined UI field, not a suffix of the music title.

    The row has broad horizontal background shading. A compact, darker
    enclosure at the outer side is useful independent evidence, provided
    that its smaller foreground is isolated from the main title by space.
    Use relative dimensions and inspect the actual enclosure; don't assume
    a character, color, or a fixed set of columns on the right of every row.
    """
    gray = np.asarray(image.convert("L"), dtype=np.int16)
    height, width = gray.shape
    background = np.median(gray, axis=1, keepdims=True)
    contrast = background-gray
    dark = contrast >= np.maximum(7, background*.15)
    foreground = (gray >= 75) & (gray-background >= 28)
    # Search the outer side in units of the row height. A component touching
    # the search boundary cannot be established as a closed little field.
    start = max(0, width-3*height)
    boxes = []
    for ys, xs in _components(dark[:, start:]):
        left, right = int(xs.min())+start, int(xs.max())+start+1
        top, bottom = int(ys.min()), int(ys.max())+1
        w, h = right-left, bottom-top
        if (left <= start or right >= width or top <= 0 or bottom >= height
                or width-right > height/2 or not height*.26 <= h <= height*.72
                or not height*.20 <= w <= 2.0*height or not .5 <= w/h <= 4):
            continue
        panel = dark[top:bottom, left:right]
        # All four sides must support one enclosure, with only bounded
        # antialiasing gaps and enough dark interior around the glyph(s).
        borders = (panel[:2], panel[-2:], panel.T[:2], panel.T[-2:])
        if (panel.mean() < .52
                or min(border.mean(axis=1).max() for border in borders) < .62):
            continue
        ink_y, ink_x = np.nonzero(foreground[top:bottom, left:right])
        if (len(ink_x) < 6 or ink_x.min() < 1 or ink_x.max() >= w-1
                or ink_y.min() < 1 or ink_y.max() >= h-1):
            continue
        # There must be ordinary title ink independently to its left and
        # real whitespace between the two; never drop a touching suffix or
        # a genuine long title just because it contains an interior space.
        gap = max(4, round(h*.55))
        if (foreground[:, left-gap:left].any() or foreground[:, right:].any()
                or foreground[:top, left:right].any() or foreground[bottom:, left:right].any()):
            continue
        main_y, main_x = np.nonzero(foreground[:, :left-gap])
        small_height = int(np.ptp(ink_y))+1
        if (len(main_x) < 24 or int(np.ptp(main_y))+1 < max(8, small_height/.82)):
            continue
        boxes.append((left, top, right, bottom))
    return boxes[0] if len(boxes) == 1 else None


def _green_status_fringe(unexpected, chromatic, rgb, contrast, *, top, bottom):
    """Corroborate attenuated, green-tinted edges of existing strong glyphs.

    This is negative (mixed-title veto) evidence only. Do not propagate
    support from one weak pixel to another or allow a bright intrusion just
    because its component is small. The interior of a white suffix, a
    neutral highlight, or a detached weak green mark cannot be erased.
    """
    ys, xs = np.nonzero(unexpected)
    if not len(xs):
        return True
    # The measured band already has complete shape/edge evidence. A mark
    # outside that vertical band is not an edge witness for this field.
    if ys.min() < top or ys.max() >= bottom:
        return False
    colors = rgb[ys, xs]
    green_excess = colors[:, 1] - np.maximum(colors[:, 0], colors[:, 2])
    # Achromatic and non-green intrusions remain disqualifying. A very
    # attenuated green edge needs stronger geometric corroboration instead
    # of a lower unconditional color threshold.
    if np.any(green_excess <= 0):
        return False
    height, width = chromatic.shape
    for y, x, color, excess in zip(ys, xs, colors, green_excess):
        y0, x0 = max(0, y-1), max(0, x-1)
        near = (slice(y0, min(height, y+2)),
                slice(x0, min(width, x+2)))
        # Only directly neighboring original strong green glyphs with
        # substantially higher local luminance contrast can support an edge.
        support = chromatic[near] & (contrast[near] >= 1.25*contrast[y, x])
        if not support.any():
            return False
        if excess < 5:
            # Near-neutral fringe: color alone is weak evidence. Require
            # green dominance over red/blue channel imbalance and a
            # contiguous local contour of multiple stronger glyph pixels.
            # The contour must touch along a pixel edge, not only a corner.
            # A weak pixel cannot support another weak pixel.
            if excess <= abs(int(color[0])-int(color[2])):
                return False
            sy, sx = np.nonzero(support)
            dy, dx = sy+y0-y, sx+x0-x
            if not any(
                    abs(ay)+abs(ax) == 1
                    and np.any((np.maximum(abs(dy-ay), abs(dx-ax)) <= 1)
                               & ((dy != ay) | (dx != ax)))
                    for ay, ax in zip(dy, dx)):
                return False
    return True


def _clipped_green_status_evidence(image, *, collect_veto=False):
    """Find a partially cropped, detached green UI field on the outer edge.

    Unlike a closed badge, the right boundary is not visible. Require
    independent evidence of a compact multi-glyph band, a locally dark
    backing with a left boundary and upper/lower margins, and a genuinely
    blank separation from taller title ink. Color or edge ink alone cannot
    establish a status field. Return only a temporary masking rectangle.
    """
    rgb = np.asarray(image.convert("RGB"), dtype=np.int16)
    gray = np.asarray(image.convert("L"), dtype=np.int16)
    height, width = gray.shape
    red, green, blue = rgb.transpose(2, 0, 1)
    chromatic = (green > 60) & (green-red > 15) & (green-blue > 15)
    ys, xs = np.nonzero(chromatic)
    if not len(xs):
        return None, None
    left, right, top, bottom = int(xs.min()), int(xs.max())+1, int(ys.min()), int(ys.max())+1
    w, h = right-left, bottom-top
    # A terminal glyph without an actual clipped field is not this case.
    if (right != width or not height*.22 <= h <= height*.45
            or not height <= w <= 2.7*height or w/h < 3
            or left < 3*height):
        return None, None
    ink = chromatic[top:bottom, left:right]
    columns = ink.mean(axis=0)
    if (not .20 <= ink.mean() <= .82
            or ink.any(axis=0).mean() < .70
            or not ink.any(axis=1).all() or ink[:, -1].sum() < 2
            # A single stripe, slab, or flat icon is not a glyph band.
            or np.median(np.count_nonzero(ink[:, 1:] != ink[:, :-1], axis=1)) < 4
            or np.count_nonzero(columns < .4) < w/8
            or np.count_nonzero(columns > .6) < w/8):
        return None, None

    # Compare against the local strip immediately left of the backing. The
    # whole row can be shaded, so absolute darkness does not identify a box.
    gap = max(8, round(h*.9))
    margin = max(3, round(height*.12))
    background = np.median(gray[:, left-height:left-gap], axis=1, keepdims=True)
    dark = background-gray >= np.maximum(5, background*.15)
    bright = (gray >= 75) & (gray-background >= 28)
    pane_top, pane_bottom = TITLE_BOXES[2][1][1], TITLE_BOXES[2][1][3]
    if bright[pane_top:pane_bottom, left-gap:left].any():
        return None, None
    intrusion = (bright & ~chromatic)[pane_top:pane_bottom, left:right]
    fringe = intrusion.any()
    if fringe:
        if not collect_veto:
            return None, None
        unexpected = np.zeros_like(chromatic)
        unexpected[pane_top:pane_bottom, left:right] = intrusion
        if not _green_status_fringe(unexpected, chromatic, rgb, gray-background,
                                    top=top, bottom=bottom):
            return None, None
    main_y, main_x = np.nonzero(bright[pane_top:pane_bottom, :left-gap])
    if len(main_x) < 24 or int(np.ptp(main_y))+1 < max(8, h/.82):
        return None, None

    # Real field shading extends through the inter-glyph background, has a
    # detectable step at its left side, and is not merely the title's normal
    # shadow. Demand broad backing outside the glyph height on both sides
    # where visible; cropping at a physical top/bottom edge may hide one.
    backing = dark[top:bottom, left:right]
    if (backing[~ink].mean() < .60
            or dark[top:bottom, left:left+margin//2].mean() < .35
            or dark[top:bottom, left-gap:left-margin].mean() > .15):
        return None, None
    def vertical_support(shading):
        upper = shading[max(0, top-margin):top, left:right]
        lower = shading[bottom:min(height, bottom+margin), left:right]
        # A permanent dark column is not sufficient proof of a separate
        # field. The backing must end vertically where enough is visible.
        return (not (top > 0 and upper.mean(axis=1).max() < .85)
                and not (bottom < height and lower.mean(axis=1).max() < .85)
                and not (top > margin and upper.mean(axis=1).min() > .25)
                and not (height-bottom > margin and lower.mean(axis=1).min() > .25))

    box = (left, max(0, top-margin), right, min(height, bottom+margin))
    if not vertical_support(dark):
        # The band itself, its left step and spacing already passed strict
        # contrast/geometry. An additive dark-level shift can preserve local
        # contrast in the adjoining shallow margins but change the relative
        # contrast ratio. Allow the existing absolute contrast floor to
        # corroborate those margins ONLY for negative mixed-title evidence.
        # Never use this alternate mask for a position/identity/route permit,
        # and still demand the same boundary/termination geometry.
        if not collect_veto or not vertical_support(background-gray >= 5):
            return None, None
        return None, box

    # Even with strict backing, attenuated fringe evidence belongs only to
    # the auxiliary view. It cannot change ordinary recognition masks.
    return (None, box) if fringe else (box, None)


def _clipped_green_status(image, *, veto_only=False):
    strict, alternative = _clipped_green_status_evidence(image, collect_veto=veto_only)
    return strict if strict is not None else alternative


def _right_title_masks(image, *, clipped_status=True, collect_veto=False):
    detached = _detached_right_badge(image)
    veto_box = None
    if detached is None and clipped_status:
        detached, veto_box = _clipped_green_status_evidence(image, collect_veto=collect_veto)

    def masked(box):
        result = image
        if box is not None:
            result = image.copy()
            # Suppress only the independently established UI field before
            # interpolation. Saved pixels are never modified.
            result.paste((0, 0, 0), box)
        return _text_mask(result.crop(TITLE_BOXES[2][1]), (404, 15))

    return masked(detached), (masked(veto_box) if veto_box is not None else None)


def _right_title_mask(image, *, clipped_status=True):
    return _right_title_masks(image, clipped_status=clipped_status)[0]


def _collection_text_masks(parts, *, clipped_status=True, collect_veto=False):
    """Collection-only masks; retain all original pixels and PR4 features."""
    masks, veto = [], None
    for name, box in TITLE_BOXES:
        image = parts[name.removesuffix(".png")]
        if name == "title_right.png":
            right, veto = _right_title_masks(image, clipped_status=clipped_status,
                                            collect_veto=collect_veto)
            masks.append(right)
        else:
            masks.append(_text_mask(image.crop(box), (380, 14)))
    return (tuple(masks), veto) if collect_veto else tuple(masks)


def _ink(mask):
    return int(mask.sum()) >= 1000 and np.count_nonzero(mask > 20) >= 12


def _text_edges(mask):
    return (int(mask[:, :22].sum()) >= 180, int(mask[:, -22:].sum()) >= 450)


def _clipped_edges(mask):
    # Contact with an actual outer mask column is stronger evidence than
    # proximity alone, including when the opposite side is in a marquee gap.
    return tuple(name for name, col in (("left", mask[:, 0]), ("right", mask[:, -1]))
                 if int(col.sum()) >= 100 and np.count_nonzero(col > 20) >= 2)


def _may_scroll(mask):
    # Possible clipping/marquee, not a measurement that text has moved.
    return all(_text_edges(mask)) or bool(_clipped_edges(mask))


def _similar_text_position(x, y):
    energy = int(x.sum() + y.sum())
    delta = np.abs(x-y)
    return energy >= 1000 and delta.sum() < .22 * energy and np.count_nonzero(delta > 78) < 22


def _matching_text_shift(a, b):
    if not (all(_text_edges(a)) and all(_text_edges(b))):
        return False
    for dx in range(1, min(96, a.shape[1]//4)+1):
        if _similar_text_position(a[:, dx:], b[:, :-dx]) or _similar_text_position(a[:, :-dx], b[:, dx:]):
            return True
    return False


def text_matches(a, b):
    """Positive evidence from one text pane; no substitution by other panes."""
    if not (_ink(a) and _ink(b)):
        return False

    # Limit shift comparison to a marquee with visible strokes near both ends.
    # Comparing arbitrary substrings can identify a distinct title as the same.
    return _similar_text_position(a, b) or _matching_text_shift(a, b)


def _different_text(a, b):
    if not (_ink(a) and _ink(b)) or _may_scroll(a) or _may_scroll(b):
        return False
    return (not text_matches(a, b)
            and np.abs(a-b).sum() >= .42 * int(a.sum()+b.sum())
            and np.count_nonzero(np.abs(a-b) > 50) >= 22)


def _different_text_reason(a, b):
    reasons = []
    for when, mask in (("before", a), ("after", b)):
        if not _ink(mask):
            reasons.append(when + ": insufficient ink")
        elif all(_text_edges(mask)):
            reasons.append(when + ": ink near left and right edges (possible clipping/marquee)")
        elif clipped := _clipped_edges(mask):
            reasons.append(when + ": ink at " + " and ".join(clipped) + " edge (possible clipping/marquee)")
    if reasons:
        if (not _similar_text_position(a, b) and _matching_text_shift(a, b)):
            reasons.append("matching horizontal shift")
        return "; ".join(reasons)
    if text_matches(a, b):
        return "text not independently changed"
    return "text difference below independent-evidence threshold"


def _pinned_text_position(a, b):
    """Stricter position witness only for the adjacent-row transition."""
    if not (_ink(a) and _ink(b)) or a.shape != b.shape:
        return False
    delta = np.abs(a-b)
    return bool(delta.sum() <= .035*int(a.sum()+b.sum()) and delta.max() <= 18)


def _shared_title_extent(a, b):
    """Reject a substantial common prefix or any matching shifted overlap.

    A clipped title can show different portions of one scrolling string.
    Run this more expensive ambiguity check only after independent row
    matching, never as positive identification or a general title matcher.
    """
    def trim(mask):
        _, xs = np.nonzero(mask > 20)
        return mask[:, xs.min():xs.max()+1]

    a, b = trim(a), trim(b)
    # Too little visible text cannot corroborate a long-title transition.
    n = min(a.shape[1], b.shape[1], 40)
    if n < 32:
        return True
    if _similar_text_position(a[:, :n], b[:, :n]):
        return True
    # Check every entire visible overlap (beyond the ordinary bounded
    # marquee-shift detector), including the case where one is a substring.
    # Compute the existing overlap ink/energy predicates with column
    # prefix sums instead of rescanning the same pixels at every shift.
    # The candidate offsets, integer residual and every threshold below
    # remain identical to _ink + _similar_text_position.
    def prefix(mask):
        return (np.r_[0, np.cumsum(mask.sum(axis=0), dtype=np.int64)],
                np.r_[0, np.cumsum((mask > 20).sum(axis=0), dtype=np.int64)])
    ae, ac = prefix(a)
    be, bc = prefix(b)
    for shift in range(64-b.shape[1], a.shape[1]-63):
        left, right = max(shift, 0), min(a.shape[1], shift+b.shape[1])
        bl, br = left-shift, right-shift
        ex, ey = int(ae[right]-ae[left]), int(be[br]-be[bl])
        if (ex < 1000 or ey < 1000 or ac[right]-ac[left] < 12
                or bc[br]-bc[bl] < 12):
            continue
        energy = ex + ey
        if abs(ex-ey) >= .22*energy:
            continue  # triangle inequality: the exact residual cannot pass
        delta = np.abs(a[:, left:right]-b[:, bl:br])
        if delta.sum() < .22*energy and np.count_nonzero(delta > 78) < 22:
            return True
    return False


def _broad_row_title(mask):
    """A near-filled list pane can have a transient empty outer column."""
    if not _ink(mask):
        return False
    _, xs = np.nonzero(mask > 20)
    return bool(len(xs) and np.ptp(xs) >= .75*mask.shape[1])


def _row_title_phase_overlap(a, b):
    """Veto-only ambiguity: different phases of a near-filled title.

    An apparent margin is not proof that the whole title is visible. Seek
    a nonzero displacement with agreement over the entire shared visible
    text extent, not a stationary prefix. Require broad ink in both panes
    so ordinary complete short titles retain their independent veto.
    This never supplies positive row identity.
    """
    if a.shape != b.shape or not (_broad_row_title(a) and _broad_row_title(b)):
        return False
    def trim(mask):
        _, xs = np.nonzero(mask > 20)
        return mask[:, xs.min():xs.max()+1], int(xs.min())
    a, ax = trim(a)
    b, bx = trim(b)
    # As in _shared_title_extent, at least 64 columns of entire overlap
    # must agree; unlike that helper, zero displacement is excluded.
    for shift in range(64-b.shape[1], a.shape[1]-63):
        if shift + ax == bx:
            continue
        left, right = max(shift, 0), min(a.shape[1], shift+b.shape[1])
        x, y = a[:, left:right], b[:, left-shift:right-shift]
        if _ink(x) and _ink(y) and _similar_text_position(x, y):
            return True
    return False


def _adjacent_title_differs(a, b):
    if not (_ink(a) and _ink(b)) or text_matches(a, b):
        return False
    delta = np.abs(a-b)
    return (delta.sum() >= .42*int(a.sum()+b.sum())
            and np.count_nonzero(delta > 50) >= 22
            and not _shared_title_extent(a, b))


def _tracked_text_alignment(a, b):
    # Strict full-overlap shift evidence, not the R39 ambiguity/veto path.
    # Local import avoids a module-load cycle with the F8 tracker.
    if _pinned_text_position(a, b):
        return True
    from tools.select_collection_start import _position_shift
    return _position_shift(a, b) == "unique"


def _thumbnail_correlation(a, b):
    x, y = a-a.mean(), b-b.mean()
    return float((x*y).mean()/max(1., x.std()*y.std()))


@dataclass(eq=False, frozen=True)
class RowEvidence:
    """Independent right-list row evidence, not a chart ID or saved crop."""
    title: np.ndarray
    thumbnail: np.ndarray

    def same_position(self, other):
        return (isinstance(other, RowEvidence)
                and _pinned_text_position(self.title, other.title)
                and mae(self.thumbnail, other.thumbnail) <= 8
                and _thumbnail_correlation(self.thumbnail, other.thumbnail) >= .94)

    def same_art(self, current):
        # Used only when an external, continuously renewed three-pane track
        # independently proves selected-title continuity. Neighbor witnesses
        # themselves must still be position-preserving.
        return (isinstance(current, RowEvidence)
                and mae(self.thumbnail, current.thumbnail) <= 8
                and _thumbnail_correlation(self.thumbnail, current.thumbnail) >= .94)

    def phase_overlap(self, current):
        return (self.same_art(current)
                and _row_title_phase_overlap(self.title, current.title))

    def phase_step(self, current):
        """Ambiguity from a fresh adjacent sample, not a source-row match."""
        if not (self.same_art(current) and _broad_row_title(self.title)
                and _broad_row_title(current.title)):
            return False
        from tools.select_collection_start import _position_shift
        return _position_shift(self.title, current.title) == "unique"

    def phase_motion(self, current):
        """Signed, uniquely supported movement between adjacent row samples."""
        if not (self.same_art(current) and _broad_row_title(self.title)
                and _broad_row_title(current.title)):
            return None
        from tools.select_collection_marquee import translation
        return translation(self.title, current.title)

    def phase_interior_agrees(self, current, displacement):
        """A measured shift is not evidence that the glyphs are unchanged."""
        return self.phase_alignment(current, displacement)[0]

    def phase_alignment(self, current, displacement, *, known_edges=None,
                        endpoint_edges=None):
        """Return veto-only agreement and actual edge attenuation witnesses.

        Residuals are measured in the signed aligned overlap. An entering or
        leaving edge can be masked; only attenuation at a physical pane edge
        can establish reusable evidence, never a changed interior word.
        For an independently verified phase chain, endpoint_edges describes
        the two *particular* observations, and known_edges bounds a possible
        disconnected mask residual in a subsequent clipped interval. Neither
        of these is positive title identity or permission to save or move.
        """
        empty = ({}, {})
        if not self.same_art(current) or not displacement:
            return False, empty
        a, b = self.title, current.title
        if a.shape != b.shape or abs(displacement) >= a.shape[1]:
            return False, empty
        width = a.shape[1]
        offsets = (max(displacement, 0), max(-displacement, 0))
        if displacement > 0:
            a, b = a[:, displacement:], b[:, :-displacement]
        else:
            a, b = a[:, :displacement], b[:, -displacement:]
        signed = a-b
        delta = np.abs(signed)
        residual = (delta > 20).any(axis=0)
        columns = len(residual)
        observed = ({}, {})
        known_edges = known_edges or {}
        endpoint_edges = endpoint_edges or empty

        def edge_view(side):
            # Exactly one of the aligned endpoints touches each physical
            # boundary. Its attenuation is the only reusable mask evidence.
            index = (0 if offsets[0] == 0 else 1) if side == "left" else (
                0 if offsets[0] + columns == width else 1)
            direction = 1 if side == "left" else -1
            # Positive differences mean after (b) has smaller ink.
            sign = -1 if index == 0 else 1
            values = signed[:, ::direction] * sign
            low = (a if index == 0 else b)[:, ::direction]
            return index, direction, values, low

        def remove_witnessed(side):
            index, direction, values, _ = edge_view(side)
            bound = min(columns, endpoint_edges[index].get(side, 0))
            if bound > 0 and not (values[:, :bound] < -20).any():
                residual[::direction][:bound] = False

        # An endpoint-specific witness can explain a residual even when
        # neither endpoint looks clipped; a mixed gain/loss is still a veto.
        for side in ("left", "right"):
            remove_witnessed(side)
        if not (_may_scroll(self.title) or _may_scroll(current.title)):
            return not bool(residual.any()), observed
        clean = np.flatnonzero(~residual)
        if not len(clean):
            return False, observed

        for side in ("left", "right"):
            index, direction, values, low = edge_view(side)
            edge_residual = residual[::direction]
            high = (b if index == 0 else a)[:, ::direction]
            bound = min(columns, known_edges.get(side, 0))
            intact = ((low > 20) & (high > 20) & (np.abs(values) <= 20)).any(axis=0)
            while True:
                positions = np.flatnonzero(edge_residual)
                if not len(positions):
                    break
                start = int(positions[0])
                end = start+1
                while end < columns and edge_residual[end]:
                    end += 1
                # Detached parts of a mask may have blank columns between
                # them, but never cross independently aligned intact ink.
                if start and (not bound or intact[:start].any()):
                    break
                region = values[:, start:end]
                one_sided = not (region < -20).any()
                mixed = (region > 20).any() and not one_sided
                partial_extension = all(
                    ((values[:, col] > 20) & (low[:, col] > 20)).any()
                    for col in range(max(bound, start), end))
                if start == 0 and not mixed:
                    # Direct boundary-connected attenuation is itself
                    # visible evidence; a prior observation with blank
                    # glyph columns may have underestimated its width.
                    edge_residual[start:end] = False
                    if one_sided:
                        observed[index][side] = end
                    if not (bound and one_sided):
                        break
                    bound = max(bound, end)
                    continue
                if start and bound:
                    # The first strong residual must begin in the observed
                    # footprint; any extension is a partially visible edge
                    # transition, not entire newly erased glyphs. Do not
                    # fall back to broader shared-margin ambiguity here.
                    if start >= bound or not (one_sided and partial_extension):
                        return False, empty
                    edge_residual[start:end] = False
                    observed[index][side] = max(observed[index].get(side, 0), end)
                    continue
                break

        ax = np.flatnonzero((a > 20).any(axis=0))
        bx = np.flatnonzero((b > 20).any(axis=0))
        if not len(ax) or not len(bx):
            return False, empty
        left, right = max(ax[0], bx[0]), min(ax[-1], bx[-1])
        if left > right:
            return False, empty
        # Keep the previous one-sided margin ambiguity, but do not mint an
        # edge witness from a detached missing word in a broad blank margin.
        residual[:left] = False
        residual[right+1:] = False
        return (False, empty) if residual.any() else (True, observed)

    def compare_row(self, current, *, tracked=False, details=None, phase_candidate=None):
        """Three-way comparison: same row, independent conflict, or unknown.

        Never equate a failed match with a contradiction. The selected and
        unselected versions may differ slightly (e.g. artwork by difficulty),
        and an edge-heavy title can be clipped but stationary. For that
        title, require position-preserving ink; a matching shifted fragment
        alone does not identify a row. Pair-only tracked diagnostics may
        report a candidate phase as unknown; callers deciding movement or
        persistence must establish actual continuity for that row role.
        Untracked comparisons (including horizontal neighbor guards) do
        not relax complete-title contradictions on a common fragment.
        """
        if phase_candidate is None:
            phase_candidate = tracked
        if not isinstance(current, RowEvidence) or not (
                _ink(self.title) and _ink(current.title)):
            if details is not None:
                details["missing"] = "title_ink"
            return "unverified"
        clipped = _may_scroll(self.title) or _may_scroll(current.title)
        delta = np.abs(self.title-current.title)
        matching_text = (_pinned_text_position(self.title, current.title) if clipped
                         else delta.sum() < .10*int(self.title.sum()+current.title.sum())
                         and np.count_nonzero(delta > 78) < 14)
        if tracked and clipped and not matching_text:
            matching_text = _tracked_text_alignment(self.title, current.title)
        art_error = mae(self.thumbnail, current.thumbnail)
        art_correlation = _thumbnail_correlation(self.thumbnail, current.thumbnail)
        if details is not None:
            details.update(text=bool(matching_text), clipped=bool(clipped), art_error=float(art_error),
                           correlation=float(art_correlation), art=bool(art_error <= 10 and art_correlation >= .94))
        if matching_text and art_error <= 10 and art_correlation >= .94:
            return "match"
        # Complete disjoint titles contradict even with shared artwork.
        # A clipped title alone can show another part of the same string:
        # also require independent contrasting artwork and reject common
        # prefix/shifted overlap before calling it a conflict.
        if not clipped and _different_text(self.title, current.title):
            if (phase_candidate and art_error <= 8 and art_correlation >= .94
                    and _row_title_phase_overlap(
                    self.title, current.title)):
                if details is not None:
                    details["phase_ambiguity"] = True
                return "unverified"
            return "contradiction"
        if (clipped and art_error >= 18 and art_correlation <= .88
                and _adjacent_title_differs(self.title, current.title)):
            return "contradiction"
        return "unverified"

    def same_song(self, sig, *, tracked=False):
        return (not sig.folder and self.compare_row(getattr(sig, "row", None),
                                                    tracked=tracked) == "match")

    def optional_source(self, sig):
        """A complete source title need not rely on the adjacent-row witness."""
        return not any(_may_scroll(sig.titles[i]) for i in (0, 2))

    def source_matches(self, previous, current, adjacent):
        """Confirm the observed row pair and same title position before DOWN."""
        return (previous.row is not None and previous.row.same_position(current.row)
                and self.same_position(adjacent)
                and previous.stationary_title_positions(current))

    def clipped_transition_reason(self, previous, current, *, tracked=False, linked_row=False):
        """Return the reason to withhold the clipped-title-specific proof."""
        if not linked_row and not self.same_song(current, tracked=tracked):
            return "next song does not match the previous adjacent row"
        if (previous.row is None
                or mae(previous.row.thumbnail, self.thumbnail) < 18
                or _thumbnail_correlation(previous.row.thumbnail, self.thumbnail) > .88):
            return "previous selected and adjacent thumbnails not independently distinct"
        if not any(_may_scroll(sig.titles[i]) for sig in (previous, current) for i in (0, 2)):
            return "no clipped title requiring adjacent evidence"
        for i, name in ((0, "left title"), (2, "right title")):
            if not _adjacent_title_differs(previous.titles[i], current.titles[i]):
                return name + ": independent difference not established (overlap/prefix)"
        return None


def _list_row_evidence(image, offset, title=None, *, require_title=True):
    """Read a row only with visible list structure at the normalized pitch.

    A guessed vertical offset alone is insufficient. Verify a dark header,
    the broad light-to-dark junction before the title strip and (for a
    nonselected row) its separator. The old selected-row UI gate remains
    independent; no new classification accepts a previously unknown screen.
    """
    if offset not in (-174, 0, 174, 348):
        return None
    x, right = 748, 1044
    gray = np.asarray(image.crop((x, 874+offset, right, 1053+offset)).convert("L"))
    if (np.max((gray[:10] < 40).mean(axis=1)) < .90
            or np.count_nonzero((gray[123:127] > 130).mean(axis=1) > .75) < 2
            or np.median(gray[133:161]) > 90
            or (offset and np.max((gray[-9:] < 60).mean(axis=1)) < .90)):
        return None
    if title is None:
        title = _right_title_mask(image.crop((648, 1002+offset, 1056, 1044+offset)))
    # A clipped title is a candidate, not proof of continuity. Stability
    # and position-preserving comparison are mandatory for its use.
    # Shadow-only artwork layout may represent unavailable title text;
    # existing route callers retain the default full title-evidence gate.
    if require_title and not _ink(title):
        return None
    thumbnail = small(image.crop((578, 884+offset, 724, 972+offset)), (24, 16))
    if np.std(thumbnail.mean(axis=2)) < 12:
        return None
    return RowEvidence(title, thumbnail)


def _parts_check(parts):
    if set(parts) != set(BOXES):
        raise ValueError("capture must contain exactly five crops")
    for key, (x, y, r, b) in BOXES.items():
        if parts[key].size != (r-x, b-y) or parts[key].mode != "RGB":
            raise ValueError("invalid capture crop size or color format: " + key)


def crop_digest(parts):
    """Identity over all decoded original RGB crops, including BEST pixels.

    This is only a private duplicate key, not PR1's serialized PNG digest.
    Never use a perceptual hash/scroll match to drop an uncertain capture.
    """
    _parts_check(parts)
    return sha256(b"".join(parts[k].tobytes() for k in sorted(BOXES))).digest()


@dataclass(eq=False)
class Signature:
    jacket: np.ndarray
    level: np.ndarray
    label: np.ndarray
    levels: np.ndarray
    titles: tuple[np.ndarray, np.ndarray, np.ndarray]
    exact_key: bytes
    folder: bool = False
    row: RowEvidence | None = None
    mixed_veto_right: np.ndarray | None = None

    @classmethod
    def make(cls, parts, *, folder=False):
        _parts_check(parts)
        badge = parts["difficulty"]
        titles, veto_right = _collection_text_masks(parts, collect_veto=True)
        return cls(
            small(parts["jacket"].crop(INNER), (40, 36)),
            small(badge.crop(RIGHT_LEVEL_BOX).convert("L"), (27, 22)),
            small(badge.crop(RIGHT_SLOT_BOX), (37, 9)),
            small(parts["levels"].convert("L"), (122, 28)),
            titles,
            crop_digest(parts), folder, mixed_veto_right=veto_right,
        )

    def same_song(self, other):
        # All three independent panes must agree; a shared jacket alone is
        # never enough. Difficulty-specific images may differ arbitrarily.
        return (not self.folder and not other.folder
                and (self.exact_key == other.exact_key or
                     all(text_matches(self.titles[i], other.titles[i]) for i in (1, 0, 2))))

    def transition_song_matches(self, other):
        """Corroborate adjacent-in-time observations across one arrow.

        This is not a general song identifier. The caller pins the fresh
        pre-key publication and binds the first destination frame to a new
        continuously verified track. Keep existing overlap/uniqueness
        limits: no long-range search or threshold expansion.
        """
        from tools.select_collection_marquee import translation
        return (not self.folder and not other.folder
                and all(_tracked_text_alignment(a, b) or translation(a,b) is not None
                        for a,b in zip(self.titles,other.titles,strict=True)))

    def tracked_song_matches(self, other):
        """Independent, strict horizontal alignment for a tracked slot move.

        The old track identity is never consulted to prove a new slot/song.
        All three raw text panes must corroborate the relationship.
        """
        return (not self.folder and not other.folder
                and all(_tracked_text_alignment(a, b)
                        for a, b in zip(self.titles, other.titles, strict=True)))

    def nontext_matches(self, other):
        # Independent defense in depth for the trusted text-track path, using
        # exactly the existing settling limits on non-title observations.
        return (not self.folder and not other.folder
                and mae(self.jacket, other.jacket) <= 6
                and np.abs(self.level-other.level).mean() <= 9
                and np.count_nonzero(np.abs(self.level-other.level) > 80) < 6
                and mae(self.label, other.label) <= 10
                and max(c.mean() for c in np.array_split(np.abs(self.levels-other.levels), 4, axis=1)) <= 12)

    def tracked_chart_matches(self, other):
        # No approved-variant path uses this alternate text proof.
        return self.nontext_matches(other) and self.tracked_song_matches(other)

    def different_song(self, other):
        # Both title panes must provide positive different-text evidence. A
        # failed match or changed artist/artwork is not evidence of next song.
        return (not self.folder and not other.folder
                and all(_different_text(self.titles[i], other.titles[i]) for i in (0, 2)))

    def mixed_fixed_titles(self, other, *, source_panes=None):
        """One complete title still shows the old text while the other changed.

        Used only as a veto/wait cue, never to establish a destination.
        A possible marquee, missing glyphs or an unverified comparison must
        remain unknown. Artist equality is irrelevant to this inconsistency.
        The committed source already passed independent selection stability;
        retain known scrolling history even when it happens to pause.
        """
        if self.folder or other.folder:
            return ()
        from tools.select_collection_start import _complete
        relations = []
        states = getattr(source_panes, "panes", ())
        for i in (0, 2):
            a, b = self.titles[i], other.titles[i]
            if i == 2:
                # The extra status separation is a veto-only view: ordinary
                # same_song/different_song/track/duplicate paths still use
                # the original mask and cannot inherit a looser predicate.
                if self.mixed_veto_right is not None:
                    a = self.mixed_veto_right
                if other.mixed_veto_right is not None:
                    b = other.mixed_veto_right
            scroll = len(states) == 3 and states[i].scroll_history
            if (scroll or a.shape != b.shape or not _complete(a) or not _complete(b)):
                relations.append("unknown")
                continue
            # Use the same strong-ink floor as fixed-pane diagnostics,
            # without translating/cropping the masks. A small photometric
            # change or dim background can increase raw position residuals
            # (and even raw edge energy) while the complete glyphs remain
            # at the old position. This looser comparison is ONLY a reason
            # to hold the operation, never a replacement for pinned position
            # evidence at the capture/input or continuity checkpoints.
            glyph_a, glyph_b = (np.where(mask > 20, mask, 0) for mask in (a, b))
            if _may_scroll(glyph_a) or _may_scroll(glyph_b):
                relations.append("unknown")
            elif (_pinned_text_position(a, b)
                  or _similar_text_position(glyph_a, glyph_b)):
                relations.append("same")
            elif _different_text(glyph_a, glyph_b):
                # The very same strong-ink view decides both relations.
                # Never re-introduce raw dim edge energy in the veto predicate.
                relations.append("different")
            else:
                relations.append("unknown")
        return tuple(relations) if set(relations) == {"same", "different"} else ()

    def different_song_reason(self, other):
        if self.folder or other.folder:
            return "song title not established"
        return "; ".join(name + ": " + _different_text_reason(self.titles[i], other.titles[i])
                         for i, name in ((0, "left title"), (2, "right title"))
                         if not _different_text(self.titles[i], other.titles[i]))

    def text_motion(self, other):
        """Observed matching shift between independent stable acquisitions."""
        if self.folder or other.folder or self.exact_key == other.exact_key:
            return ()
        return tuple(name for i, name in ((0, "left title"), (2, "right title"))
                     if not _similar_text_position(self.titles[i], other.titles[i])
                     and _matching_text_shift(self.titles[i], other.titles[i]))

    def stationary_title_positions(self, other):
        return (not self.folder and not other.folder
                and all(_pinned_text_position(self.titles[i], other.titles[i])
                        for i in (0, 2)))

    def same(self, other, settling=False):
        if self.folder != other.folder:
            return False
        if self.exact_key == other.exact_key:
            return True
        if mae(self.jacket, other.jacket) > (6 if settling else 11):
            return False
        delta = np.abs(self.level - other.level)
        if delta.mean() > (9 if settling else 14) or np.count_nonzero(delta > 80) >= 6:
            return False
        if mae(self.label, other.label) > (10 if settling else 16):
            return False
        columns = np.array_split(np.abs(self.levels-other.levels), 4, axis=1)
        if max(c.mean() for c in columns) > (12 if settling else 17):
            return False
        if self.folder:
            # Folder candidates can have no music title; compare the actual
            # selected row text mask rather than treating emptiness as a match.
            a, b = self.titles[2], other.titles[2]
            return text_matches(a, b)
        return self.same_song(other)


@dataclass(eq=False)
class Observation:
    kind: str
    reason: str
    geometry: tuple | None = None
    parts: dict | None = None
    sig: Signature | None = None
    slot: int | None = None
    levels: tuple | None = None
    adjacent_below: Signature | RowEvidence | None = None
    adjacent_above: RowEvidence | None = None
    adjacent_two_below: RowEvidence | None = None

    def stable_with(self, other):
        return (self.kind in ("song", "folder") and self.kind == other.kind
                and self.geometry == other.geometry and self.slot == other.slot
                and self.levels == other.levels and self.sig is not None
                and other.sig is not None and self.sig.same(other.sig, settling=True))


def _bright(image, box):
    return float((np.asarray(image.crop(box).convert("L")) > 155).mean())


def _ui_gate(image):
    row = sum(_bright(image, b) >= .65 for b in (
        (568, 867, 1050, 874), (568, 1046, 1050, 1053), (536, 893, 542, 1024)))
    border = sum(_bright(image, b) >= .60 for b in (
        (105, 235, 436, 239), (88, 251, 92, 555), (449, 251, 453, 555)))
    return row >= 2 and border >= 2


def _thumbnail_match(image):
    a = small(image.crop((116, 263, 424, 450)), (20, 12))
    b = small(image.crop((578, 884, 724, 972)), (20, 12))
    delta = mae(a, b)
    if delta <= 32:
        return True
    x, y = a-a.mean(), b-b.mean()
    return float((x*y).mean() / max(1., x.std()*y.std())) >= .55


# The old flat-panel contrast ceiling remains the ceiling for unexplained
# local contrast. Do not raise PR4's digit/badge limits to accept empty cells.
BACKGROUND_RESIDUAL = 12


def _rgb_region(image, box):
    return np.asarray(image.crop(box).convert("RGB"), dtype=np.int16)


def _background_residual(rgb):
    """Separate smooth row/column shading from local strokes.

    Median profiles are robust to a small number of corner/bevel/glyph pixels.
    A thin stripe covering a whole row/column must not disappear into the
    profiles: require the estimated profiles themselves to vary smoothly.
    """
    row = np.median(rgb, axis=1, keepdims=True)
    remaining = rgb - row
    col = np.median(remaining, axis=0, keepdims=True)
    def smooth_profile(profile, axis):
        # A blurred stripe covering the full width/height may have no
        # abrupt individual step. It still creates a localized rise/fall,
        # unlike a monotone shaded field. Preserve the local contrast cap
        # for that excursion as well, allowing small quantization noise.
        fall = np.max(np.maximum.accumulate(profile, axis=axis)-profile, axis=axis)
        rise = np.max(profile-np.minimum.accumulate(profile, axis=axis), axis=axis)
        if np.max(np.abs(np.diff(profile, axis=axis)), initial=0) > BACKGROUND_RESIDUAL:
            return False
        if np.max(np.minimum(fall, rise)) <= BACKGROUND_RESIDUAL:
            return True
        # Broad curved shading is possible as well. Fit only a low-order
        # whole-panel profile, not local knots that could absorb a stroke.
        values = np.moveaxis(profile, axis, 0).reshape(profile.shape[axis], -1)
        x = np.linspace(-1., 1., len(values))
        basis = np.column_stack((np.ones_like(x), x, x*x))
        coefficients, *_ = np.linalg.lstsq(basis, values, rcond=None)
        return np.max(np.abs(values-basis@coefficients)) <= BACKGROUND_RESIDUAL

    smooth = smooth_profile(row, 0) and smooth_profile(col, 1)
    return np.max(np.abs(remaining - col), axis=2) > BACKGROUND_RESIDUAL, smooth


def _no_white_ink(rgb):
    # A bright achromatic field is not reliable empty-panel evidence.
    return not np.any(rgb.min(axis=2) > 155)


def _plain_background(rgb):
    if not _no_white_ink(rgb):
        return False
    if np.ptp(rgb, axis=(0, 1)).max() <= BACKGROUND_RESIDUAL:
        return True
    ink, smooth = _background_residual(rgb)
    return smooth and not ink.any()


def _blank(image, box):
    """A clear smooth field, including shading, but no local glyph strokes."""
    rgb = _rgb_region(image, box)
    # Preserve the original dark-field bound; only the spatial contrast
    # condition is replaced with background evidence.
    return int(rgb.max()) <= 80 and _plain_background(rgb)


def _remove_corner_bevel(ink, *, bottom, right):
    """Accept only a small, connected, tapering wedge touching the corner.

    A fixed masked strip would discard a partial digit. In particular,
    disconnected strokes or an inset/constant-width bar are not bevels.
    Each accepted row must start at the actual panel edge; a residual
    component must end within the bounded corner cap.
    """
    view = ink[::-1 if bottom else 1, ::-1 if right else 1]
    height, width = 12, 8
    if not view[0, 0]:
        return
    spans = []
    for row in view[:height]:
        occupied = np.flatnonzero(row[:width])
        if not len(occupied):
            break
        count = len(occupied)
        if not np.array_equal(occupied, np.arange(count)):
            return
        spans.append(count)
    # A genuine wedge tapers; a straight vertical stroke is not sufficient.
    if (not spans or len(spans) >= height or spans[0] >= width
            or spans[-1] >= spans[0] or spans[-1] > 2
            or any(b > a for a, b in zip(spans, spans[1:]))):
        return
    if view[len(spans), :width].any():
        return
    for i, count in enumerate(spans):
        view[i, :count] = False


def _residual_values(rgb):
    """Signed residual of the same robust separable background model."""
    values = rgb - np.median(rgb, axis=1, keepdims=True)
    return values - np.median(values, axis=0, keepdims=True)


def _components(mask):
    """Eight-connected components on these small panel masks."""
    remaining = set(zip(*np.nonzero(mask)))
    while remaining:
        point = remaining.pop()
        points = [point]
        for y, x in points:
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    neighbor = y+dy, x+dx
                    if neighbor in remaining:
                        remaining.remove(neighbor)
                        points.append(neighbor)
        yield np.asarray(points, dtype=int).T


def _embossed_cell_background(rgb, unexplained):
    """Recognize a repeated, bilaterally symmetric, softly embossed motif.

    This fallback is structural rather than a pixel template: two separated
    pairs of compact lobes and a central compact lobe corroborate a symmetric
    panel texture. A partial digit on its own, a long stroke, a bright spot,
    or a single arbitrary symmetric blob does not establish that evidence.
    Every >12 residual must belong to the corroborated motif. No interior
    pixels are discarded, and the PR4 per-digit blank gate remains required.
    """
    height, width = rgb.shape[:2]
    upper = height // 4  # reserved for the already checked corner bevels
    if unexplained[:upper].any():
        return False
    residual = _residual_values(rgb)
    # The median estimator must not swallow a new stroke as background
    # simply because the two existing lobes already occupy part of a row.
    # For embossed evidence the underlying profiles must vary much more
    # slowly than the unexplained-pixel contrast ceiling.
    interior = rgb[upper:]
    row = np.median(interior, axis=1, keepdims=True)
    col = np.median(interior-row, axis=0)
    if (np.abs(np.diff(row, axis=0)).max() > BACKGROUND_RESIDUAL/3
            or np.abs(np.diff(col, axis=0)).max() > BACKGROUND_RESIDUAL/3):
        return False
    # Texture is softly raised, not a dark cutout or a sharp overlaid glyph.
    if np.any(residual[unexplained] < -BACKGROUND_RESIDUAL):
        return False
    if (np.max(np.abs(np.diff(rgb[upper:], axis=0))) > BACKGROUND_RESIDUAL
            or np.max(np.abs(np.diff(rgb[upper:], axis=1))) > BACKGROUND_RESIDUAL):
        return False
    low = np.max(residual, axis=2) > BACKGROUND_RESIDUAL / 2
    low[:upper] = False
    lobes = []
    # Keep positive intensity profiles for checking the central decoration.
    # A broad, softly rounded lobe is not equivalent to a narrow stripe
    # merely because both can be mirrored across the vertical axis.
    peaks = []
    masses = []
    shapes = []
    vertical_symmetry = []
    for ys, xs in _components(low):
        strong = bool(unexplained[ys, xs].any())
        h, w = int(np.ptp(ys))+1, int(np.ptp(xs))+1
        # Bounded, compact connected ornaments, not digit-length strokes.
        if max(h, w) > min(height, width) / 4 or max(h, w) > 3*min(h, w):
            if strong:
                return False
            continue
        if len(xs) < 6:
            if strong:
                return False
            continue
        lobes.append((float(ys.mean()), float(xs.mean()), len(xs), h, w))
        values = residual[ys, xs]
        weight = np.maximum(values.max(axis=1), 0)
        points = np.stack((xs, ys), axis=1)
        centered = points - np.average(points, axis=0, weights=weight)
        moments = (centered.T * weight) @ centered / weight.sum()
        shapes.append(np.linalg.eigvalsh(moments))
        peaks.append(values.max(axis=0))
        masses.append(float(weight.sum()))
        vertical_symmetry.append((ys, xs, float(np.average(ys, weights=weight))))
    if not lobes:
        return False

    # Permit a small common offset of the symmetry axis from crop center
    # (rescaling/ROI rounding). Matching is global; no per-pixel search.
    max_shift = width // 14
    for shift in range(-max_shift, max_shift+1):
        indices = width-1-np.arange(width)+shift
        valid = (indices >= 0) & (indices < width)
        if unexplained[:, ~valid].any():
            continue
        reflected = residual[upper:, indices[valid]]
        observed = residual[upper:, valid]
        # Reflection is an additional positive identity check: require
        # tighter agreement than the ordinary unexplained-contrast limit.
        if np.max(np.abs(observed-reflected)) > BACKGROUND_RESIDUAL * .75:
            continue
        center = (width-1+shift)/2
        middle = [i for i, (_, x, _, h, w) in enumerate(lobes)
                  if abs(x-center) <= max(2., w/2) and max(h,w) <= 2*min(h,w)]
        if len(middle) != 1:
            continue
        central = middle[0]
        # The central rounding must be visible in the intensity-weighted
        # shape itself. Bounding rectangles can make a merged narrow line
        # and round decoration look compact even when the light distribution
        # is strongly elongated. Compare contrast against the surrounding
        # repeated motif as well; do not absorb an unexplained brightness
        # increase into the background just because its location is central.
        minor, major = shapes[central]
        if minor <= 0 or major > 3 * minor:
            continue
        other_peaks = [peak for i, peak in enumerate(peaks) if i != central]
        # A separate, much stronger central mark is not corroborated by the
        # intensity of the neighboring repeated ornaments.
        other_masses = [mass for i, mass in enumerate(masses) if i != central]
        if not other_peaks:
            continue
        excess = float(np.max(peaks[central] - np.median(other_peaks, axis=0)))
        mass_ratio = masses[central] / max(other_masses)
        # Integrated positive signal catches a broad added haze that barely
        # changes the peak or the weighted aspect ratio. Compare with the
        # strongest unoccluded peer (bottom lobes can be clipped). Modest
        # spread from resampling is allowed if its peak is still coherent;
        # combined excess area and contrast is not corroborated.
        if (excess > BACKGROUND_RESIDUAL/2 or mass_ratio > 1.6
                or (mass_ratio > 1.4 and excess > BACKGROUND_RESIDUAL/4)):
            continue
        ys, xs, center_y = vertical_symmetry[central]
        # Also establish vertical symmetry over the central lobe and halo.
        # The left/right pairs are the first symmetry constraint; requiring a
        # second one only here rejects a weak horizontal stroke at the top
        # or bottom of an otherwise horizontally symmetric rounded mark.
        ya, yb = max(upper, int(ys.min())-2), min(height, int(ys.max())+3)
        xa, xb = max(0, int(xs.min())-2), min(width, int(xs.max())+3)
        rows = np.arange(ya, yb)
        symmetric = False
        for axis in range(round(2*center_y)-2, round(2*center_y)+3):
            mirror = axis-rows
            if np.any(mirror < upper) or np.any(mirror >= height):
                continue
            a = residual[rows, xa:xb]
            b = residual[mirror, xa:xb]
            active = np.maximum(a.max(axis=2), b.max(axis=2)) > BACKGROUND_RESIDUAL/2
            error = np.abs(a-b).max(axis=2)
            if (active.any() and error.max() <= BACKGROUND_RESIDUAL/2
                    and error[active].mean() <= BACKGROUND_RESIDUAL/4):
                symmetric = True
                break
        if not symmetric:
            continue
        left = [i for i, (_, x, *_rest) in enumerate(lobes)
                if i not in middle and x < center]
        right = [i for i, (_, x, *_rest) in enumerate(lobes)
                 if i not in middle and x > center]
        used = set(middle)
        pair_rows = []
        for i in left:
            y, x, area, *_ = lobes[i]
            options = []
            for j in right:
                yy, xx, other_area, *_ = lobes[j]
                if (j not in used and abs(y-yy) <= height*.06
                        and abs(x+xx-2*center) <= width*.06
                        and .4 <= area/other_area <= 2.5):
                    options.append((abs(y-yy)+abs(x+xx-2*center), j))
            if options:
                _, j = min(options)
                used.update((i,j))
                pair_rows.append((y+lobes[j][0])/2)
        # Distinct pairs in both vertical bands support a repeated ornament,
        # not merely a coincidental mirror match of one marked glyph.
        if (len(pair_rows) >= 2 and max(pair_rows)-min(pair_rows) >= height/4
                and min(pair_rows) < lobes[middle[0]][0] < max(pair_rows)
                and len(used) == len(lobes)):
            return True
    return False


def _blank_cell(image, box):
    """PR4 already measured both digits blank; verify background geometry too."""
    rgb = _rgb_region(image, box)
    if int(rgb.max()) > 80:
        return False
    if np.ptp(rgb, axis=(0, 1)).max() <= BACKGROUND_RESIDUAL:
        return True
    ink, smooth = _background_residual(rgb)
    if not smooth:
        return False
    for bottom in (False, True):
        for right in (False, True):
            _remove_corner_bevel(ink, bottom=bottom, right=right)
    if not ink.any():
        return True
    return _embossed_cell_background(rgb, ink)


def _tab_end_evidence(rgb):
    """A shallow raised strip may have bevels at the two ends.

    Return an explanation mask only for signed residuals with the geometry
    of edge-attached ends: dark lower corners and tiny bright upper tips.
    No whole strip or arbitrary corner rectangle is masked.
    """
    ink, smooth = _background_residual(rgb)
    if not smooth:
        return None
    residual = _residual_values(rgb)
    height, width = ink.shape
    lower_sides = set()
    for ys, xs in _components(ink):
        left = int(xs.max()) < width / 6 and int(xs.min()) == 0
        right = int(xs.min()) >= width * 5 / 6 and int(xs.max()) == width-1
        if not (left or right):
            return None
        if (int(ys.max()) == height-1 and int(ys.min()) >= height * 3 / 4
                and np.all(residual[ys, xs] <= BACKGROUND_RESIDUAL)):
            lower_sides.add("left" if left else "right")
        elif (int(ys.max()) < 2 and len(xs) <= 2
              and np.all(residual[ys, xs] >= -BACKGROUND_RESIDUAL)):
            pass
        else:
            return None
    if ink.any():
        # The beveled ends must belong to an actual broad raised strip,
        # not four arbitrary dark marks on otherwise flat tabs.
        row = np.median(rgb, axis=(1, 2))
        if (lower_sides != {"left", "right"}
                or row[-1] - row[0] <= BACKGROUND_RESIDUAL
                or row[-1] <= row[height//2]):
            return None
    return ink


def _unhighlighted_tabs(image, slot):
    """Use four comparable unhighlighted strips, with checked edge geometry."""
    if slot is not None:
        return False
    tabs = np.stack([_rgb_region(image, (x, 4, x+62, 16)) for x in TAB_X])
    if int(tabs.max()) > 80:
        return False
    means = tabs.mean(axis=(1, 2))
    # Reject unequal highlights even if PR4 couldn't choose one (including
    # two tied bright tabs). All strips must be comparable in color/energy.
    if np.ptp(means, axis=0).max() > BACKGROUND_RESIDUAL or np.ptp(means.mean(axis=1)) > 8:
        return False
    shaded = tabs - means[:, None, None, :]
    spread = np.max(np.ptp(shaded, axis=0), axis=2)
    if all(_plain_background(tab) for tab in tabs):
        return np.max(spread) <= BACKGROUND_RESIDUAL
    masks = [_tab_end_evidence(tab) for tab in tabs]
    if any(mask is None or not mask.any() for mask in masks):
        return False
    # Phase variation of the bevel is allowed only where a checked physical
    # end actually explains the residual. Use robust median color alignment
    # here: unequal widths of the end bevels should not bias the offset of
    # the unaffected broad strip. The pointwise contrast limit is unchanged.
    aligned = tabs - np.median(tabs, axis=(1, 2))[:, None, None, :]
    spread = np.max(np.ptp(aligned, axis=0), axis=2)
    return not np.any((spread > BACKGROUND_RESIDUAL) & ~np.any(masks, axis=0))


def _runs(indices):
    """Contiguous edge samples, representing one (possibly antialiased) seam."""
    return np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1)


def _plane(rgb, mask):
    """Fit a broad band's smooth background, then test every remaining pixel."""
    y, x = np.indices(rgb.shape[:2])
    coords = np.stack((np.ones_like(x), x / rgb.shape[1], y / rgb.shape[0]), axis=-1)
    coefficients, *_ = np.linalg.lstsq(coords[mask], rgb[mask], rcond=None)
    fitted = coords @ coefficients
    if np.max(np.abs(rgb[mask] - fitted[mask]), initial=0) > BACKGROUND_RESIDUAL:
        return None
    return fitted


_BADGE_BACKGROUND_REFERENCE = 155


def _badge_peak_support(rgb, fitted):
    """Explain bright-channel peaks by an already verified spatial model.

    The original byte ceiling still describes our established palette, but
    is not an ink detector. Allow one residual budget of exposure variation
    in the fitted palette, not a blanket allowance for brighter raw pixels.
    Above-reference samples must be near the predicted color, and a coherent
    extra bright line cannot be treated as an isolated quantization peak.
    """
    high = rgb > _BADGE_BACKGROUND_REFERENCE
    if not high.any():
        return True
    if np.max(fitted) > _BADGE_BACKGROUND_REFERENCE + BACKGROUND_RESIDUAL:
        return False
    excess = np.max(np.where(high, rgb-fitted, 0), axis=2)
    if excess.max() > BACKGROUND_RESIDUAL:
        return False
    # A few isolated interpolation/compression peaks can be consistent with
    # the shape. A connected ridge of excess, even below the usual residual
    # ceiling, can be faint lettering. Inspect the entire reconstruction.
    for ys, xs in _components(excess > BACKGROUND_RESIDUAL/2):
        if len(xs) >= 4 and max(np.ptp(xs), np.ptp(ys)) >= 3:
            return False
    # Corroborate elongated high-color contours with a nearby broad field,
    # independently of the fitted row profile: a complete faint stripe may
    # otherwise be absorbed by its row median.
    reach = int(np.ceil(min(rgb.shape[:2])/6))
    for channel in range(3):
        values = rgb[:, :, channel]
        supports = {}
        for ys, xs in _components(high[:, :, channel]):
            if len(xs) < 4 or max(np.ptp(xs), np.ptp(ys)) < 3:
                continue
            threshold = np.ceil(np.median(values[ys, xs])-BACKGROUND_RESIDUAL/2)
            if threshold not in supports:
                field = values >= threshold
                near = _badge_broad_core(field)
                for _ in range(reach):
                    near = _badge_dilate(near) & field
                supports[threshold] = near
            if not np.all(supports[threshold][ys, xs]):
                return False
    return True


def _badge_full_width_bands(rgb):
    """Check the original case of broad planar bands crossing every column."""
    height, width = rgb.shape[:2]
    edges = np.max(np.abs(np.diff(rgb, axis=0)), axis=2) > BACKGROUND_RESIDUAL
    starts, ends = [], []
    n = None
    for i in range(width):
        runs = _runs(np.flatnonzero(edges[:, i]))
        if not all(1 <= len(run) <= 3 for run in runs):
            return False
        if n is None:
            n = len(runs)
        if n not in (1, 2) or len(runs) != n:
            return False
        starts.append([int(run[0]) for run in runs])
        ends.append([int(run[-1]) for run in runs])
    starts, ends = np.array(starts).T, np.array(ends).T
    centers = (starts+ends)/2
    x = np.arange(width)
    for line in centers:
        linear = np.polyval(np.polyfit(x, line, 1), x)
        if np.max(np.abs(line-linear)) > 2.0 or np.max(np.abs(np.diff(line))) > 3:
            return False
    # Allow one adjacent interpolation pixel on each side of the measured
    # seam (bilinear normalization can spread a step just below the edge
    # detector's local contrast). These pixels are still checked below.
    starts, ends = starts-1, ends+1
    # Keep endpoints in the neighboring background bands; do not accept an
    # arbitrarily thin stripe as a separate background.
    band_bounds = list(zip(np.vstack((np.zeros(width, dtype=int), ends+1)),
                           np.vstack((starts, np.full(width, height-1, dtype=int)))))
    if any(np.min(upper-lower+1) < 6 for lower, upper in band_bounds):
        return False
    y = np.arange(height)[:, None]
    fitted = []
    reconstructed = np.empty(rgb.shape, dtype=float)
    for lower, upper in band_bounds:
        mask = (y >= lower) & (y <= upper)
        model = _plane(rgb, mask)
        if model is None:
            return False
        fitted.append(model)
        reconstructed[mask] = model[mask]
    # Every transition pixel must interpolate the neighboring backgrounds.
    # This also checks bilinear rescaling/antialiasing instead of ignoring a
    # strip where a small text stroke might otherwise hide.
    for i, (start, end) in enumerate(zip(starts, ends)):
        transition = (y > start) & (y <= end)
        if transition.any():
            a, b = fitted[i][transition], fitted[i+1][transition]
            delta = b-a
            scale = np.sum(delta*delta, axis=1)
            t = np.divide(np.sum((rgb[transition]-a)*delta, axis=1), scale,
                          out=np.zeros_like(scale), where=scale > 0)
            blend = a + np.clip(t, 0, 1)[:, None]*delta
            if np.max(np.abs(rgb[transition]-blend)) > BACKGROUND_RESIDUAL:
                return False
            reconstructed[transition] = blend
            alpha = np.zeros(transition.shape)
            alpha[transition] = t
            for col in range(width):
                profile = alpha[transition[:, col], col]
                if np.any(np.diff(profile) < -.12):
                    return False
    return _badge_peak_support(rgb, reconstructed)


def _badge_dilate(mask):
    expanded = mask.copy()
    expanded[1:] |= mask[:-1]
    expanded[:-1] |= mask[1:]
    expanded[:, 1:] |= mask[:, :-1]
    expanded[:, :-1] |= mask[:, 1:]
    return expanded


def _badge_seams(dark):
    """Require open, broad-scale polygonal contours on the pixel grid."""
    height, width = dark.shape
    graph = {}

    def add(a, b):
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, []).append(a)

    for y, x in np.argwhere(dark[:, 1:] != dark[:, :-1]):
        add((y, x+1), (y+1, x+1))
    for y, x in np.argwhere(dark[1:] != dark[:-1]):
        add((y+1, x), (y+1, x+1))
    if not graph or any(len(neighbors) > 2 for neighbors in graph.values()):
        return False
    ends = [p for p, links in graph.items() if len(links) == 1]
    if not ends or any(y not in (0, height) and x not in (0, width) for y, x in ends):
        return False
    visited = set()

    def broad_segments(points):
        # Trace independent straight sections, not a fixed shape or slope.
        # Bound work as soon as the maximum number of sections is exceeded;
        # an arbitrary long zigzag must not trigger unbounded recursion.
        pending = [points]
        accepted = 0
        while pending:
            if len(pending) + accepted > 6:
                return False
            section = pending.pop()
            vector = section[-1] - section[0]
            length = np.linalg.norm(vector)
            if length < min(height, width)/6:
                return False
            offset = section - section[0]
            distance = np.abs(vector[0]*offset[:, 1]-vector[1]*offset[:, 0]) / length
            split = int(distance.argmax())
            # 1.75 px accounts for grid staircase and resize rounding.
            if distance[split] <= 1.75:
                accepted += 1
            else:
                pending.extend((section[:split+1], section[split:]))
        return accepted > 0

    for start in ends:
        if start in visited:
            continue
        points = [start]
        visited.add(start)
        while (next_point := next((p for p in graph[points[-1]] if p not in visited), None)) is not None:
            points.append(next_point)
            visited.add(next_point)
        if not broad_segments(np.array(points)):
            return False
    return len(visited) == len(graph)  # a closed contour can be a glyph


def _badge_broad_core(mask):
    inner = mask.copy()
    for _ in range(3):
        inner = ~_badge_dilate(~inner)
        inner[[0, -1], :] = False
        inner[:, [0, -1]] = False
    return inner


def _badge_broad_components(mask):
    # Every independently colored region must have a genuinely broad core.
    # A narrow stripe reaching the edge is not a second background color.
    inner = _badge_broad_core(mask)
    if not inner.any():
        return False
    reachable = inner
    while True:
        expanded = _badge_dilate(reachable) & mask
        if np.array_equal(expanded, reachable):
            return np.array_equal(expanded, mask)
        reachable = expanded


def _badge_shaded_band(rgb, mask):
    """One smooth row profile plus a broad cross-panel shade, not local knots."""
    x = np.linspace(-1., 1., rgb.shape[1])
    rows = np.flatnonzero(mask.sum(axis=1) >= 6)
    if len(rows) < 6:
        return None
    # Estimate the broad quadratic shade using only within-row comparisons.
    basis = np.stack((x, x*x), axis=1)
    groups = [basis[m] for m in mask[rows]]
    samples = [rgb[y, m] for y, m in zip(rows, mask[rows])]
    dx = np.concatenate([g-g.mean(axis=0) for g in groups])
    differences = np.concatenate([v-v.mean(axis=0) for v in samples])
    coefficients, *_ = np.linalg.lstsq(dx, differences, rcond=None)
    ramp = basis @ coefficients
    if np.max(np.abs(np.diff(ramp, axis=0))) > BACKGROUND_RESIDUAL:
        return None
    profile = np.array([np.median((rgb[y]-ramp)[mask[y]], axis=0) for y in rows])
    values = np.stack([np.interp(np.arange(len(rgb)), rows, v) for v in profile.T], axis=1)
    if (np.max(np.abs(np.diff(values, axis=0))) > BACKGROUND_RESIDUAL
            or np.max(np.minimum(np.maximum.accumulate(values, axis=0)-values,
                                 values-np.minimum.accumulate(values, axis=0))) > BACKGROUND_RESIDUAL):
        return None
    # Do not allow a short, raised profile in the newly supported high
    # palette to explain away a whole faint stripe. The normal wider shade
    # envelope remains unchanged for established palette colors.
    high_rows = np.any((rgb > _BADGE_BACKGROUND_REFERENCE) & mask[:, :, None], axis=1)
    if high_rows.any():
        radius = min(rgb.shape[:2])//9
        before = np.stack([values[max(0, i-radius):i+1].min(axis=0) for i in range(len(values))])
        after = np.stack([values[i:i+radius+1].min(axis=0) for i in range(len(values))])
        if np.any((np.minimum(values-before, values-after) > BACKGROUND_RESIDUAL/2) & high_rows):
            return None
    return values[:, None, :] + ramp


def _badge_transition_order(transition, dark, mixing, contrast):
    """Across each local crossing the color must progress in seam order."""
    for inside, labels, values, strength in ((transition, dark, mixing, contrast),
                                              (transition.T, dark.T, mixing.T, contrast.T)):
        for zone, labels_row, alpha, scale in zip(inside, labels, values, strength):
            for run in _runs(np.flatnonzero(zone)):
                if not len(run):
                    continue
                left, right = max(0, run[0]-1), min(len(zone)-1, run[-1]+1)
                section = slice(left, right+1)
                label = labels_row[section]
                if np.count_nonzero(label[:-1] != label[1:]) != 1:
                    continue
                direction = slice(None, None, 1 if label[0] else -1)
                a, local = alpha[section][direction], scale[section][direction]
                if np.max((np.maximum.accumulate(a)-a)*local) > BACKGROUND_RESIDUAL:
                    return False
    return True


def _badge_piecewise_seams(rgb):
    """Check broad seams that meet, change slope or leave at a side edge."""
    lo, hi = np.percentile(rgb, (20, 80), axis=(0, 1))
    channel = int(np.argmax(hi-lo))
    span = hi[channel]-lo[channel]
    if span <= 2*BACKGROUND_RESIDUAL:
        return False
    # These are segmentation proposals, not ink-acceptance thresholds. Try
    # an upper quantile per row as an additional reference: a broad monotone
    # end shade can reach the global midtone without creating another region.
    signal = rgb[:, :, channel]
    cut = lo[channel] + span/2
    local_cut = np.percentile(signal, 90, axis=1)[:, None] - span/2
    for threshold in (cut, np.minimum(cut, local_cut)):
        dark = signal < threshold
        if not _badge_seams(dark) or not all(_badge_broad_components(m) for m in (dark, ~dark)):
            continue
        edge = np.zeros(dark.shape, dtype=bool)
        across = dark[:, :-1] != dark[:, 1:]
        down = dark[:-1] != dark[1:]
        edge[:, :-1] |= across
        edge[:, 1:] |= across
        edge[:-1] |= down
        edge[1:] |= down
        transition = _badge_dilate(_badge_dilate(edge))
        models = []
        for region in (dark, ~dark):
            solid = region & ~transition
            for source, mask, transpose in ((rgb, solid, False),
                                             (rgb.transpose(1, 0, 2), solid.T, True)):
                model = _badge_shaded_band(source, mask)
                if model is None:
                    continue
                if transpose:
                    model = model.transpose(1, 0, 2)
                if np.max(np.abs(rgb[solid]-model[solid]), initial=0) <= BACKGROUND_RESIDUAL:
                    models.append(model)
                    break
        if len(models) != 2:
            continue
        a, b = models
        # At a geometrically established edge, luma and chroma are the
        # useful residuals: subsampled chroma can shift a little relative
        # to a luma edge. Solid backgrounds retain the stricter RGB check.
        ycc = np.array(((.299, -.168736, .5), (.587, -.331264, -.418688),
                        (.114, .5, -.081312)))
        delta = (b-a) @ ycc
        observed = (rgb-a) @ ycc
        scale = np.sum(delta*delta, axis=2)
        alpha = np.divide(np.sum(observed*delta, axis=2), scale,
                          out=np.zeros_like(scale), where=scale > 0)
        alpha = np.clip(alpha, 0, 1)
        error = observed - alpha[:, :, None]*delta
        if (np.max(np.abs(error[transition]), initial=0) <= BACKGROUND_RESIDUAL
                and _badge_transition_order(transition, dark, alpha, np.max(np.abs(b-a), axis=2))
                # The underlying segmentation alone can miss a stroke that
                # resembles a blend. Verify independent isocolor contours.
                and all(_badge_seams(np.where(transition, alpha < t, dark)) for t in (.5, .75))):
            reconstructed = np.where(dark[:, :, None], a, b)
            reconstructed[transition] = (a + alpha[:, :, None]*(b-a))[transition]
            if _badge_peak_support(rgb, reconstructed):
                return True
    return False


def _coherent_badge_background(rgb):
    """Check the entire inner panel, including strokes on seam pixels."""
    # Keep the original dark-area and white-ink guards. Only an explicit
    # broad-band reconstruction can justify a peak outside the plain-panel
    # palette. Its local residual and stroke evidence are still required.
    if np.mean(rgb.max(axis=2) <= 80) < .05 or not _no_white_ink(rgb):
        return False
    return ((int(rgb.max()) <= _BADGE_BACKGROUND_REFERENCE and _plain_background(rgb))
            or _badge_full_width_bands(rgb) or _badge_piecewise_seams(rgb))


def _blank_badge(image):
    # Inspect the surrounding inner panel as well as both PR4 glyph ROIs:
    # a real broad seam must continue outside a partial/individual number.
    return _coherent_badge_background(_rgb_region(image, (4, 6, 80, 64)))


def _song_visible(image):
    title = np.asarray(image.crop((151, 916, 529, 942)).convert("L"))
    level = np.asarray(image.crop((581, 977, 635, 1021)).convert("L"))

    return ((title > 135).sum() >= 10 and np.median(title) <= 115
            and (level > 180).sum() >= 60 and _thumbnail_match(image))


def _classify(image, calibration, geometry, *, verified=None):
    if not _ui_gate(image):
        return Observation("unknown", "selection UI not established", geometry)
    parts = crops(image)
    images = {k+".png": v for k, v in parts.items()}
    # Only these two panels determine slot, levels, fourth-slot emptiness
    # and badge conflicts. Reuse their successful checks on byte equality
    # within the same tracked selection. Never reuse title or row evidence.
    if (verified is not None and verified.kind == "song" and verified.geometry == geometry
            and verified.parts is not None
            and all(parts[k] == verified.parts[k] for k in ("levels", "difficulty"))):
        if not _song_visible(image):
            result = Observation("unknown", "song title, level or thumbnail not established", geometry)
        elif title_features(images) is None:
            result = Observation("unknown", "selected chart or title evidence conflicts or is missing", geometry)
        else:
            result = _song(image, geometry, parts, verified.slot, verified.levels, verified.reason)
        result._panel_ocr_reused = True
        return result

    measured = analyze_images(images, calibration)
    levels, details = tuple(measured["levels"]), measured["level_details"]
    slot = measured["slot"]
    # Only consider a folder when PR4 independently measured all four
    # cells as blank, no selected tab, and complete digit calibration.
    # This avoids trying any geometric background fit for an ordinary song.
    if (slot is None and set(calibration["digits"]) == set(range(10))
            and len(details) == 4 and all(d["status"] == "blank" for d in details)):
        tab_empty = _unhighlighted_tabs(parts["levels"], slot)
        cells_empty = tab_empty and all(_blank_cell(parts["levels"], (x, 20, x+54, 70))
                                        for x in (47, 162, 276, 391))
        left_empty = (cells_empty and _blank(parts["title"], (2, 3, 382, 31))
                      and _blank(parts["title"], (2, 35, 382, 64)))
        if left_empty and _blank_badge(parts["difficulty"]):
            # A selected folder name on the right is positive non-dark
            # evidence. Do not call a transient blank list or fade a folder.
            if not _ink(_text_mask(parts["title_right"].crop((2, 5, 406, 35)), (404, 15))):
                return Observation("unknown", "non-song row text not established", geometry)
            return Observation("folder", "explicitly blank difficulty/left title; non-song candidate",
                               geometry, parts, Signature.make(parts, folder=True))
    # Keep the prototype's song evidence gate (title, level, synchronized
    # illustration). PR4 adds selected-tab/level and reliable badge conflicts.
    if not _song_visible(image):
        return Observation("unknown", "song title, level or thumbnail not established", geometry)
    if (slot not in SLOTS or len(details) != 4
            or not all(d["status"] == "recognized" for d in details[:3])
            or details[3]["status"] not in ("recognized", "blank")
            or any(v is not None and not 1 <= v <= 20 for v in levels)):
        return Observation("unknown", "cannot establish available chart levels and selected slot", geometry)
    # Distinguish a fourth-slot reading failure/low signal from real emptiness.
    if details[3]["status"] == "blank" and not _blank_cell(parts["levels"], (391, 20, 445, 70)):
        return Observation("unknown", "fourth-slot blank is not clear", geometry)
    idx = SLOTS.index(slot)
    if (levels[idx] is None or measured["right_check"]["status"] == "conflict"
            or measured["features"] is None):
        return Observation("unknown", "selected chart or title evidence conflicts or is missing", geometry)
    reason = "song" + ("; right badge unverified" if measured["right_check"]["status"] != "match" else "")
    return _song(image, geometry, parts, idx, levels, reason)


def _song(image, geometry, parts, idx, levels, reason):
    sig = Signature.make(parts)
    if not all(_ink(mask) for mask in sig.titles):
        return Observation("unknown", "title/artist evidence not strong enough", geometry)
    # Supplementary, position-specific row evidence only; no extra raw data
    # goes into the five saved crops. Check surrounding row geometry rather
    # than infer it from an observed candidate title or image hash alone.
    sig.row = _list_row_evidence(image, 0, sig.titles[2])
    adjacent, above, two_below = (
        tuple(_list_row_evidence(image, dy) for dy in (174, -174, 348))
        if sig.row is not None else (None, None, None))
    return Observation("song", reason, geometry, parts, sig, idx, levels,
                       adjacent, above, two_below)


def centered(size, horizontal):
    w, h = size
    ratio = 16/9 if horizontal else 9/16
    cw, ch = min(w, round(h*ratio)), min(h, round(w/ratio))
    x, y = (w-cw)//2, (h-ch)//2
    return x, y, x+cw, y+ch


# Detector reads only the five BOXES, fixed UI-gate / thumbnail / song
# crops, and four list rows at offsets -174, 0, +174, +348. The latter's
# highest bottom is 1053+348=1401; the lowest top is jacket y=225.
# Keep this conservative rectangular envelope in sync with those accesses.
# Compare after the identical crop/flip/rotate/resize pipeline, so pixels
# outside this envelope that affect resampling cannot bypass recognition.
DETECTOR_EVIDENCE_BOX = (0, 225, SIZE[0], 1401)


class Detector:
    def __init__(self, calibration, rotate="auto", flip_y=False):
        if rotate != "auto" and int(rotate) not in TURN:
            raise ValueError("unsupported rotation")
        self.calibration, self.rotate, self.flip_y = calibration, rotate, flip_y
        self.last = None
        self._echo_observation = self._echo_pixels = self._echo_configuration = None
        self._echo_panels = None

    def observe(self, image):
        return self._observe_verified(image, None)

    def observe_continuation(self, image, previous):
        """Fresh classification with byte-exact reuse of *only* measured panels.

        A fully classified immediately previous detector result is required.
        Changed panels, geometry or configuration take the full OCR path;
        UI, song, all title and list gates are evaluated on the new pixels.
        Checkpoint results cannot seed this path.
        """
        config = (id(self.calibration), self.rotate, self.flip_y, self.last)
        verified = (previous if self._echo_observation is previous
                    and self._echo_configuration == config
                    and self._echo_panels == self._panel_snapshot(previous) else None)
        return self._observe_verified(image, verified)

    @staticmethod
    def _panel_snapshot(ob):
        if ob is None or ob.parts is None:
            return None
        return (ob.geometry, ob.slot, tuple(ob.levels), ob.reason,
                tuple((im.size, im.mode, im.tobytes())
                      for im in (ob.parts["levels"], ob.parts["difficulty"])))

    def _observe_verified(self, image, verified):
        self._echo_observation = self._echo_pixels = self._echo_configuration = None
        self._echo_panels = None
        result = self._observe(image, verified, remember=True)
        if result.kind == "song":
            # Provenance for exact-image Down echo reuse. A fabricated
            # Observation or a checkpoint is not a full recognition.
            result._source_echo_detector = self
        return result

    def echo_pixels(self, image, geometry):
        """Exact normalized evidence input for the known first rotation only."""
        if not isinstance(image, Image.Image) or geometry is None:
            return None
        size, box, flip, angle = geometry
        if (image.mode != "RGB" or image.size != size
                or flip != self.flip_y or self.last != angle
                or self.rotate != "auto" and int(self.rotate) != angle
                or box != centered(size, angle in (90, 270))):
            return None
        norm = ImageOps.flip(image) if flip else image
        norm = norm if box == (0, 0, *size) else norm.crop(box)
        if angle:
            norm = norm.transpose(TURN[angle])
        if norm.size != SIZE:
            norm = norm.resize(SIZE, Image.Resampling.BILINEAR)
        return norm.crop(DETECTOR_EVIDENCE_BOX).tobytes()

    def observe_checkpoint(self, image, verified):
        """Catch up with a queued publication without repeating identical panel OCR."""
        self._echo_observation = self._echo_pixels = self._echo_configuration = None
        self._echo_panels = None
        return self._observe(image, verified)

    def _observe(self, image, verified, *, remember=False):
        oriented = oriented_pixels(image, self.flip_y)
        if self.rotate != "auto":
            angles = [int(self.rotate)]
        else:
            angles = [0, 180, 90, 270] if image.width <= image.height else [90, 270, 0, 180]
            if self.last in angles:
                angles.remove(self.last)
                angles.insert(0, self.last)
        unknown = Observation("unknown", "selection UI not established")
        for angle in angles:
            box = centered(image.size, angle in (90, 270))
            if min(box[2]-box[0], box[3]-box[1]) < 320:
                continue
            geometry = (image.size, box, self.flip_y, angle)
            norm = normalized_rgb(oriented, geometry)
            if not _ui_gate(norm):
                continue
            # Do not reinterpret a known selection UI at another rotation
            # merely because a transition temporarily fails the song gate.
            result = _classify(norm, self.calibration, geometry, verified=verified)
            self.last = angle
            if remember and result.kind == "song":
                self._echo_observation = result
                self._echo_panels = self._panel_snapshot(result)
                self._echo_pixels = norm.crop(DETECTOR_EVIDENCE_BOX).tobytes()
                self._echo_configuration = (id(self.calibration), self.rotate, self.flip_y, self.last)
            return result
        return unknown


class Stable:
    """Stable evidence from distinct acquisition publications, not cache reads."""
    def __init__(self, seconds=.60, min_frames=3):
        if seconds < 0 or min_frames < 3:
            raise ValueError("invalid stability requirements")
        self.seconds, self.min_frames = seconds, min_frames
        self.generation = self.sequence = self.last_acquisition = None
        self.reset()

    def reset(self):
        # Keep acquisition identity when resetting the current selection:
        # a cached last frame must not restart a fresh observation window.
        self.first = self.previous = None
        self.start = self.last = None
        self.count = 0
        self.emitted = False

    def push(self, observation, *, generation, sequence, at):
        if (generation is None or type(sequence) is not int or sequence < 0 or not isinstance(at, (int, float))
                or not math.isfinite(at)):
            self.reset()
            return False
        if generation != self.generation:
            self.reset()
            self.generation, self.sequence, self.last_acquisition = generation, None, None
        if self.sequence is not None and (sequence <= self.sequence or at <= self.last_acquisition):
            return False
        self.sequence, self.last_acquisition = sequence, at
        if observation.kind not in ("song", "folder") or observation.sig is None:
            self.reset()
            return False
        if (self.first is None or not 0 < at-self.last <= .40
                or not self.previous.stable_with(observation)
                or (not self.emitted and not self.first.stable_with(observation))):
            self.reset()
            self.first, self.start = observation, at
        self.previous, self.last = observation, at
        self.count += 1
        return not self.emitted and self.count >= self.min_frames and at-self.start >= self.seconds


def read_parts(folder):
    return {k: proposal.read_png(folder / (k+".png"), (r-x, b-y))
            for k, (x, y, r, b) in BOXES.items()}


def _file_id(st):
    return st.st_dev, st.st_ino


def _sync_directory(path):
    # POSIX directory fsync persists entry changes as well as file contents.
    # Windows does not expose directory fsync through os.open; file flush and
    # same-directory rename are the strongest portable operations here.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def validate_receiver_logs(path):
    """Allow only the collector's existing logger layout.

    The rotating logger uses ordinary log files directly in log/.  Never
    follow a link or rotate a hard-linked file into a different work area.
    An empty receiver-logs directory is valid after failed initialization.
    """
    import re
    path = proposal.safe_path(path)
    if not path.is_dir():
        raise ValueError("receiver-logs must be a directory")
    for child in path.iterdir():
        info = child.lstat()
        if (child.name != "log" or proposal.is_link(info)
                or not stat.S_ISDIR(info.st_mode)):
            raise ValueError("unexpected receiver-logs entry")
        for entry in child.iterdir():
            info = entry.lstat()
            if (proposal.is_link(info) or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or not re.fullmatch(r"[A-Za-z0-9_.-]+\.log(?:\.[1-3])?", entry.name)):
                raise ValueError("unexpected or linked receiver log")


def _write_capture_pngs(stage, parts, names=None, *, before_each=None):
    """Shared durable write of one exact five-crop set; no interpretation."""
    _parts_check(parts)
    names = names if names is not None else {k:k+".png" for k in BOXES}
    if (set(names) != set(BOXES) or len(set(names.values())) != len(BOXES)
            or any(Path(name).name != name or not name.endswith(".png")
                   for name in names.values())):
        raise ValueError("invalid capture PNG names")
    for key, part in parts.items():
        if before_each is not None:
            before_each()
        path = stage/names[key]
        with path.open("xb") as stream:
            part.save(stream, format="PNG", compress_level=2)
            stream.flush()
            os.fsync(stream.fileno())


def _ordinary_tree(root):
    def fail(error):
        raise error
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(directory)
        if parent == root:
            if any(not (name.startswith(("chart_", ".pending-")) or
                        name in (RECEIVER_LOGS, MANUAL_CAPTURE_DIR)) for name in dirs):
                raise ValueError("choose an individual collection directory, not its parent")
            if RECEIVER_LOGS in files or MANUAL_CAPTURE_DIR in files:
                raise ValueError("reserved collection namespace must be a directory")
            if RECEIVER_LOGS in dirs:
                validate_receiver_logs(root / RECEIVER_LOGS)
        if (any(name in files or name in dirs for name in MARKERS)
                or any(name.casefold().startswith("round-") for name in dirs)):
            raise ValueError("collection overlaps an existing review or registration")
        for names, predicate in ((dirs, stat.S_ISDIR), (files, stat.S_ISREG)):
            for name in names:
                info = (parent/name).lstat()
                if proposal.is_link(info) or not predicate(info.st_mode):
                    raise ValueError("linked or nonordinary collection entry")


def _safe_collection(root, protected):
    root = proposal.safe_path(Path(root).expanduser(), missing=True)
    if proposal.overlap(root, proposal.REPO):
        raise ValueError("collection overlaps repository")
    for item in protected:
        if proposal.overlap(root, proposal.safe_path(item, missing=True)):
            raise ValueError("collection overlaps a protected input/output")
    if any(p.name.casefold().startswith("chart_") for p in (root, *root.parents)):
        raise ValueError("collection cannot be a captured chart directory")
    # ReviewNew reserves its round-* namespace before any snapshot is
    # written. This also protects a freshly created round in the small
    # interval before its preparing marker is installed.
    if any(p.name.casefold().startswith("round-")
           or MANUAL_CAPTURE_NAME.fullmatch(p.name.casefold())
           or p.name.casefold() in (RECEIVER_LOGS, MANUAL_CAPTURE_DIR)
           for p in (root, *root.parents)):
        raise ValueError("collection overlaps reserved review, receiver log or capture-only directory")
    for parent in (root, *root.parents):
        if any((parent/name).exists() or (parent/name).is_symlink() for name in MARKERS):
            raise ValueError("collection overlaps an existing review or registration")
    return root


# Keep the BEST overlay in the comparison; INNER deliberately does not.
_RECAPTURE_CENTER = (20, 20, 364, 364)
_RECAPTURE_CANDIDATES = 8


def _recapture_context(info, slot, levels):
    if not isinstance(info, dict) or info.get("method") not in ("spout", "screen"):
        return None
    if (type(info.get("stable_frames")) is not int or info["stable_frames"] < 3
            or type(info.get("stable_ms")) is not int or info["stable_ms"] < 600
            or info.get("still_input") is not False
            or info.get("collection_slot") != slot or slot not in SLOTS
            or not isinstance(levels, (tuple, list)) or len(levels) != len(SLOTS)
            or any(type(x) is not int or not 1 <= x <= 20 for x in levels[:3])
            or (levels[3] is not None and (type(levels[3]) is not int or not 1 <= levels[3] <= 20))
            or levels[SLOTS.index(slot)] is None):
        return None

    def coords(v, n):
        return isinstance(v, (list, tuple)) and len(v) == n and all(type(x) is int for x in v)

    geometry = info.get("geometry")
    if not isinstance(geometry, (list, tuple)) or len(geometry) != 4:
        return None
    size, box, flip, angle = geometry
    if (not coords(size, 2) or min(size) < 320 or not coords(box, 4)
            or type(flip) is not bool or type(angle) is not int or angle not in TURN
            or tuple(box) != centered(size, angle in (90, 270))
            or min(box[2]-box[0], box[3]-box[1]) < 320):
        return None
    # Legacy rows did not say whether an input region was applied. Those
    # remain eligible for exact matching only, without rewriting their meta.
    if "capture_region" not in info:
        return None
    region = info["capture_region"]
    if region is not None and (not coords(region, 4) or min(region[:2]) < 0
                               or tuple(region[2:]) != tuple(size)):
        return None
    return (info["method"], tuple(size), tuple(box), flip, angle,
            None if region is None else tuple(region), slot, tuple(levels))


def _recapture_key(parts, context):
    key = sha256(repr(context).encode("ascii"))
    key.update(parts["difficulty"].tobytes())
    key.update(parts["jacket"].crop(_RECAPTURE_CENTER).tobytes())
    return key.digest()


def _saved_recapture_context(meta):
    source = meta.get("source")
    if (meta.get("schema") != 1 or meta.get("stable") is not True
            or meta.get("transition") is not False or meta.get("stability") != "live_stable"
            or meta.get("reference_size") != list(SIZE)
            or meta.get("boxes_ltrb") != {k: list(box) for k, box in BOXES.items()}
            or not isinstance(meta.get("png_digest"), str)
            or not isinstance(source, dict) or type(source.get("forced")) is not bool):
        return None
    return _recapture_context(source, meta.get("observed_slot"), meta.get("observed_levels"))


def _recapture_panes_match(a, b):
    # No shifted/subsequence matches. Demand interior ink of appreciable size
    # and reject either edge even when only one end appears clipped. A narrow
    # leading margin tolerates ordinary left-aligned text.
    def complete(mask):
        ys, xs = np.where(mask > 20)
        return (len(xs) >= 45 and np.ptp(xs) >= 12 and np.ptp(ys) >= 5
                and xs.min() >= 2 and xs.max() < mask.shape[1]-22)

    for x, y in zip(a, b):
        if not (complete(x) and complete(y)) or np.max(np.abs(x-y)) > 3:
            return False
    return True


def _recapture_same(parts, other):
    center = parts["jacket"].crop(_RECAPTURE_CENTER)
    if (center.tobytes() != other["jacket"].crop(_RECAPTURE_CENTER).tobytes()
            or parts["difficulty"].tobytes() != other["difficulty"].tobytes()):
        return False
    # Flat/blank images are not corroboration.
    pixels = np.asarray(center.convert("L"))
    if np.std(pixels) < 12:
        return False
    # Compare each rendered digit in place while ignoring colored tab
    # animation. A different digit cannot be averaged over the whole strip.
    for slot in SLOTS:
        for position in ("tens", "ones"):
            a = digit_crop(parts["levels"], slot, position)
            b = digit_crop(other["levels"], slot, position)
            if (np.abs(a-b).mean() > .012
                    or np.any(((a > .7) & (b < .3)) | ((b > .7) & (a < .3)))):
                return False
    # Keep the pre-existing duplicate gate: partial edge-status evidence is
    # sufficient only for collection titles, never for suppressing a capture.
    return _recapture_panes_match(_collection_text_masks(parts, clipped_status=False),
                                  _collection_text_masks(other, clipped_status=False))


class Catalog:
    """Locked collection; commit one directory at a time. No trusted index file.

    Keep only fingerprints and paths in RAM; verify a matching committed
    record again before skipping. Corrupt/missing rows remain on
    disk for review and never suppress future captures.
    """
    def __init__(self, root, protected=(), *, status=None):
        self.root = _safe_collection(root, protected)
        if self.root.exists():
            if not self.root.is_dir():
                raise ValueError("collection must be a directory")
            # Detect existing nested result directories and links before
            # creating a lock file in a user-selected directory.
            _ordinary_tree(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._root_id = _file_id(proposal.safe_path(self.root).stat())
        self._fd = None
        self.paths, self.issues = [], []
        self._index = {}
        self._recapture_index = {}
        self._status = status or (lambda msg: None)
        self.progress = {}
        try:
            self._lock()
            self._rebuild()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _lock(self):
        path = self.root / LOCK
        if path.exists() or path.is_symlink():
            self._lock_info(path)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        self._fd = os.open(path, flags, 0o600)
        info = self._lock_info(path)
        if _file_id(info) != _file_id(os.fstat(self._fd)):
            raise ValueError("collection lock changed")
        try:
            if os.name == "nt":
                import msvcrt
                # Existing zero-length prototype lock files are supported.
                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("collection busy (another collector)") from exc
        self._lock_id = _file_id(info)
        self._check()

    @staticmethod
    def _lock_info(path):
        info = proposal.safe_path(path).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1:
            raise ValueError("invalid collection lock file")
        return info

    def _check(self):
        if (self._fd is None or _file_id(proposal.safe_path(self.root).stat()) != self._root_id
                or _file_id(self._lock_info(self.root/LOCK)) != self._lock_id):
            raise ValueError("collection lock or root changed")

    def _warn(self, path, error):
        message = f"{path.name}: {error}"
        self.issues.append(message)
        self._status("[WARN] " + message)

    def _remember_recapture(self, parts, meta, folder, exact):
        context = _saved_recapture_context(meta)
        # A valid-looking metadata slot alone cannot corroborate a
        # recapture: the saved selected-tab pixels must attest to that slot.
        if context is not None and tab_measure(parts["levels"])[0] == context[-2]:
            bucket = self._recapture_index.setdefault(_recapture_key(parts, context), [])
            if len(bucket) < _RECAPTURE_CANDIDATES:
                bucket.append((folder, exact, meta["png_digest"]))

    def _read_record(self, folder):
        # Never trust coarse_rgb, existing index metadata, or claimed digests.
        # Older captures without meta remain usable PR4 inputs, but missing
        # stability provenance means they cannot justify a duplicate skip.
        if not proposal.safe_path(folder).is_dir():
            raise ValueError("capture not directory")
        expected = {k+".png" for k in BOXES}
        def identity():
            snapshots = []
            for path in (folder, *(folder/name for name in sorted(expected | {"meta.json"}))):
                st = path.lstat()
                snapshots.append((_file_id(st), st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
            return tuple(snapshots)

        before = identity()
        raw = proposal.read_bytes(folder/"meta.json", proposal.MAX_JSON_BYTES)
        meta = parse(raw)
        flags = ("transition", "switching", "in_transition", "stable")
        if (not isinstance(meta, dict) or type(meta.get("schema", 1)) is not int
                or meta.get("schema", 1) != 1
                or any(k in meta and type(meta[k]) is not bool for k in flags)
                or any(meta.get(k) for k in flags[:3]) or meta.get("stable") is False):
            raise ValueError("capture metadata invalid or transition")
        if {path.name for path in folder.glob("*.png")} != expected:
            raise ValueError("capture PNG set changed or incomplete")
        payloads = {key: proposal.read_bytes(folder/(key+".png"), proposal.MAX_PNG_BYTES)
                    for key in BOXES}
        digest = capture_digest((k+".png", payloads[k]) for k in sorted(payloads))
        if "png_digest" in meta and meta["png_digest"] != digest:
            raise ValueError("capture PNG digest no longer matches metadata")
        parts = {key: proposal.decode_png(payloads[key], (r-x, b-y))
                 for key, (x, y, r, b) in BOXES.items()}
        if (proposal.read_bytes(folder/"meta.json", proposal.MAX_JSON_BYTES) != raw
                or identity() != before):
            raise ValueError("capture files changed during verification")
        return parts, meta

    def _rebuild(self):
        self._check()
        _ordinary_tree(self.root)
        folders = sorted(self.root.glob("chart_*"))
        last = None
        for i, folder in enumerate(folders, 1):
            if i == 1 or i % 100 == 0:
                self._status(f"[CATALOG] {i}/{len(folders)}")
            try:
                parts, meta = self._read_record(folder)
                key = crop_digest(parts)
                self._index.setdefault(key, []).append(folder)
                self._remember_recapture(parts, meta, folder, key)
                self.paths.append(folder)
                # The recorded timestamp is a hint, not coverage proof. A
                # recent committed capture may precede an interrupted progress save.
                try:
                    timestamp = datetime.fromisoformat(meta.get("captured_at", "")).timestamp()
                except (ValueError, TypeError, OverflowError, OSError):
                    timestamp = folder.stat().st_mtime
                if last is None or (timestamp, folder.name) > last[0]:
                    last = ((timestamp, folder.name), meta)
            except (OSError, ValueError, TypeError, KeyError, SyntaxError, EOFError,
                    struct.error, Image.DecompressionBombError) as exc:
                self._warn(folder, exc)
        path = self.root / PROGRESS
        if path.exists():
            try:
                progress = parse(proposal.read_bytes(path, proposal.MAX_JSON_BYTES))
                if not isinstance(progress, dict) or progress.get("schema") != 1:
                    raise ValueError("invalid progress")
                self.progress = progress
            except (OSError, ValueError, TypeError) as exc:
                self._warn(path, exc)
        # Use final committed capture as recovery hint, even if progress has
        # not been written, stale or corrupt. Never infer completed coverage.
        for field in ("last_committed_capture", "last_committed_slot", "last_committed_levels"):
            self.progress.pop(field, None)
        if last is not None:
            self.progress["last_committed_capture"] = last[0][1]
            meta = last[1]
            self.progress["last_committed_slot"] = meta.get("observed_slot")
            self.progress["last_committed_levels"] = meta.get("observed_levels")
        self._status(f"[CATALOG] verified {len(self.paths)} captures; issues {len(self.issues)}")

    def duplicate(self, sig, *, parts=None, info=None, slot=None, levels=None):
        self._check()
        if sig.folder or (parts is not None and crop_digest(parts) != sig.exact_key):
            return None
        for folder in self._index.get(sig.exact_key, ()):
            try:
                stored, _ = self._read_record(folder)
                if crop_digest(stored) == sig.exact_key:
                    self._check()
                    self._status(f"[DUPLICATE EXACT] {folder.name}")
                    return folder
            except (OSError, ValueError, TypeError, KeyError, SyntaxError, EOFError,
                    struct.error, Image.DecompressionBombError) as exc:
                self._warn(folder, exc)
        context = _recapture_context(info, slot, levels)
        if parts is None or context is None or tab_measure(parts["levels"])[0] != slot:
            return None
        for folder, exact, digest in self._recapture_index.get(_recapture_key(parts, context), ()):
            try:
                stored, meta = self._read_record(folder)
                if (_saved_recapture_context(meta) == context and meta["png_digest"] == digest
                        and crop_digest(stored) == exact and tab_measure(stored["levels"])[0] == slot
                        and _recapture_same(parts, stored)):
                    self._check()
                    self._status(f"[DUPLICATE RECAPTURE] {folder.name}")
                    return folder
            except (OSError, ValueError, TypeError, KeyError, SyntaxError, EOFError,
                    struct.error, Image.DecompressionBombError) as exc:
                self._warn(folder, exc)
        return None

    def save(self, parts, sig, info, *, force=False, slot=None, levels=None):
        self._check()
        if sig.folder or crop_digest(parts) != sig.exact_key:
            raise ValueError("capture changed or not a song")
        now = datetime.now().astimezone()
        name = "chart_" + now.strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid.uuid4().hex[:10]
        target = self.root/name
        stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=self.root))
        try:
            mark("png_start")
            _write_capture_pngs(stage, parts)
            mark("png_end")
            png_digest = capture_digest((p.name, proposal.read_bytes(p, proposal.MAX_PNG_BYTES))
                                        for p in sorted(stage.glob("*.png")))
            stable_frames = info.get("stable_frames")
            stable = (info.get("method") in {"spout", "screen"}
                      and type(stable_frames) is int and stable_frames >= 3)
            meta = {"schema": 1, "captured_at": now.isoformat(), "reference_size": SIZE,
                    "boxes_ltrb": BOXES, "compare_ltrb": (110, 258, 430, 544),
                    "coarse_rgb": base64.b64encode(parts["jacket"].crop(INNER).resize(
                        (12, 10), Image.Resampling.BILINEAR).tobytes()).decode("ascii"),
                    "source": {**info, "forced": force},
                    "observed_slot": slot, "observed_levels": levels,
                    "png_digest": png_digest, "transition": False,
                    "stability": "live_stable" if stable else (
                        "unverified_still" if info.get("method") == "image" else "unverified")}
            if stable:
                meta["stable"] = True
            with (stage/"meta.json").open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(meta, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            mark("verify_start")
            staged_parts, staged_meta = self._read_record(stage)
            if crop_digest(staged_parts) != sig.exact_key:
                raise ValueError("staged capture verification failed")
            mark("verify_end")
            _sync_directory(stage)
            self._check()
            if target.exists() or target.is_symlink():
                raise ValueError("capture destination already exists")
            stage.rename(target)
            _sync_directory(self.root)
            mark("commit_end")
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        self._index.setdefault(sig.exact_key, []).append(target)
        self._remember_recapture(staged_parts, staged_meta, target, sig.exact_key)
        self.paths.append(target)
        self.progress.update(last_committed_capture=name, last_committed_slot=slot,
                             last_committed_levels=levels)
        return target

    def record_progress(self, **kwargs):
        self._check()
        path = self.root/PROGRESS
        if path.exists() or path.is_symlink():
            info = proposal.safe_path(path).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("invalid progress file")
        data = {**self.progress, **kwargs, "schema": 1}
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".progress-",
                                             suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                stream.write((json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)+"\n").encode("utf8"))
                stream.flush()
                os.fsync(stream.fileno())
            self._check()
            os.replace(temp, path)
            _sync_directory(self.root)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        self.progress = data
