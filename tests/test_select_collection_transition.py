import unittest
from tools.select_collection_transition import View, COMMON, SONG
from tools.select_collection_simulate import frame


class Transition(unittest.TestCase):
    def test_T01_to_T08(self):
        image = frame()
        before = View(image)
        for name, box in {**COMMON, **SONG, "jacket": (110, 258, 430, 544)}.items():
            with self.subTest(name=name):
                changed = image.copy()
                changed.paste("white", box)
                after = View(changed)
                self.assertEqual(before.change(after, True), name)
                self.assertEqual(before.change(after, False), name if name in COMMON else None)
        other = frame(slot=1)
        changed = image.copy()
        changed.paste(other.crop((24, 1044, 512, 1056)), (24, 1044))
        self.assertEqual(before.change(View(changed), False), "slot")
        self.assertIsNone(before.change(View(changed), True))

    def test_T09_and_unrelated_motion(self):
        image = frame()
        changed = image.copy()
        for box in (
            (95, 551, 445, 593),
            (148, 912, 532, 980),
            (648, 1002, 1056, 1044),
            (0, 1200, 1080, 1920),
            (355, 650, 500, 780),
        ):
            changed.paste("white", box)
        changed.paste((8, 8, 8), COMMON["clear_rate"])
        for down in (True, False):
            self.assertIsNone(View(image).change(View(changed), down))
