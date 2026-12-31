"""Offline collection evidence and durable local capture storage (PR6).

The geometry/crop contract and the basic signature masks derive from the
maintainer's collection prototype. No game, network, UI or runtime code here.
PR4's calibration/recognition helpers are reused unchanged.
"""
from __future__ import annotations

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
from tools.select_propose_image import (
    SLOTS, RIGHT_LEVEL_BOX, RIGHT_SLOT_BOX, TITLE_BOXES,
    DIGIT_X, DIGIT_WIDTH, levels_measure, right_measure, digit_crop, tab_measure, load_calibration as _load_calibration,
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


def oriented_pixels(image, flip):
    return ImageOps.flip(image) if flip else image


def normalized_rgb(oriented, geometry):
    """Keep the existing flip, crop, rotation, resize and RGB conversion order."""
    size, box, _, angle = geometry
    norm = oriented
    if box != (0, 0, *size):
        norm = norm.crop(box)
    if angle:
        norm = norm.transpose(TURN[angle])
    if norm.size != SIZE:
        norm = norm.resize(SIZE, Image.Resampling.BILINEAR)
    return norm if norm.mode == "RGB" else norm.convert("RGB")


def apply_region(image, region):
    if region is None:
        return image
    x, y, w, h = region
    if not (x >= 0 and y >= 0 and w >= 320 and h >= 320
            and x + w <= image.width and y + h <= image.height):
        raise ValueError("capture region outside input")
    return image.crop((x, y, x+w, y+h))


def small(image, size):
    return np.asarray(image.resize(size, Image.Resampling.BILINEAR), dtype=np.int16)


def mae(a, b):
    return float(np.abs(a - b).mean())


def _text_mask(image, size):
    gray = small(image.convert("L"), size)
    return np.clip((gray[:, :-2] + 2*gray[:, 1:-1] + gray[:, 2:]) // 4 - 70, 0, 140)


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


def _adjacent_title_differs(a, b):
    if not (_ink(a) and _ink(b)) or text_matches(a, b):
        return False
    delta = np.abs(a-b)
    return (delta.sum() >= .42*int(a.sum()+b.sum())
            and np.count_nonzero(delta > 50) >= 22
            and not _shared_title_extent(a, b))


def _thumbnail_correlation(a, b):
    x, y = a-a.mean(), b-b.mean()
    return float((x*y).mean()/max(1., x.std()*y.std()))


@dataclass(eq=False, frozen=True)
class RowEvidence:
    """Independent right-list row evidence, not a chart ID or saved crop."""
    title: np.ndarray
    thumbnail: np.ndarray


    def contradicts(self, other):
        if not (_ink(self.title) and _ink(other.title)):
            return False
        if not (_may_scroll(self.title) or _may_scroll(other.title)):
            return _different_text(self.title, other.title)
        return (mae(self.thumbnail, other.thumbnail) >= 18
                and _thumbnail_correlation(self.thumbnail, other.thumbnail) <= .88
                and _adjacent_title_differs(self.title, other.title))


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

    def different_song(self, other):
        # Both title panes must provide positive different-text evidence. A
        # failed match or changed artist/artwork is not evidence of next song.
        return (not self.folder and not other.folder
                and all(_different_text(self.titles[i], other.titles[i]) for i in (0, 2)))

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
    sig: Signature | CaptureKey | None = None
    slot: int | None = None
    levels: tuple | None = None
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



def _blank_cell(image, box):
    # Only inspect the digit interiors. Faint/partial digits are unknown.
    return max(peak for _, peak in image.crop(box).getextrema()) <= 80


@dataclass(frozen=True)
class CaptureKey:
    exact_key: bytes
    folder: bool = False


def blank_panel(panel):
    return all(_blank_cell(panel, (x, 20, x+2*DIGIT_WIDTH, 70)) for x in DIGIT_X)


def classify(image, calibration, geometry, *, automatic=False):
    panel = image.crop(BOXES["levels"])
    slot = tab_measure(panel)[0]
    digits = calibration["digits"]
    unknown = Observation("unknown", "cannot establish levels or selected slot", geometry)
    if set(digits) != set(range(10)):
        return unknown
    if slot is None:
        if not blank_panel(panel):
            return unknown
        if automatic:
            return Observation("folder", "empty levels", geometry)
        parts = crops(image)
        return Observation("folder", "empty levels", geometry, parts, Signature.make(parts, folder=True))

    values, details, _ = levels_measure(panel, digits)
    levels = tuple(values)
    idx = SLOTS.index(slot)
    if (any(d["status"] != "recognized" for d in details[:3])
            or details[3]["status"] not in ("recognized", "blank")
            or levels[idx] is None or any(v is not None and not 1 <= v <= 20 for v in levels)
            or levels[3] is None and not _blank_cell(panel, (391,20,445,70))):
        return unknown
    parts = crops(image)
    if automatic:
        sig = CaptureKey(crop_digest(parts))
    else:
        # Manual has no input direction or transition event to rely on.
        if not _song_visible(image):
            return unknown
        if right_measure(parts["difficulty"], calibration["right"], slot, levels[idx])["status"] == "conflict":
            return unknown
        sig = Signature.make(parts)
        if not all(_ink(mask) for mask in sig.titles):
            return unknown
    return Observation("song", "song", geometry, parts, sig, idx, levels)


def _song_visible(image):
    title = np.asarray(image.crop((151, 916, 529, 942)).convert("L"))
    level = np.asarray(image.crop((581, 977, 635, 1021)).convert("L"))

    return ((title > 135).sum() >= 10 and np.median(title) <= 115
            and (level > 180).sum() >= 60 and _thumbnail_match(image))


def centered(size, horizontal):
    w, h = size
    ratio = 16/9 if horizontal else 9/16
    cw, ch = min(w, round(h*ratio)), min(h, round(w/ratio))
    x, y = (w-cw)//2, (h-ch)//2
    return x, y, x+cw, y+ch


class Detector:
    def __init__(self, calibration, rotate="auto", flip_y=False):
        if rotate != "auto" and int(rotate) not in TURN:
            raise ValueError("unsupported rotation")
        self.calibration, self.rotate, self.flip_y = calibration, rotate, flip_y
        self.last = None

    def observe(self, image):
        norm, geometry = self.normalize(image)
        if norm is None:
            return Observation("unknown", "selection UI not established")
        return classify(norm, self.calibration, geometry)

    def normalize(self, image):
        oriented = oriented_pixels(image, self.flip_y)
        if self.rotate != "auto":
            angles = [int(self.rotate)]
        else:
            angles = [0, 180, 90, 270] if image.width <= image.height else [90, 270, 0, 180]
            if self.last in angles:
                angles.remove(self.last)
                angles.insert(0, self.last)
        for angle in angles:
            box = centered(image.size, angle in (90, 270))
            if min(box[2]-box[0], box[3]-box[1]) < 320:
                continue
            geometry = (image.size, box, self.flip_y, angle)
            norm = normalized_rgb(oriented, geometry)
            if not _ui_gate(norm):
                continue
            self.last = angle
            return norm, geometry
        return None, None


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


def _timed_capture(info):
    elapsed = info.get("elapsed_ms")
    return (info.get("method") == "spout" and info.get("collection_mode") in ("down", "all")
            and info.get("quality_origin") in ("F8_release", "DOWN", "LEFT", "RIGHT")
            and info.get("quality_ms") == 250 and type(elapsed) in (int, float)
            and 250 <= elapsed <= 1000)


def _recapture_context(info, slot, levels):
    if not isinstance(info, dict) or info.get("method") not in ("spout", "screen"):
        return None
    if (not _timed_capture(info) and (type(info.get("stable_frames")) is not int or info["stable_frames"] < 3
            or type(info.get("stable_ms")) is not int or info["stable_ms"] < 600)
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
    if (meta.get("schema") != 1 or meta.get("transition") is not False
            or not isinstance(source, dict)
            or not ((meta.get("stability") == "live_stable" and meta.get("stable") is True)
                    or (meta.get("stability") == "input_wait" and _timed_capture(source)))
            or meta.get("reference_size") != list(SIZE)
            or meta.get("boxes_ltrb") != {k: list(box) for k, box in BOXES.items()}
            or not isinstance(meta.get("png_digest"), str)
            or type(source.get("forced")) is not bool):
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
            _write_capture_pngs(stage, parts)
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
                    "stability": "input_wait" if _timed_capture(info) else "live_stable" if stable else (
                        "unverified_still" if info.get("method") == "image" else "unverified")}
            if stable:
                meta["stable"] = True
            with (stage/"meta.json").open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(meta, stream, ensure_ascii=False, allow_nan=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            staged_parts, staged_meta = self._read_record(stage)
            if crop_digest(staged_parts) != sig.exact_key:
                raise ValueError("staged capture verification failed")
            _sync_directory(stage)
            self._check()
            if target.exists() or target.is_symlink():
                raise ValueError("capture destination already exists")
            stage.rename(target)
            _sync_directory(self.root)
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
