"""Generated panel-background and boundary regressions, never real input."""
from contextlib import redirect_stdout
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageDraw
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, run_images
from tools.select_collection_route import Route, Walk
from tools.select_collection_simulate import frame, traversal


def quiet(_):
    pass


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.base)
        self.cal = cap.load_calibration(self.base/"calibration.json")
        self.det = cap.Detector(self.cal)

    def test_three_chart_song_all_slots_and_manual_capture(self):
        for shaded in (False, True):
            for pack in (False, True):
                for slot in range(3):
                    with self.subTest(shaded=shaded, pack=pack, slot=slot):
                        ob = self.det.observe(frame(1, slot, pack=pack, shaded=shaded))
                        self.assertEqual((ob.kind, ob.slot, ob.levels),
                                         ("song", slot, (3, 8, 14, None)), ob.reason)
        curved = frame(1, 0)
        for dx in range(54):
            v = 22+round(40*(1-((dx-26.5)/26.5)**2))
            curved.paste((v, v, v), (415+dx, 1060, 416+dx, 1110))
        self.assertEqual(self.det.observe(curved).kind, "song")
        img = self.base/"manual.png"
        frame(1, 2, shaded=True).save(img)
        with cap.Catalog(self.base/"captures") as catalog, redirect_stdout(io.StringIO()):
            recorder = Recorder(catalog, "manual", "image", log=quiet)
            self.assertEqual(run_images(img, self.det, recorder, once=True), 0)
            self.assertEqual(len(catalog.paths), 1)
            self.assertEqual(catalog.progress["last_confirmed"]["levels"], [3, 8, 14, None])

    def test_partial_digit_is_not_hidden_in_edge_or_gradient(self):
        for pack in (False, True):
            for rectangle in ((438, 1064, 442, 1103),  # interior stroke
                              (415, 1071, 417, 1092),  # inset edge stroke
                              (414+4, 1075, 414+5, 1076),  # isolated edge pixels
                              (424, 1060, 428, 1109)):  # full-height thin stripe
                with self.subTest(pack=pack, rectangle=rectangle):
                    image = frame(1, 0, pack=pack, shaded=True)
                    image.paste((76, 76, 76), rectangle)
                    self.assertEqual(self.det.observe(image).kind, "unknown")
        image = frame(1, 0, shaded=True)
        # Full-height low-contrast blurred stripe: each neighboring step
        # is at most 6, but overall contrast 18 is a local stroke, not shade.
        for x, delta in zip(range(438, 443), (6, 12, 18, 12, 6)):
            for y in range(1060, 1110):
                image.putpixel((x, y), tuple(value+delta for value in image.getpixel((x, y))))
        self.assertEqual(self.det.observe(image).kind, "unknown")

    def test_bright_blank_looking_cell_rejected_without_threshold_raise(self):
        for value in ((115, 115, 115), (125, 0, 0), (20, 120, 20)):
            image = frame(1, 0, shaded=True)
            image.paste(value, (415, 1060, 469, 1110))
            self.assertEqual(self.det.observe(image).kind, "unknown")

    def test_rotated_scaled_shaded_folder_background(self):
        for pack in (False, True):
            original = frame(2, folder=True, pack=pack, shaded=True)
            for image in (original,
                          original.transpose(Image.Transpose.ROTATE_90)
                                  .resize((2048, 1152), Image.Resampling.BILINEAR)):
                with self.subTest(pack=pack, dimensions=image.size):
                    ob = self.det.observe(image)
                    self.assertEqual(ob.kind, "folder", ob.reason)
                    self.assertIsNone(ob.slot)
        # The old (flat) fixtures continue to pass as well.
        self.assertEqual(self.det.observe(frame(2, folder=True)).kind, "folder")

    def test_badge_dim_strokes_thin_band_and_false_bright_panels(self):
        for pack in (False, True):
            for box, color in (((592, 982, 597, 1013), (128, 128, 128)),
                               ((580, 1027, 585, 1034), (150, 150, 150)),
                               ((568, 993, 644, 996), (91, 91, 91)),
                               # Uniform bright gray and bright colored fields
                               # have no verified dark background content.
                               (cap.BOXES["difficulty"], (150, 150, 150)),
                               (cap.BOXES["difficulty"], (145, 25, 20))):
                with self.subTest(pack=pack, box=box, color=color):
                    image = frame(2, folder=True, pack=pack, shaded=True)
                    image.paste(color, box)
                    self.assertEqual(self.det.observe(image).kind, "unknown")

    def test_tabs_left_shading_and_missing_calibration_do_not_hide_uncertainty(self):
        image = frame(2, folder=True, shaded=True)
        for box in ((150, 922, 155, 937), (166, 953, 168, 966),
                    (24+cap.TAB_X[0], 1044, 24+cap.TAB_X[0]+62, 1056)):
            changed = image.copy()
            changed.paste((78, 78, 78), box)
            self.assertEqual(self.det.observe(changed).kind, "unknown")
        tied = image.copy()
        for x in cap.TAB_X[:2]:
            tied.paste((78, 78, 78), (24+x, 1044, 24+x+62, 1056))
        self.assertEqual(self.det.observe(tied).kind, "unknown")
        bright = image.copy()
        for x in cap.TAB_X:
            bright.paste((100, 100, 100), (24+x, 1044, 24+x+62, 1056))
        self.assertEqual(self.det.observe(bright).kind, "unknown")
        self.assertEqual(cap.Detector({**self.cal, "digits": {}}).observe(image).kind,
                         "unknown")
        # Replacing all image/UI evidence by a dark uniform screenshot is
        # not a folder, even though all glyph regions would look dark.
        self.assertEqual(self.det.observe(Image.new("RGB", cap.SIZE)).kind, "unknown")

    def test_shaded_all_and_pack_count_and_boundary_first_save_and_repeat(self):
        for pack in (False, True):
            with self.subTest(pack=pack):
                root = self.base/("pack" if pack else "all")
                with cap.Catalog(root) as cat:
                    walk, keys = traversal(self.det, cat, "all", 2, pack=pack,
                                           shaded=True, log=quiet)
                    self.assertEqual((walk.reason, walk.saved, len(keys)),
                                     ("count_limit", 7, 9))
                    self.assertEqual(keys[-2:], ["RIGHT", "RIGHT"])
                with cap.Catalog(root) as cat:
                    walk, keys = traversal(self.det, cat, "all", 3, pack=pack,
                                           shaded=True, log=quiet)
                    self.assertEqual((walk.reason, walk.saved, walk.duplicates, len(keys)),
                                     ("folder_boundary", 0, 7, 12))
                    self.assertEqual(keys[-3:], ["LEFT", "LEFT", "DOWN"])
                fresh = self.base/("pack-fresh" if pack else "all-fresh")
                with cap.Catalog(fresh) as cat:
                    walk, keys = traversal(self.det, cat, "all", 3, pack=pack,
                                           shaded=True, log=quiet)
                    self.assertEqual((walk.reason, walk.saved, len(cat.paths), len(keys)),
                                     ("folder_boundary", 7, 7, 12))

    def test_shaded_down_count_and_folder_no_extra_key(self):
        for pack in (False, True):
            for count in (1, 2, 3):
                with self.subTest(pack=pack, count=count):
                    with cap.Catalog(self.base/f"down-{pack}-{count}") as cat:
                        walk, keys = traversal(self.det, cat, "down", count, pack=pack,
                                               shaded=True, log=quiet)
                        self.assertEqual(keys, ["DOWN"]*min(count-1, 2))
                        self.assertEqual((walk.saved, len(cat.paths)), (min(count,2),)*2)
                        self.assertEqual(walk.reason, "folder_boundary" if count==3 else "count_limit")

    def test_transient_non_song_candidate_does_not_stop_as_boundary(self):
        song = self.det.observe(frame())
        folder = self.det.observe(frame(2, folder=True, shaded=True))
        next_song = self.det.observe(frame(1, 0, shaded=True))
        now = 0.
        keys = []
        walk = Walk(Route("down", 2), now, clock=lambda: now, log=quiet)
        after_down = 0
        for seq in range(1, 40):
            now = seq*.16
            if keys:
                after_down += 1
                ob = folder if after_down <= 2 else next_song
            else:
                ob = song
            walk.frame(ob, generation=1, sequence=seq, timestamp=now,
                       save=lambda _: "saved", tap=keys.append)
            if walk.done:
                break
        self.assertEqual((walk.reason, walk.saved, keys), ("count_limit", 2, ["DOWN"]))
