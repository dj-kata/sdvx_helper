"""Manual CaptureOnly image detail checks."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter
def _gradient(a):
    return np.maximum(
        np.max(np.abs(np.diff(a, axis=0, prepend=a[:1])), axis=2),
        np.max(np.abs(np.diff(a, axis=1, prepend=a[:, :1])), axis=2))


def detail_refinement(coarse, detail, *, badge=False):
    """Positive *directional* multiscale evidence of retained image content.

    Require distributed detail gain, conserved low-frequency RGB composition,
    and local support of changed pixels by the original edges. An isolated
    changed pixel, missing/flat patch, unrelated art, or contrast shift is
    not refinement. This is deliberately not a blanket sharpness cutoff.
    """
    if (coarse is None or detail is None or coarse.size != detail.size
            or coarse.mode != "RGB" or detail.mode != "RGB"):
        return False
    if coarse.tobytes() == detail.tobytes():
        return False
    a, b = (np.asarray(im, dtype=np.float32) for im in (coarse, detail))
    delta = np.abs(a-b)
    raw = float(delta.mean())
    changed = np.max(delta, axis=2)
    if (raw < (.4 if badge else 3.)
            or np.mean(changed > 2) < (.05 if badge else .15)
            or min(float(a.std()), float(b.std())) < 12):
        return False
    if not ((b-a).max() > 8 and (a-b).max() > 8):
        return False  # not a uniform exposure change
    n = 8 if badge else 16
    low_a, low_b = (np.asarray(im.resize((n,n), Image.Resampling.BOX),dtype=np.float32)
                    for im in (coarse,detail))
    low = np.abs(low_a-low_b)
    if (low.mean() > (max(.6,raw*.5) if badge else max(1.,raw*.30))
            or np.quantile(low,.95) > (4 if badge else 8)
            or low.max() > (9 if badge else 18)):
        return False
    ga, gb = _gradient(a), _gradient(b)
    if ga.mean() >= gb.mean() * (.985 if badge else .90):
        return False
    # New edges must be explained by nearby edges in the coarse image;
    # do not treat arbitrary added noise or a new glyph/blank area as detail.
    nearby = np.asarray(Image.fromarray(np.clip(ga,0,255).astype(np.uint8))
                        .filter(ImageFilter.MaxFilter(9)))
    total = float(changed.sum())
    if (float(changed[nearby > 6].sum()) < .95*total
            or float(gb[nearby < 3].sum()) > .01*float(gb.sum())):
        return False
    if not badge:
        tiles = []
        for ax, bx in zip(np.array_split(ga,4,axis=0),np.array_split(gb,4,axis=0)):
            for x, y in zip(np.array_split(ax,4,axis=1),np.array_split(bx,4,axis=1)):
                if y.mean() >= 3:
                    tiles.append(x.mean() < y.mean()*.95)
        if len(tiles) < 4 or sum(tiles) < len(tiles)*.65:
            return False
    return True
