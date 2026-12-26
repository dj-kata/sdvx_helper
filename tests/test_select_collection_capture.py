"""Generated images, no game, Qt, network or live collection."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap


def frame(seed=1, slot=0, levels=demo.LEVELS, *, title_seed=27, folder=False):
    im = Image.new("RGB", cap.SIZE)
    im.paste(demo.jacket(seed), cap.BOXES["jacket"][:2])
    if not folder:
        im.paste(demo.levels_image(levels, demo.SLOTS[slot]), cap.BOXES["levels"][:2])
        im.paste(demo.difficulty_image(demo.SLOTS[slot], levels[slot]),
                 cap.BOXES["difficulty"][:2])
    title, right = demo.title_images(title_seed)
    # Fixed synthetic strokes restricted to left portions; they are not
    # full-width scrolling titles.
    title.paste((0, 0, 0), (175, 0, title.width, title.height))
    right.paste((0, 0, 0), (190, 0, right.width, right.height))
    if not folder:
        im.paste(title, cap.BOXES["title"][:2])
    im.paste(right, cap.BOXES["title_right"][:2])
    for b in ((568, 867, 1050, 874), (568, 1046, 1050, 1053), (536, 893, 542, 1024),
              (105, 235, 436, 239), (88, 251, 92, 555), (449, 251, 453, 555)):
        im.paste("white", b)
    im.paste(im.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))
    return im


class DetectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            demo.calibration(base)
            cls.cal = cap.load_calibration(base/"calibration.json")

    def setUp(self):
        self.det = cap.Detector(self.cal)

    def test_song_geometry_crops_and_best(self):
        src = frame()
        ImageDraw.Draw(src).rectangle((88, 558, 453, 604), fill="#e6a83c")
        ob = self.det.observe(src)
        self.assertEqual(ob.kind, "song", ob.reason)
        self.assertEqual(ob.slot, 0)
        self.assertEqual(ob.levels, demo.LEVELS)
        for key, box in cap.BOXES.items():
            self.assertEqual(ob.parts[key].tobytes(), src.crop(box).tobytes())
        self.assertEqual(ob.geometry[-1], 0)

    def test_rotated_and_centered(self):
        src = frame()
        for angle, transform in cap.TURN.items():
            with self.subTest(angle=angle):
                ob = self.det.observe(src.transpose(transform) if transform else src)
                self.assertEqual(ob.kind, "song", ob.reason)
                self.assertEqual(ob.geometry[-1], -angle % 360)
        # Preserve original pixels through a letterbox crop at native size.
        wide = Image.new("RGB", (1600, 1920))
        wide.paste(src, (260, 0))
        ob = self.det.observe(wide)
        self.assertEqual(ob.kind, "song", ob.reason)
        self.assertEqual(ob.geometry[1], (260, 0, 1340, 1920))
        scaled = self.det.observe(src.resize((2160, 3840)))
        self.assertEqual(scaled.kind, "song", scaled.reason)
        self.assertEqual((scaled.slot, scaled.levels), (0, demo.LEVELS))
        self.assertEqual(scaled.parts["jacket"].size, (384, 384))
        # A downscaled-and-reexpanded font may no longer match the original
        # calibration. Never relax PR4 thresholds or call this a folder.
        self.assertNotEqual(self.det.observe(src.resize((540, 960))).kind, "folder")

    def test_explicit_folder_candidate(self):
        ob = self.det.observe(frame(folder=True))
        self.assertEqual(ob.kind, "folder", ob.reason)
        self.assertIsNone(ob.slot)
        self.assertTrue(ob.sig.folder)
        self.assertTrue(ob.stable_with(self.det.observe(frame(folder=True))))

    def test_low_signal_ambiguous_and_missing_calibration_not_folder(self):
        src = frame(folder=True)
        for box in ((72, 1065, 80, 1102), (581, 983, 585, 1013), (151, 916, 160, 932)):
            for ink in (35, 100):
                broken = src.copy()
                broken.paste((ink, ink, ink), box)
                self.assertEqual(self.det.observe(broken).kind, "unknown")
        badcal = {**self.cal, "digits": {}}
        self.assertEqual(cap.Detector(badcal).observe(src).kind, "unknown")

    def test_unknown_frames_and_thumbnail_mismatch(self):
        for color in ("black", "white"):
            self.assertEqual(self.det.observe(Image.new("RGB", cap.SIZE, color)).kind, "unknown")
        src = frame()
        src.paste("black", (578, 884, 724, 972))
        self.assertEqual(self.det.observe(src).kind, "unknown")

    def test_3slot_and_partial_fourth(self):
        src = frame(levels=(3, 8, 14, None))
        ob = self.det.observe(src)
        self.assertEqual(ob.kind, "song", ob.reason)
        self.assertEqual(ob.levels, (3, 8, 14, None))
        src.paste("white", (415, 1064, 417, 1100))
        self.assertNotEqual(self.det.observe(src).kind, "folder")
        self.assertEqual(self.det.observe(src).kind, "unknown")

    def test_difficulty_art_and_both_titles(self):
        a = self.det.observe(frame())
        b = self.det.observe(frame(seed=2, slot=1))
        self.assertTrue(a.sig.same_song(b.sig))
        self.assertFalse(a.sig.same(b.sig))
        c = self.det.observe(frame(title_seed=91))
        self.assertFalse(a.sig.same_song(c.sig))
        self.assertTrue(a.sig.different_song(c.sig))
        # Change only one pane: cannot assert a distinct song or same song.
        one = frame()
        one.paste(frame(title_seed=91).crop(cap.BOXES["title_right"]),
                  cap.BOXES["title_right"][:2])
        d = self.det.observe(one)
        self.assertFalse(a.sig.same_song(d.sig))
        self.assertFalse(a.sig.different_song(d.sig))

    def test_scrolling_title_stability_but_not_duplicate_key(self):
        import random
        strip = Image.new("RGB", (700, 26))
        pen = ImageDraw.Draw(strip)
        rng = random.Random(44)
        # Dense moving synthetic strokes, no font/game/image dependency.
        for x in range(0, 698, 6):
            top = rng.randrange(0, 8)
            bottom = rng.randrange(17, 26)
            pen.rectangle((x, top, x+2, bottom), fill="white")
        observations = []
        stable = cap.Stable(seconds=.6)
        for i in range(8):
            im = frame()
            dx = 3*i
            for name, width in (("title", 380), ("title_right", 404)):
                x, y, _, _ = cap.BOXES[name]
                im.paste(strip.crop((dx, 0, dx+width, 26)),
                         (x+2, y+(3 if name == "title" else 5)))
            ob = self.det.observe(im)
            self.assertEqual(ob.kind, "song", ob.reason)
            observations.append(ob)
            emitted = stable.push(ob, generation=1, sequence=i, at=i*.101)
            self.assertEqual(emitted, i >= 6)
        self.assertTrue(observations[0].sig.same_song(observations[6].sig))
        self.assertNotEqual(observations[0].sig.exact_key, observations[6].sig.exact_key)
        # A scrolling title cannot be used as positive proof of next-song
        # identity; require human confirmation if its change is ambiguous.
        self.assertFalse(observations[0].sig.different_song(observations[6].sig))

    def test_flat_no_image_can_be_collected_without_hash_registration(self):
        im = frame()
        im.paste((35, 35, 35), (78, 225, 462, 609))
        for b in ((105, 235, 436, 239), (88, 251, 92, 555), (449, 251, 453, 555)):
            im.paste("white", b)
        im.paste(im.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))
        ob = self.det.observe(im)
        self.assertEqual(ob.kind, "song", ob.reason)
        self.assertIsNotNone(ob.sig)

    def test_generation_cache_geometry_and_folder_stability(self):
        a = self.det.observe(frame(folder=True))
        stable = cap.Stable(seconds=.6)
        for _ in range(12):
            self.assertFalse(stable.push(a, generation=1, sequence=1, at=0.))
        self.assertEqual(stable.count, 1)
        stable.reset()
        self.assertFalse(stable.push(a, generation=1, sequence=1, at=0.))
        for i, t in enumerate((.1, .3, .5), 2):
            self.assertFalse(stable.push(a, generation=1, sequence=i, at=t))
        self.assertFalse(stable.push(a, generation=2, sequence=1, at=.6))
        for i, t in enumerate((.8, 1., 1.21), 2):
            self.assertEqual(stable.push(a, generation=2, sequence=i, at=t), i == 4)
        changed = self.det.observe(frame(folder=True).transpose(Image.Transpose.ROTATE_180))
        self.assertFalse(stable.push(changed, generation=2, sequence=5, at=1.3))
        self.assertEqual(stable.count, 1)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.base = Path(self.tmp)
        self.root = self.base/"collection"
        self.parts = cap.crops(frame())
        self.sig = cap.Signature.make(self.parts)

    def test_save_exact_duplicate_restart_and_force(self):
        with cap.Catalog(self.root) as c:
            path = c.save(self.parts, self.sig, {}, slot=0, levels=demo.LEVELS)
            self.assertEqual(c.duplicate(self.sig), path)
            c.record_progress(reason="stop", slot=0)
            for key, expected in self.parts.items():
                self.assertEqual(cap.read_parts(path)[key].tobytes(), expected.tobytes())
            variant = {**self.parts, "jacket": self.parts["jacket"].copy()}
            variant["jacket"].paste("red", (0, 333, 350, 384))
            self.assertIsNone(c.duplicate(cap.Signature.make(variant)))
            forced = c.save(self.parts, self.sig, {}, force=True)
            self.assertNotEqual(path, forced)
        with cap.Catalog(self.root) as c:
            self.assertEqual(len(c.paths), 2)
            self.assertEqual(c.duplicate(self.sig), path)
            self.assertEqual(c.progress["reason"], "stop")

    def test_corrupt_chart_live_change_never_skips(self):
        with cap.Catalog(self.root) as c:
            path = c.save(self.parts, self.sig, {})
            (path/"title.png").unlink()
            self.assertIsNone(c.duplicate(self.sig))
            new = c.save(self.parts, self.sig, {})
            self.assertNotEqual(path, new)
        with cap.Catalog(self.root) as c:
            self.assertEqual(c.paths, [new])
            self.assertTrue(c.issues)
            self.assertEqual(c.duplicate(self.sig), new)

    def test_metadata_index_corruption_no_false_skip(self):
        with cap.Catalog(self.root) as c:
            path = c.save(self.parts, self.sig, {})
        (path/"meta.json").write_text('{"transition":true}', encoding="utf8")
        (self.root/cap.PROGRESS).write_text("not JSON", encoding="utf8")
        with cap.Catalog(self.root) as c:
            self.assertIsNone(c.duplicate(self.sig))
            self.assertTrue(c.issues)

    def test_exact_png_replacement_does_not_inherit_stability(self):
        with cap.Catalog(self.root) as c:
            path = c.save(self.parts, self.sig, {"method": "spout", "stable_frames": 4})
            # An image encoding change has the same decoded RGB key but a
            # different PR1 digest. It must not silently retain old metadata.
            self.parts["title"].save(path/"title.png", compress_level=0)
            self.assertIsNone(c.duplicate(self.sig))
        with cap.Catalog(self.root) as c:
            self.assertIsNone(c.duplicate(self.sig))
            self.assertTrue(c.issues)

    def test_still_metadata_and_crash_after_save(self):
        with cap.Catalog(self.root) as c:
            path = c.save(self.parts, self.sig, {"method": "image", "stable_frames": 1},
                          slot=0, levels=demo.LEVELS)
            meta = json.loads((path/"meta.json").read_text("utf8"))
            self.assertNotIn("stable", meta)
            self.assertEqual(meta["stability"], "unverified_still")
        # A crash after committing images, but before recording progress,
        # still leaves a verified last capture/slot hint on reopening.
        with cap.Catalog(self.root) as c:
            self.assertEqual(c.progress["last_committed_capture"], path.name)
            self.assertEqual(c.progress["last_committed_slot"], 0)
            self.assertEqual(c.progress["last_committed_levels"], list(demo.LEVELS))

    def test_wrong_parent_rejected_before_lock_creation(self):
        self.root.mkdir()
        (self.root/"collection-01").mkdir()
        with self.assertRaises(ValueError):
            cap.Catalog(self.root)
        self.assertFalse((self.root/cap.LOCK).exists())

    def test_older_record_without_trusted_index_is_rebuilt(self):
        self.root.mkdir()
        path = self.root/"chart_old"
        path.mkdir()
        for key, image in self.parts.items():
            image.save(path/(key+".png"))
        (path/"meta.json").write_text('{"schema":1,"coarse_rgb":"wrong"}', encoding="utf8")
        with cap.Catalog(self.root) as c:
            self.assertEqual(c.duplicate(self.sig), path)

    def test_atomic_save_failure_and_lock(self):
        with cap.Catalog(self.root) as c:
            with self.assertRaises(ValueError):
                cap.Catalog(self.root)
            with patch.object(Image.Image, "save", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    c.save(self.parts, self.sig, {})
            self.assertEqual(c.paths, [])
            self.assertFalse(list(self.root.glob("chart_*")))
            self.assertFalse(list(self.root.glob(".pending-*")))
            c.save(self.parts, self.sig, {})

    def test_pending_crash_and_protected_paths(self):
        self.root.mkdir()
        (self.root/".pending-incomplete").mkdir()
        with cap.Catalog(self.root) as c:
            self.assertIsNone(c.duplicate(self.sig))
        bad = self.base/"registration"
        bad.mkdir()
        (bad/"decisions.json").write_text("{}", encoding="utf8")
        with self.assertRaises(ValueError):
            cap.Catalog(bad)
        with self.assertRaises(ValueError):
            cap.Catalog(self.root, protected=(self.base,))
        if os.name != "nt":
            linked = self.base/"linked"
            linked.symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(ValueError):
                cap.Catalog(linked)
