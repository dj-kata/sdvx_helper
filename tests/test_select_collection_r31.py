"""Synthetic checks for authorization with an unchanged center and raw text."""
from dataclasses import replace
from pathlib import Path
import unittest

from PIL import Image, ImageDraw

from tools.select_collection_capture import (
    BOXES, Observation, Signature, _recapture_same, crop_digest,
)
from tools.select_collection_variants import VariantPolicy, _Reference


def clipped_observation():
    parts = {name: Image.new("RGB", (right-x, bottom-y), (27, 25, 31))
             for name, (x, y, right, bottom) in BOXES.items()}
    # Distinctive textured center and a strip near the bottom, including
    # the region where a score/BEST annotation can overlap artwork.
    jacket = ImageDraw.Draw(parts["jacket"])
    jacket.rectangle((54, 48, 230, 246), fill=(169, 193, 231))
    jacket.rectangle((145, 322, 303, 351), fill=(75, 99, 140))

    for name in ("title", "title_right"):
        text = ImageDraw.Draw(parts[name])
        # Repeated strokes extend to the right boundary and are clipped.
        for x in range(9, parts[name].width, 17):
            text.rectangle((x, 8, x+4, 24), fill=(238, 238, 238))
        text.rectangle((parts[name].width-3, 8, parts[name].width-1, 24),
                       fill=(238, 238, 238))
    ImageDraw.Draw(parts["title"]).rectangle((31, 42, 130, 52), fill="white")
    ImageDraw.Draw(parts["levels"]).rectangle((402, 40, 407, 56), fill="white")
    ImageDraw.Draw(parts["difficulty"]).rectangle((10, 18, 30, 29), fill="white")

    geom = ((1080, 1920), (0, 0, 1080, 1920), False, 0)
    return Observation("song", "", geom, parts, Signature.make(parts), 3,
                       (4, 7, 11, 16))


def change(ob, name, box, fill):
    parts = {**ob.parts, name: ob.parts[name].copy()}
    ImageDraw.Draw(parts[name]).rectangle(box, fill=fill)
    return replace(ob, parts=parts, sig=Signature.make(parts))


def approved(ob):
    ref = _Reference(crop_digest(ob.parts), ob.geometry, ob.levels, ob.parts)
    return VariantPolicy(Path("/isolated"), (ref, ref, ref))


class OuterOnlyTests(unittest.TestCase):
    def setUp(self):
        self.ob = clipped_observation()
        self.policy = approved(self.ob)

    def test_clipped_text_approved_if_only_outer_jacket_changed(self):
        for box, color in (((0, 0, 0, 0), (27, 25, 32)),
                           ((364, 31, 380, 354), "blue"),
                           ((200, 375, 300, 383), (128, 53, 16))):
            with self.subTest(box=box):
                candidate = change(self.ob, "jacket", box, color)
                self.assertNotEqual(candidate.sig.exact_key, self.ob.sig.exact_key)
                self.assertTrue(self.policy.establishes(candidate))
                # The independent duplicate/recapture rule must still reject
                # incomplete text. Local approval cannot relax R28.
                self.assertFalse(_recapture_same(candidate.parts, self.ob.parts))

    def test_center_best_or_raw_crop_change_rejected_even_with_outer_change(self):
        border = change(self.ob, "jacket", (0, 0, 5, 5), "green")
        changes = (
            ("jacket", (20, 20, 20, 20), "white"),  # exact protected border
            ("jacket", (180, 165, 190, 205), "red"),
            ("jacket", (145, 325, 303, 350), "red"),  # BEST region
            ("title", (30, 47, 30, 47), "red"),  # artist
            ("title", (0, 0, 0, 0), "red"),
            ("title_right", (0, 0, 0, 0), "blue"),
            ("levels", (0, 0, 0, 0), "blue"),
            ("difficulty", (0, 0, 0, 0), "blue"),
        )
        for name, box, color in changes:
            with self.subTest(name=name, box=box):
                self.assertFalse(self.policy.establishes(change(border, name, box, color)))

    def test_moved_or_stale_data_and_incorrect_metadata_are_not_authorized(self):
        candidate = change(self.ob, "jacket", (0, 0, 5, 5), "green")
        shifted = Image.new("RGB", candidate.parts["title_right"].size, (27, 25, 31))
        shifted.paste(candidate.parts["title_right"], (7, 0))
        parts = {**candidate.parts, "title_right": shifted}
        for ob in (replace(candidate, parts=parts, sig=Signature.make(parts)),
                   replace(candidate, sig=self.ob.sig),
                   replace(candidate, geometry=(0,)),
                   replace(candidate, slot=1),
                   replace(candidate, levels=(4, 7, 11, 15))):
            self.assertFalse(self.policy.establishes(ob))

    def test_flat_or_mutated_reference_does_not_authorize_nonexact(self):
        flat = change(self.ob, "jacket", (20, 20, 363, 363), (27, 25, 31))
        policy = approved(flat)
        self.assertFalse(policy.establishes(change(flat, "jacket", (0, 0, 5, 5), "green")))

        candidate = change(self.ob, "jacket", (0, 0, 5, 5), "green")
        self.ob.parts["jacket"].putpixel((1, 1), (220, 220, 220))
        self.assertFalse(self.policy.establishes(candidate))


if __name__ == "__main__":
    unittest.main()
