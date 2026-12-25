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
    SLOTS, TAB_X, RIGHT_LEVEL_BOX, RIGHT_SLOT_BOX, TITLE_BOXES,
    analyze_images, load_calibration as _load_calibration,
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


def _ink(mask):
    return int(mask.sum()) >= 1000 and np.count_nonzero(mask > 20) >= 12


def _may_scroll(mask):
    return int(mask[:, -22:].sum()) >= 450 and int(mask[:, :22].sum()) >= 180


def text_matches(a, b):
    """Positive evidence from one text pane; no substitution by other panes."""
    if not (_ink(a) and _ink(b)):
        return False

    def similar(x, y):
        energy = int(x.sum() + y.sum())
        delta = np.abs(x-y)
        return energy >= 1000 and delta.sum() < .22 * energy and np.count_nonzero(delta > 78) < 22

    if similar(a, b):
        return True
    # Limit shift comparison to a marquee with visible strokes near both ends.
    # Comparing arbitrary substrings can identify a distinct title as the same.
    if not (_may_scroll(a) and _may_scroll(b)):
        return False
    for dx in range(1, min(96, a.shape[1]//4)+1):
        if similar(a[:, dx:], b[:, :-dx]) or similar(a[:, :-dx], b[:, dx:]):
            return True
    return False


def _different_text(a, b):
    if not (_ink(a) and _ink(b)) or _may_scroll(a) or _may_scroll(b):
        return False
    return (not text_matches(a, b)
            and np.abs(a-b).sum() >= .42 * int(a.sum()+b.sum())
            and np.count_nonzero(np.abs(a-b) > 50) >= 22)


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

    @classmethod
    def make(cls, parts, *, folder=False):
        _parts_check(parts)
        badge = parts["difficulty"]
        return cls(
            small(parts["jacket"].crop(INNER), (40, 36)),
            small(badge.crop(RIGHT_LEVEL_BOX).convert("L"), (27, 22)),
            small(badge.crop(RIGHT_SLOT_BOX), (37, 9)),
            small(parts["levels"].convert("L"), (122, 28)),
            tuple(_text_mask(parts[name.removesuffix(".png")].crop(box),
                             (380, 14) if name == "title.png" else (404, 15))
                  for name, box in TITLE_BOXES),
            crop_digest(parts), folder,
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
    sig: Signature | None = None
    slot: int | None = None
    levels: tuple | None = None
    adjacent_below: Signature | None = None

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
    # No blanket margin exclusion: every unexplained pixel is significant.
    return not ink.any()


def _unhighlighted_tabs(image, slot):
    """Use relative evidence from the four strips, not an absolute dark cutoff."""
    if slot is not None:
        return False
    tabs = np.stack([_rgb_region(image, (x, 4, x+62, 16)) for x in TAB_X])
    if int(tabs.max()) > 80 or not all(_plain_background(tab) for tab in tabs):
        return False
    means = tabs.mean(axis=(1, 2))
    # Reject unequal highlights even if PR4 couldn't choose one (including
    # two tied bright tabs). All strips must be comparable in color/energy.
    if np.ptp(means, axis=0).max() > BACKGROUND_RESIDUAL or np.ptp(means.mean(axis=1)) > 8:
        return False
    shaded = tabs - means[:, None, None, :]
    return np.max(np.ptp(shaded, axis=0)) <= BACKGROUND_RESIDUAL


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


def _coherent_badge_background(rgb):
    """Verify broad shading or continuous panel seams, not dim glyphs.

    A folder badge may show a sloped two-tone panel. A seam must cross the
    whole inner panel with consistent slope, at most three contiguous edge
    samples per column. Each adjacent band must be broad and planar. Thin
    strokes, patchy edge fragments and arbitrary decorations cannot be fitted
    as a panel background and therefore remain unknown.
    """
    # The selected-row badge may be brighter than the left empty panels,
    # but must still include a substantial dark background area. A uniform
    # dim-white or bright saturated block is not proof of absent glyphs.
    if int(rgb.max()) > 155 or np.mean(rgb.max(axis=2) <= 80) < .05:
        return False
    if _plain_background(rgb):
        return True
    if not _no_white_ink(rgb):
        return False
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
    for lower, upper in band_bounds:
        mask = (y >= lower) & (y <= upper)
        model = _plane(rgb, mask)
        if model is None:
            return False
        fitted.append(model)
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
            alpha = np.zeros(transition.shape)
            alpha[transition] = t
            for col in range(width):
                profile = alpha[transition[:, col], col]
                if np.any(np.diff(profile) < -.12):
                    return False
    return True


def _blank_badge(image):
    # Inspect the surrounding inner panel as well as both PR4 glyph ROIs:
    # a real broad seam must continue outside a partial/individual number.
    return _coherent_badge_background(_rgb_region(image, (4, 6, 80, 64)))


def _classify(image, calibration, geometry):
    if not _ui_gate(image):
        return Observation("unknown", "selection UI not established", geometry)
    parts = crops(image)
    measured = analyze_images({k+".png": v for k, v in parts.items()}, calibration)
    levels, details = tuple(measured["levels"]), measured["level_details"]
    slot = measured["slot"]
    title = np.asarray(image.crop((151, 916, 529, 942)).convert("L"))
    level = np.asarray(image.crop((581, 977, 635, 1021)).convert("L"))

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
    if ((title > 135).sum() < 10 or np.median(title) > 115
            or (level > 180).sum() < 60 or not _thumbnail_match(image)):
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
    sig = Signature.make(parts)
    if not all(_ink(mask) for mask in sig.titles):
        return Observation("unknown", "title/artist evidence not strong enough", geometry)
    reason = "song" + ("; right badge unverified" if measured["right_check"]["status"] != "match" else "")
    return Observation("song", reason, geometry, parts, sig, idx, levels)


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
        if self.flip_y:
            image = ImageOps.flip(image)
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
            norm = image if box == (0, 0, *image.size) else image.crop(box)
            if angle:
                norm = norm.transpose(TURN[angle])
            if norm.size != SIZE:
                norm = norm.resize(SIZE, Image.Resampling.BILINEAR)
            norm = norm.convert("RGB")
            geometry = (image.size, box, self.flip_y, angle)
            if not _ui_gate(norm):
                continue
            # Do not reinterpret a known selection UI at another rotation
            # merely because a transition temporarily fails the song gate.
            result = _classify(norm, self.calibration, geometry)
            self.last = angle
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


def _ordinary_tree(root):
    def fail(error):
        raise error
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(directory)
        if parent == root:
            if any(not (name.startswith(("chart_", ".pending-")) or
                        name == RECEIVER_LOGS) for name in dirs):
                raise ValueError("choose an individual collection directory, not its parent")
            if RECEIVER_LOGS in files:
                raise ValueError("receiver-logs must be a directory")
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
    if any(p.name.casefold().startswith("round-") or p.name.casefold() == RECEIVER_LOGS
           for p in (root, *root.parents)):
        raise ValueError("collection overlaps reserved review or receiver log directory")
    for parent in (root, *root.parents):
        if any((parent/name).exists() or (parent/name).is_symlink() for name in MARKERS):
            raise ValueError("collection overlaps an existing review or registration")
    return root


class Catalog:
    """Locked collection; commit one directory at a time. No trusted index file.

    Keep only exact decoded crop fingerprints in RAM; verify a matching
    committed record again before skipping. Corrupt/missing rows remain on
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

    def _read_record(self, folder):
        # Never trust coarse_rgb, existing index metadata, or claimed digests.
        # Older captures without meta remain usable PR4 inputs, but missing
        # stability provenance means they cannot justify a duplicate skip.
        if not proposal.safe_path(folder).is_dir():
            raise ValueError("capture not directory")
        raw = proposal.read_bytes(folder/"meta.json", proposal.MAX_JSON_BYTES)
        meta = parse(raw)
        flags = ("transition", "switching", "in_transition", "stable")
        if (not isinstance(meta, dict) or type(meta.get("schema", 1)) is not int
                or meta.get("schema", 1) != 1
                or any(k in meta and type(meta[k]) is not bool for k in flags)
                or any(meta.get(k) for k in flags[:3]) or meta.get("stable") is False):
            raise ValueError("capture metadata invalid or transition")
        if {path.name for path in folder.glob("*.png")} != {k+".png" for k in BOXES}:
            raise ValueError("capture PNG set changed or incomplete")
        payloads = {key: proposal.read_bytes(folder/(key+".png"), proposal.MAX_PNG_BYTES)
                    for key in BOXES}
        digest = capture_digest((k+".png", payloads[k]) for k in sorted(payloads))
        if "png_digest" in meta and meta["png_digest"] != digest:
            raise ValueError("capture PNG digest no longer matches metadata")
        parts = {key: proposal.decode_png(payloads[key], (r-x, b-y))
                 for key, (x, y, r, b) in BOXES.items()}
        if proposal.read_bytes(folder/"meta.json", proposal.MAX_JSON_BYTES) != raw:
            raise ValueError("capture metadata changed during verification")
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

    def duplicate(self, sig):
        self._check()
        for folder in self._index.get(sig.exact_key, ()):
            try:
                parts, _ = self._read_record(folder)
                if crop_digest(parts) == sig.exact_key:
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
            for key, part in parts.items():
                path = stage/(key+".png")
                with path.open("xb") as stream:
                    part.save(stream, format="PNG", compress_level=2)
                    stream.flush()
                    os.fsync(stream.fileno())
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
            staged_parts, _ = self._read_record(stage)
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
