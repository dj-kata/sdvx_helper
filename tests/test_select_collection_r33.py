"""Independent synthetic R33 regressions, without a game or private crops."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from random import Random

import numpy as np
from PIL import Image, ImageDraw

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder
from tools.select_collection_simulate import frame
from tools.select_collection_variants import VariantPolicy, _Reference
from test_select_collection_r30 import Driver
from tools.select_propose_image import TITLE_BOXES


def changed(ob, parts):
    return replace(ob, parts=parts, sig=cap.Signature.make(parts))


def paint(ob, name, box, color):
    parts = dict(ob.parts)
    parts[name] = parts[name].copy()
    ImageDraw.Draw(parts[name]).rectangle(box, fill=color)
    return changed(ob, parts)


def long_display(ob):
    parts = dict(ob.parts)
    for i, (key, box) in enumerate((TITLE_BOXES[0], TITLE_BOXES[2])):
        name = key.removesuffix(".png")
        im = parts[name].copy()
        im.paste((35, 35, 35), box)
        x, y, end, bottom = box
        d = ImageDraw.Draw(im)
        rng = Random(180+i)
        gx = x
        # Deliberately irregular letter-like strokes and no shared prefix.
        while gx < end:
            width = rng.randrange(4, 10)
            h = rng.randrange(10, 20)
            d.rectangle((gx, y+4, min(end-1, gx+width), y+4+h), fill=(228, 228, 228))
            if gx+2 < end:
                d.rectangle((gx+2, y+7, min(end-1, gx+width-1), y+10), fill=(35, 35, 35))
            gx += width+rng.randrange(2, 5)
        d.rectangle((end-3, y+5, end-1, y+19), fill=(228, 228, 228))
        parts[name] = im
    return changed(ob, parts)


def weak(ob):
    parts = dict(ob.parts)
    parts["jacket"] = parts["jacket"].copy()
    parts["jacket"].putpixel((0, 0), (17, 29, 43))
    for name in ("levels", "title", "title_right"):
        rgb = np.asarray(parts[name], dtype=np.int16).copy()
        mask = rgb.max(axis=2) < 100
        rgb[mask] += 2
        parts[name] = Image.fromarray(rgb.astype(np.uint8))
    return changed(ob, parts)


def shifted(ob, offset):
    parts = dict(ob.parts)
    for file, box in (TITLE_BOXES[0], TITLE_BOXES[2]):
        name = file.removesuffix(".png")
        part = parts[name].copy()
        crop = part.crop(box)
        # Horizontal shift, including newly exposed background at one side.
        moved = Image.new("RGB", crop.size, (35, 35, 35))
        moved.paste(crop, (-offset, 0))
        # preserve plausible new edge ink without fabricating the old position
        ImageDraw.Draw(moved).rectangle((crop.width-2, 5, crop.width-1, 19),
                                        fill=(228, 228, 228))
        part.paste(moved, box[:2])
        parts[name] = part
    return changed(ob, parts)


class StaticVariant(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            detector = cap.Detector(cap.load_calibration(root/"calibration.json"))
            cls.first = [detector.observe(frame(0, i)) for i in range(4)]
            cls.second = [detector.observe(frame(1, i)) for i in range(3)]
        cls.first[3] = long_display(cls.first[3])
        assert all(ob.kind == "song" for ob in cls.first+cls.second)
        assert not cls.first[2].sig.same_song(cls.first[3].sig)
        cls.ref = cls.first[3]
        cls.policy = VariantPolicy(Path("/synthetic"), tuple(
            _Reference(ob.sig.exact_key, ob.geometry, ob.levels, ob.parts)
            for ob in (cls.first[0], cls.first[2], cls.first[3])))

    def test_weak_background_at_same_position_does_not_approve_duplicate(self):
        ob = weak(self.ref)
        self.assertTrue(self.ref.stable_with(ob))
        self.assertTrue(self.policy.establishes(ob))
        self.assertFalse(cap._recapture_same(ob.parts, self.ref.parts))

    def test_all_one_and_two_with_weak_changes(self):
        a = self.first[:3]+[weak(self.ref)]
        d = Driver(a, self.policy).run(count=1)
        self.assertEqual((d.keys, d.saved, d.reason), (["RIGHT"]*3, [0,1,2,3], "count_limit"))
        d = Driver(a+a[2::-1]+self.second, self.policy).run(count=2)
        self.assertEqual((d.keys,d.saved,d.reason),
                         (["RIGHT"]*3+["LEFT"]*3+["DOWN","RIGHT","RIGHT"],
                          [0,1,2,3,0,1,2],"count_limit"))

    def test_three_slot_recapture_and_distinct_chart_best(self):
        # Same art across three real generated slots, actual durable
        # Catalog and Recorder. No variant policy in the duplicate path.
        observations = [changed(o, {**o.parts, "jacket": self.second[0].parts["jacket"]})
                        for o in self.second]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with cap.Catalog(root) as cat:
                rec = Recorder(cat, "all", "spout", log=lambda _: None)
                for ob in observations:
                    self.assertEqual(rec.record(ob, stable_frames=5, stable_ms=700,
                                                song_number=1)[0], "saved")
                self.assertEqual(len(cat.paths),3)
            with cap.Catalog(root) as cat:
                rec = Recorder(cat, "all", "spout", log=lambda _: None)
                for ob in observations:
                    exterior = paint(ob,"jacket",(0,0,3,3),"blue")
                    self.assertEqual(rec.record(exterior,stable_frames=5,stable_ms=700,
                                                song_number=1)[0],"duplicate")
                best = paint(observations[1],"jacket",(152,330,173,342),"red")
                self.assertEqual(rec.record(best,stable_frames=5,stable_ms=700,
                                            song_number=1)[0],"saved")
                self.assertEqual(len(cat.paths),4)

    def test_reject_background_outlier_stroke_center_and_metadata(self):
        cases = (
            (paint(self.ref,"title",(4,4,4,4),(240,0,0)), "left title"),
            (paint(self.ref,"title",(25,44,35,55),"white"), "artist"),
            (paint(self.ref,"title_right",(8,8,9,17),"black"), "right title"),
            (paint(self.ref,"levels",(50,25,54,30),"white"), "level digit"),
            (paint(self.ref,"levels",(4,4,4,4),"red"), "level background"),
            (paint(self.ref,"jacket",(190,340,220,347),"red"), "center/BEST"),
            (paint(self.ref,"difficulty",(0,0,0,0),"blue"), "difficulty badge"),
            (replace(weak(self.ref),sig=self.ref.sig), "signature differs"),
            (replace(self.ref,levels=(3,8,9,15)), "level list differs"),
            (replace(self.ref,geometry=(1,2)), "geometry differs"),
        )
        for ob, why in cases:
            with self.subTest(why=why):
                evidence = self.policy.assess(ob)
                self.assertFalse(evidence.approved)
                self.assertIn(why,evidence.reason)
                self.assertFalse(evidence.trackable)

    def test_same_levels_other_display_is_not_approved(self):
        parts = {**self.ref.parts, "title":self.first[2].parts["title"],
                 "title_right":self.first[2].parts["title_right"]}
        ob = changed(self.ref, parts)
        self.assertFalse(self.policy.establishes(ob))
        self.assertFalse(self.policy.assess(ob).trackable)
        # The ordinary same-song path must not bypass a known, explicitly
        # anchored crossing after its reference is lost.
        self.assertTrue(self.first[2].sig.same_song(ob.sig))
        d = Driver(self.first[:3]+[ob],self.policy).run(count=1)
        self.assertEqual((d.keys,d.saved),(["RIGHT"]*3,[0,1,2]))
        self.assertIn("difficulty movement",d.reason)

    def test_wait_only_when_position_shift_has_independent_evidence(self):
        moved = shifted(self.ref, 7)
        self.assertFalse(self.policy.establishes(moved))
        evidence = self.policy.assess(moved)
        self.assertTrue(evidence.trackable, evidence.reason)
        visits = []
        def inject(d, ob):
            if len(d.keys)==3 and len(d.saved)==3:
                visits.append(d.now)
                if len(visits) < 10:
                    return moved
            return ob
        d = Driver(self.first[:3]+[weak(self.ref)], self.policy, inject).run(count=1)
        self.assertEqual((d.keys,d.saved,d.reason),(["RIGHT"]*3,[0,1,2,3],"count_limit"))
        self.assertGreaterEqual(len(visits), 20)

    def test_continuing_scroll_wait_has_fixed_deadline(self):
        moved = shifted(self.ref,7)
        def inject(d, ob):
            return moved if len(d.keys)==3 else ob
        d = Driver(self.first,self.policy,inject).run(count=1)
        self.assertEqual((d.keys,d.saved),(["RIGHT"]*3,[0,1,2]))
        self.assertIn("timeout awaiting reference position",d.reason)

    def test_loss_after_save_never_sends_return(self):
        moved = shifted(self.ref,7)
        def inject(d, ob):
            return moved if len(d.saved)==4 and len(d.keys)==3 else ob
        d = Driver(self.first+self.first[2::-1]+self.second,self.policy,inject).run(count=2)
        self.assertEqual((d.keys,d.saved),(["RIGHT"]*3,[0,1,2,3]))
        self.assertIn("reference title position",d.reason)

    def test_approval_disabled_and_contradiction_after_wait(self):
        d = Driver(self.first,False).run(count=1)
        self.assertEqual((d.keys,d.saved),(["RIGHT"]*3,[0,1,2]))
        moved = shifted(self.ref,7)
        bad = paint(self.ref,"jacket",(150,150,165,165),"blue")
        n = []
        def inject(d, ob):
            if len(d.keys)==3:
                n.append(1)
                return moved if len(n)<4 else bad
            return ob
        d = Driver(self.first,self.policy,inject).run(count=1)
        self.assertEqual((d.keys,d.saved),(["RIGHT"]*3,[0,1,2]))
        self.assertIn("tracking lost",d.reason)


if __name__ == "__main__":
    unittest.main()
