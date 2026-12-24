"""Synthetic coverage tests for PR #72. No local calibration or real captures.

Run with the checkout on PYTHONPATH. On 2b8a94d the two partial-coverage
tests fail. Complete coverage, an exact known label, and the bright control pass.
"""
import unittest
from PIL import Image, ImageFilter
from tools.demo_select_propose import difficulty_image
from tools import select_propose_image as vision


def badge(slot, level, ink):
    return difficulty_image(slot, level).point(lambda x: round(x * ink / 255))


def measure(left, right=16, with_sixteen=False, ink=225):
    labels = [("nov", 6), ("adv", 13), ("exh", 15), ("APPEND", 18)]
    if with_sixteen:
        labels.append(("exh", 16))
    refs = {key: [vision._right_feature(badge(*key, ink))] for key in labels}
    return vision.right_measure(badge("exh", right, ink), refs, "exh", left)


class PartialBadgeTest(unittest.TestCase):
    def test_known_level_from_another_slot(self):
        # Evidence for EXH and level 18 comes from different references.
        self.assertEqual(measure(left=18, right=18)["status"], "match")

    def test_complete_coverage(self):
        for ink in (215, 225, 255):
            with self.subTest(ink=ink):
                self.assertEqual(measure(16, with_sixteen=True, ink=ink)["status"], "match")
                self.assertEqual(measure(18, with_sixteen=True, ink=ink)["status"], "conflict")

    def test_bright_control(self):
        self.assertEqual(measure(18, ink=255)["status"], "unverified")

    def test_missing_sixteen_must_not_confirm_eighteen(self):
        for ink in (215, 225):
            with self.subTest(ink=ink):
                d = measure(18, ink=ink)
                self.assertNotEqual(d["status"], "match", d)
                self.assertNotEqual(d["matched_level"], 18, d)

    def test_missing_sixteen_must_not_reject_sixteen(self):
        for ink in (215, 225):
            with self.subTest(ink=ink):
                d = measure(16, ink=ink)
                self.assertNotEqual(d["status"], "conflict", d)
                self.assertNotEqual(d["matched_level"], 18, d)


    def test_raw_limit_alone_fails_on_dim_unregistered_glyphs(self):
        # 211 is just dim enough for raw .010, with a sufficient raw gap.
        d = measure(18, ink=211)
        detail = d["level_details"]
        self.assertLessEqual(detail["mse"], .010)
        self.assertGreaterEqual(detail["margin"], .006)
        self.assertGreater(detail["relative_mse"], .04)
        self.assertEqual(d["status"], "unverified")
        self.assertIsNone(d["matched_level"])
        self.assertTrue(d["visual_review_required"])
        # A different missing label, 8, can be closer to 6 even at low ink.
        for ink in (175, 185, 195, 205):
            refs = {key: [vision._right_feature(badge(*key, ink))]
                    for key in (("nov", 6), ("adv", 13), ("exh", 15), ("APPEND", 18))}
            for left in (6, 8):
                with self.subTest(ink=ink, left=left):
                    d = vision.right_measure(badge("exh", 8, ink), refs, "exh", left)
                    detail = d["level_details"]
                    self.assertEqual(detail["best_label"], 6)
                    self.assertLessEqual(detail["mse"], .010)
                    self.assertGreaterEqual(detail["margin"], .006)
                    self.assertGreater(detail["relative_mse"], .04)
                    self.assertEqual(d["status"], "unverified")
                    self.assertIsNone(d["matched_level"])

    def test_small_and_antialiased_unregistered_glyphs(self):
        # Change only the level crop; slot evidence remains independent.
        box = (15, 6, 67, 49)
        def variant(slot, level, ink, scale, blur):
            im = badge(slot, level, ink)
            part = im.crop(box)
            if scale != 1:
                size = (round(part.width * scale), round(part.height * scale))
                resized = part.resize(size, Image.Resampling.LANCZOS)
                part.paste("black", (0, 0, part.width, part.height))
                part.paste(resized, ((part.width-size[0])//2, (part.height-size[1])//2))
            if blur:
                part = part.filter(ImageFilter.GaussianBlur(blur))
            im.paste(part, box)
            return im
        cases = ((1, .5, 215), (1, 1., 215), (.85, 0, 215), (.65, 0, 215),
                 (.5, 0, 215), (.5, 0, 185))
        for scale, blur, ink in cases:
            with self.subTest(scale=scale, blur=blur, ink=ink):
                labels = (("nov", 6), ("adv", 13), ("exh", 15), ("APPEND", 18))
                refs = {key: [vision._right_feature(variant(*key, ink, scale, blur))]
                        for key in labels}
                source = variant("exh", 8, ink, scale, blur)
                for left in (6, 8):
                    d = vision.right_measure(source, refs, "exh", left)
                    self.assertEqual(d["status"], "unverified", d)
                    self.assertIsNone(d["matched_level"])
                    self.assertEqual(d["matched_slot"], "exh")
                # No special-case level: same transformed glyph is exact
                # when added; if the raw gap is too weak, hold rather than guess.
                refs[("exh", 8)] = [vision._right_feature(source)]
                d = vision.right_measure(source, refs, "exh", 8)
                self.assertIn(d["status"], ("match", "unverified"), d)
                detail = d["level_details"]
                if detail["mean"] < .04:
                    self.assertEqual(d["status"], "unverified")
                    self.assertEqual(detail["reason"], "right_low_signal")
                    self.assertIsNone(detail["best_label"])
                else:
                    self.assertEqual(detail["best_label"], 8)
                    self.assertEqual(detail["relative_mse"], 0)

    def test_extremely_degraded_digits_do_not_supply_evidence(self):
        box = (15, 6, 67, 49)
        def degraded(slot, level, ink):
            im = badge(slot, level, ink)
            part = im.crop(box)
            size = (round(part.width*.65), round(part.height*.65))
            small = part.resize(size, Image.Resampling.LANCZOS)
            part.paste("black", (0, 0, part.width, part.height))
            part.paste(small, ((part.width-size[0])//2, (part.height-size[1])//2))
            im.paste(part.filter(ImageFilter.GaussianBlur(1)), box)
            return im
        # Under white-ink extraction these distinct blurred glyphs collapse
        # to identical features; the mean floor prevents trusting either.
        for ink in (185, 225):
            with self.subTest(ink=ink):
                a, b = degraded("exh", 3, ink), degraded("adv", 8, ink)
                first = vision._right_feature(a)
                second = vision._right_feature(b)
                if ink == 185:
                    self.assertTrue((first[6:49, 15:67] == second[6:49, 15:67]).all())
                refs = {("adv", 8): [second],
                        ("exh", 10): [vision._right_feature(badge("exh", 10, 255))]}
                d = vision.right_measure(a, refs, "exh", 8)
                self.assertEqual(d["level_details"]["reason"], "right_low_signal")
                self.assertEqual(d["level_details"]["label_count"], 1)
                self.assertIsNone(d["matched_level"])
                self.assertNotEqual(d["status"], "match")

    def test_reference_order_and_cross_slot_known_labels(self):
        labels = (("nov", 6), ("adv", 13), ("exh", 15), ("APPEND", 18), ("adv", 16))
        refs = {key: [vision._right_feature(badge(*key, 225))] for key in labels}
        # Known 16 comes from ADV, yet independent EXH slot is recognized.
        im = badge("exh", 16, 225)
        original = vision.right_measure(im, refs, "exh", 16)
        self.assertEqual(original["status"], "match")
        self.assertFalse(original["visual_review_required"])
        reversed_refs = dict(reversed(tuple(refs.items())))
        self.assertEqual(original, vision.right_measure(im, reversed_refs, "exh", 16))
        self.assertEqual(vision.right_measure(im, refs, "exh", 18)["status"], "conflict")
        # An independently verified slot contradicts even when level is missing.
        incomplete = {key: refs[key] for key in labels[:-1]}
        d = vision.right_measure(im, incomplete, "adv", 16)
        self.assertEqual(d["status"], "conflict")
        self.assertIsNone(d["matched_level"])
        self.assertEqual(d["matched_slot"], "exh")

    def test_shifted_known_level_remains_unverified(self):
        labels = (("nov", 6), ("adv", 13), ("exh", 15), ("APPEND", 18), ("exh", 16))
        refs = {key: [vision._right_feature(badge(*key, 255))] for key in labels}
        box = (15, 6, 67, 49)
        original = badge("exh", 16, 255)
        crop = original.crop(box)
        for dx, dy in ((-2, 0), (-1, 0), (1, 0), (2, 0),
                       (0, -2), (0, -1), (0, 1), (0, 2)):
            with self.subTest(dx=dx, dy=dy):
                im = original.copy()
                shifted = Image.new("RGB", crop.size)
                shifted.paste(crop, (dx, dy))
                im.paste(shifted, box)
                d = vision.right_measure(im, refs, "exh", 16)
                self.assertEqual(d["status"], "unverified", d)
                self.assertIsNone(d["matched_level"])
                self.assertEqual(d["matched_slot"], "exh")


if __name__ == "__main__":
    unittest.main(verbosity=2)
