"""Synthetic R12 partial right-level calibration comparison, not real accuracy.

Run from the repository: python -m tools.benchmark_select_right_badge
Only synthetic generated badges enter this test; no captures or calibration
files are read. Each comparison uses exactly the same candidate labels.
"""
from collections import Counter
import json
import random

import numpy as np
from PIL import Image, ImageFilter

from tools.demo_select_propose import difficulty_image
from tools import select_propose_image as vision

SEED = 72912
INK = (175, 185, 205, 211, 215, 225, 255)
TRANSFORMS = ((1, 0), (1, .5), (1, 1), (.85, 0), (.65, 0), (.5, 0), (.65, 1))


def feature(level, ink, scale, blur):
    im = difficulty_image("exh", level).point(lambda x: round(x * ink / 255))
    box = (15, 6, 67, 49)
    crop = im.crop(box)
    if scale != 1:
        size = (round(crop.width * scale), round(crop.height * scale))
        resized = crop.resize(size, Image.Resampling.LANCZOS)
        crop = Image.new("RGB", crop.size)
        crop.paste(resized, ((crop.width-size[0])//2, (crop.height-size[1])//2))
    if blur:
        crop = crop.filter(ImageFilter.GaussianBlur(blur))
    im.paste(crop, box)
    return vision._right_feature(im)


def raw_rank(source, samples, labels):
    """Replicate the R10 level-only validity and whole-ROI absolute ranking."""
    a = vision._right_region(source, vision.RIGHT_LEVEL_BOX)
    if not vision._right_region_valid(a, min_mean=.008):
        return []
    ranked = []
    for level in labels:
        b = vision._right_region(samples[level], vision.RIGHT_LEVEL_BOX)
        if vision._right_region_valid(b, min_mean=.008):
            ranked.append((float(np.mean((a-b)**2, dtype=np.float64)), level))
    return sorted(ranked)


def compare():
    rng = random.Random(SEED)
    modes = ("r10_raw015", "raw010_only", "r12")
    counts = {mode: {kind: Counter(correct=0, held=0, wrong=0)
                     for kind in ("known", "withheld")} for mode in modes}
    for ink in INK:
        for scale, blur in TRANSFORMS:
            samples = {level: feature(level, ink, scale, blur) for level in range(1, 21)}
            for truth, source in samples.items():
                for _ in range(3):
                    other = rng.sample([level for level in samples if level != truth], 4)
                    for include in (False, True):
                        labels = other + [truth] if include else other
                        kind = "known" if include else "withheld"
                        ranked = raw_rank(source, samples, labels)
                        for mode, cap in (("r10_raw015", .015), ("raw010_only", .010)):
                            choice = (ranked[0][1] if len(ranked) >= 2 and ranked[0][0] <= cap
                                      and ranked[1][0]-ranked[0][0] >= .006 else None)
                            counts[mode][kind]["held" if choice is None else
                                               "correct" if choice == truth else "wrong"] += 1
                        details = vision._right_component(
                            source, {("exh", level): [samples[level]] for level in labels},
                            vision.RIGHT_LEVEL_BOX, 1)
                        choice = details["value"]
                        counts["r12"][kind]["held" if choice is None else
                                           "correct" if choice == truth else "wrong"] += 1
    return {"seed": SEED, "ink": INK, "scale_blur": TRANSFORMS,
            "synthetic_only": True, "counts": counts}


if __name__ == "__main__":
    print(json.dumps(compare(), sort_keys=True))
