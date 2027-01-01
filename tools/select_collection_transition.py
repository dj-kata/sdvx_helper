"""Key-specific changes on normalized 1080x1920 selection frames."""

from functools import cached_property

import imagehash
import numpy as np

from tools import select_collection_capture as cap
from tools.select_propose_image import DIGIT_X, DIGIT_WIDTH, tab_measure

# Provisional thresholds. Compare strong local changes, so a changed final
# digit isn't diluted across the whole score. Ignore small compression noise.
PIXEL_DELTA = 48
MIN_PIXELS = 16
HASH_DISTANCE = 6
COMMON = {
    "clear_rate": (98, 764, 139, 778),
    "best_score": (16, 821, 310, 865),
    "ex_score": (132, 877, 192, 895),
    "lamp": (346, 842, 398, 889),
}
SONG = {
    "bpm": (44, 959, 102, 985),
    **{f"level{i}": (24 + x, 1060, 24 + x + 2 * DIGIT_WIDTH, 1110) for i, x in enumerate(DIGIT_X)},
}


def thumbnail(image, rows_up=0):
    y = 884 - 174 * rows_up
    # Stay above the translucent level, BEST and cursor overlays.
    return imagehash.average_hash(image.crop((578, y, 724, y + 80)))


def movement(before, after):
    old = thumbnail(before)
    one, two = (old - thumbnail(after, n) < HASH_DISTANCE for n in (1, 2))
    if one == two:
        return "unknown"
    return "single" if one else "possible_double"


class View:
    def __init__(self, image):
        self.image = image
        self.panel = image.crop(cap.BOXES["levels"])
        name = tab_measure(self.panel)[0]
        self.slot = cap.SLOTS.index(name) if name in cap.SLOTS else None
        self.regions = {}

    @cached_property
    def jacket(self):
        return imagehash.average_hash(self.image.crop(cap.BOXES["jacket"]).crop(cap.INNER))

    def pixels(self, name, box):
        if name not in self.regions:
            self.regions[name] = np.asarray(self.image.crop(box), dtype=np.int16)
        return self.regions[name]

    def change(self, after, down, *, jacket_distance=None):
        if down:
            if jacket_distance is None:
                jacket_distance = self.jacket - after.jacket
            if jacket_distance >= HASH_DISTANCE:
                return "jacket"
        if not down and after.slot is not None and self.slot != after.slot:
            return "slot"
        for regions in (COMMON, SONG) if down else (COMMON,):
            for name, box in regions.items():
                delta = np.abs(self.pixels(name, box) - after.pixels(name, box))
                if np.count_nonzero(np.any(delta >= PIXEL_DELTA, axis=2)) >= MIN_PIXELS:
                    return name
        return None
