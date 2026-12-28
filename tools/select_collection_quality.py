"""Operation-local artwork refinement evidence, not a general image matcher.

A low-frequency match alone (or a perceptual hash) does not establish a
destination. This module only corroborates a directional detail change;
route, text, digit, list and freshness gates remain independent.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter
from tools import select_collection_capture as cap


def center(ob):
    try:
        return ob.parts["jacket"].crop(cap._RECAPTURE_CENTER)
    except (TypeError, KeyError, AttributeError):
        return None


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


def same_quality_pixels(reference, current):
    """Artwork and badge unchanged; level/title checks remain separate."""
    a,b = center(reference),center(current)
    if a is None or b is None:
        return False
    return (a.size == b.size and a.tobytes() == b.tobytes()
            and reference.parts["difficulty"].tobytes() == current.parts["difficulty"].tobytes())


def refinement_proven(reference, current, source_center, rows, *, fading_slot=None, checks=None):
    """Only admit one independently corroborated refinement of this slot.

    The existing stationary comparator checks every other constraint,
    including text/level/row evidence. Only the two measured artwork/badge
    changes can be explained by this separate quality proof.
    """
    from tools.select_collection_start import stationary_arrival_failure
    if checks is None:
        checks = {}
    failure = stationary_arrival_failure(reference,current,rows,validated_reference=True,
                                         fading_slot=fading_slot)
    permitted = {"jacket center/BEST image changed","difficulty badge image changed"}
    checks["stationary_support"] = bool(failure and set(failure.split("; ")) <= permitted)
    checks["stationary_failure"] = failure
    checks["directional_detail"] = checks["source_restored"] = checks["badge_same"] = checks["badge_refined"] = None
    if not checks["stationary_support"]:
        return False
    a,b = center(reference),center(current)
    checks["directional_detail"] = detail_refinement(a,b)
    if not checks["directional_detail"]:
        return False
    source_restored = (source_center is not None and b.size == source_center.size
                       and b.tobytes() == source_center.tobytes())
    old_badge,new_badge = reference.parts["difficulty"],current.parts["difficulty"]
    badge_same = old_badge.tobytes() == new_badge.tobytes()
    # Exact return to the already-validated source artwork provides an
    # additional known image. Otherwise independently corroborate the badge
    # refinement too. Different genuine detailed difficulty art is allowed.
    checks["source_restored"], checks["badge_same"] = source_restored, badge_same
    if badge_same and source_restored:
        return True
    checks["badge_refined"] = detail_refinement(old_badge,new_badge,badge=True)
    return checks["badge_refined"]
