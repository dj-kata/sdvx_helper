"""Pinned digit contours on synthetic four-slot and three-slot charts."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageFilter

from tests import test_select_collection_continuous_driver as live
from tests.test_select_collection_r30 import Driver
from tools.select_collection_start import InitialSelection, digit_failures, _outline_difference
from tools.select_collection_marquee_diagnostic import _core
from tools.select_propose_image import DIGIT_X


def render(image, slot, bright):
    # Paint only the inner perimeter of generated strokes, no blur or shift.
    x = DIGIT_X[slot] + 24
    box = (x, 1060, x + 54, 1110)
    ink = image.crop(box).convert("L")
    edge = np.asarray(ink) > np.asarray(ink.filter(ImageFilter.MinFilter(3)))
    values = np.array(ink)
    values[edge] = 235 if bright else 226
    image.paste(Image.fromarray(values).convert("RGB"), box)
    return image


class DigitContinuity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.driver = live.ContinuousCollector()
        cls.detector = cls.driver.detector
        cls.base, cls.lit = ([cls.detector.observe(render(live.frame(0, i), i, state))
                              for i in range(4)] for state in (False, True))

    def test_each_selected_digit_has_separate_exact_and_collection_results(self):
        for i, (a, b) in enumerate(zip(self.base, self.lit)):
            self.assertEqual((a.slot, b.slot), (i, i))
            self.assertEqual(a.levels, b.levels)
            data = _core(a, b)
            self.assertFalse(data["digits_exact"])
            self.assertEqual(data["collection_digit_failures"], [])
            self.assertEqual(digit_failures(b, a), [])

    def test_all_slots_including_return_with_independent_scrolling(self):
        original = live.picture
        def picture(song, slot, n, **kwargs):
            return render(original(song, slot, n, **kwargs), slot, n % 2)
        with patch.object(live, "picture", picture):
            result = self.driver.execute("all", 2)
        self.assertEqual(result[:4], (7, 0, ["RIGHT"]*3 + ["LEFT"]*3 + ["DOWN"] +
                                     ["RIGHT"]*2, "count_limit"))

    def test_late_pulse_at_each_pre_send_probe(self):
        for gate in (1, 2, 3):
            def inject(d, ob):
                return self.lit[0] if d.saved == [0] and d.poll_after_save == gate else ob
            run = Driver(self.base, False, inject).run(count=1)
            self.assertEqual((run.saved, run.keys), ([0, 1, 2, 3], ["RIGHT"]*3))

    def test_added_removed_shifted_or_different_digit(self):
        a = live.cap.digit_crop(self.base[0].parts["levels"], "nov", "ones")
        b = live.cap.digit_crop(self.base[0].parts["levels"], "adv", "ones")
        for other in (b, np.roll(a, 1, axis=1), np.maximum(a, np.roll(a, 4, axis=0)),
                      np.minimum(a, np.roll(a, 4, axis=0)), np.zeros_like(a)):
            self.assertIsNotNone(_outline_difference(a, other))

    def test_small_binary_crossing_on_shared_edge(self):
        a = live.cap.digit_crop(self.base[0].parts["levels"], "nov", "ones")
        b = live.cap.digit_crop(self.lit[0].parts["levels"], "nov", "ones")
        y, x = np.argwhere((a > 0) & (a < 1))[0]
        a[y, x], b[y, x] = .48, .52
        self.assertIsNone(_outline_difference(a, b))

    def test_local_defect_with_unchanged_reading_stops_before_key(self):
        image = render(live.frame(0, 0), 0, False)
        x, y = np.argwhere(np.asarray(image.crop((71, 1060, 98, 1110)))[:, :, 0] == 226)[0][::-1]
        image.putpixel((71+int(x), 1060+int(y)), (213,)*3)
        defect = self.detector.observe(image)
        self.assertEqual(defect.levels, self.base[0].levels)
        for gate in (1, 2, 3):
            def inject(d, ob):
                return defect if d.saved and d.poll_after_save == gate else ob
            run = Driver(self.base, False, inject).run(count=1)
            self.assertEqual((run.saved, run.keys), ([0], []))
            self.assertIn("nov.tens: localized", run.reason)

    def test_nonselected_and_blank_fourth_cell_cannot_use_pulse(self):
        for song, slot in ((0, 2), (1, 3)):
            ref = self.detector.observe(live.frame(song, 0))
            changed = render(live.frame(song, 0), slot, False)
            if song:
                changed.putpixel((24 + DIGIT_X[3], 1075), (179,)*3)
            parts = live.cap.crops(changed)
            ob = replace(ref, parts=parts, sig=live.cap.Signature.make(parts))
            self.assertIn("unselected digit", digit_failures(ref, ob)[0])

    def test_pulse_does_not_authorize_alternate_title_or_artist(self):
        first = live.picture(0, 0, 0)
        a = self.detector.observe(render(first, 0, False))
        for key in ("different_title", "different_artist"):
            other = live.picture(0, 0, 1, **{key: True})
            b = self.detector.observe(render(other, 0, True))
            start = InitialSelection(a, live.app.Sample(first, 1, 0, 0.))
            with self.assertRaises(live.Halt):
                start.observe_fresh(b, live.app.Sample(other, 1, 1, .1), .1, log=lambda _: None)
            self.assertIs(start.reference, a)

    def test_single_pixel_title_shift_after_save_blocks_arrow_despite_pulse(self):
        from tests.test_select_collection_r37 import smooth_pane, show
        pane = smooth_pane()
        a, b = [self.detector.observe(render(show(pane, shift), 0, bool(shift))) for shift in (0, 1)]
        self.assertFalse(digit_failures(a, b))
        run = Driver([a] + self.base[1:], False, lambda d, ob: b if d.saved else ob).run(count=1)
        self.assertEqual((run.saved, run.keys), ([0], []))
        self.assertNotEqual(run.reason, "count_limit")

    def test_weak_background_must_be_distributed_and_below_blank_floor(self):
        a = live.cap.digit_crop(self.base[0].parts["levels"], "nov", "ones")
        self.assertIsNone(_outline_difference(a, np.maximum(a, .02)))
        self.assertIsNotNone(_outline_difference(a, np.maximum(a, .10)))
        b = a.copy()
        b[:3, :4] = .02
        self.assertIsNotNone(_outline_difference(a, b))
