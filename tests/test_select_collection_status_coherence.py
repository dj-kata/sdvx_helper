"""Photometric title/status disagreements from generated, in-memory graphics."""
import unittest
from dataclasses import replace

import numpy as np
from PIL import Image, ImageDraw

from tests import test_select_collection_live_transition as live
from tests import test_select_collection_title_coherence as coherence
from tests.test_select_collection_r32 import panel
from tests.select_collection_test_support import neighbor
from tools import select_collection_capture as cap
from tools import demo_select_propose as demo


def lift(pane, amount=8):
    result = pane.copy()
    box = cap.TITLE_BOXES[2][1]
    result.paste(pane.crop(box).point(lambda v: min(255,v+amount) if v<82 else v),box)
    return result


def shallow_status():
    # Independent dimensions/seed and low-contrast backing. The dark
    # margin retains a real step and the green glyphs retain their geometry.
    return panel(seed=19,top=7,width=75).point(lambda v:35 if v==12 else v)


class StatusCoherence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.Movements.setUpClass()

    def scenario(self, kind, *, stale_left=True, distinct=True):
        run = live.Movements()
        self.addCleanup(run.doCleanups)
        source, target, later = [im.copy() for im in run.images]
        if kind == "status":
            raw = shallow_status()
            changed = lift(raw)
        else:
            raw = target.crop(cap.BOXES["title_right"])
            # Entirely outside title ink; only low-level edge energy changes.
            ImageDraw.Draw(raw).rectangle((387,7,405,33),fill=(67,67,67))
            changed = raw.copy()
            ImageDraw.Draw(changed).rectangle((387,7,405,33),fill=(75,75,75))
        target.paste(raw,cap.BOXES["title_right"][:2])
        # The generic live fixture intentionally shares B/C artwork for
        # ambiguity tests. Here model a genuinely established one-row move
        # through three independent artworks; no visible title fallback is
        # required when its row art and the other conditions prove movement.
        if distinct:
            later.paste(demo.jacket(941),cap.BOXES["jacket"][:2])
            later.paste(later.crop((116,263,424,450)).resize((146,88)),(578,884))
        source = neighbor(neighbor(source,target,174),later,348)
        target = neighbor(target,later,174)
        target.paste(changed,cap.BOXES["title_right"][:2])
        mixed = target.copy()
        if stale_left:
            coherence.copy_pane(mixed,source,0)
        run.images = [source,target,later,mixed]
        return run

    def test_symmetric_strong_ink_difference_only_changes_mixed_veto(self):
        run = self.scenario("edge")
        old,mixed = [run.detector.observe(x).sig for x in (run.images[0],run.images[3])]
        a,b = old.titles[2],mixed.titles[2]
        self.assertFalse(cap._different_text(a,b))
        self.assertTrue(cap._different_text(np.where(a>20,a,0),np.where(b>20,b,0)))
        self.assertFalse(old.different_song(mixed))
        self.assertEqual(old.mixed_fixed_titles(mixed),("same","different"))
        count,reason=run.drive([3])
        self.assertEqual(count,1,reason)
        self.assertIsNone(run.end["pin"])
        self.assertEqual(run.frames[0]["mixed_title_veto"]["left"],"same")
        self.assertEqual(run.frames[0]["mixed_title_veto"]["right"],"different")

    def test_separation_alternate_is_not_used_for_matching_or_saved_pixels(self):
        run = self.scenario("status")
        ob = run.detector.observe(run.images[3])
        old = run.detector.observe(run.images[0]).sig
        right = ob.parts["title_right"]
        self.assertIsNone(cap._clipped_green_status(right))
        self.assertIsNotNone(cap._clipped_green_status(right,veto_only=True))
        self.assertIsNotNone(ob.sig.mixed_veto_right)
        strict = cap._right_title_mask(right)
        np.testing.assert_array_equal(ob.sig.titles[2],strict)
        np.testing.assert_array_equal(cap._collection_text_masks(ob.parts,clipped_status=False)[2],
                                      cap._text_mask(right.crop(cap.TITLE_BOXES[2][1]),(404,15)))
        self.assertEqual(ob.sig.exact_key,cap.crop_digest(ob.parts))
        self.assertEqual(right.tobytes(),run.images[3].crop(cap.BOXES["title_right"]).tobytes())
        self.assertFalse(old.different_song(ob.sig))
        self.assertEqual(old.mixed_fixed_titles(ob.sig),("same","different"))
        count,reason = run.drive([3])
        self.assertEqual(count,1,reason)
        self.assertTrue(run.frames[0]["mixed_title_veto"]["current_right_status_separated"])

    def test_only_complete_status_geometry_may_supply_alternate(self):
        for original in (panel(backing=False),panel(touched=True),
                         panel(color=(224,224,224)),panel(main=False),
                         panel(full_title=True,touched=True),
                         panel().point(lambda v:47 if v==12 else v)):
            with self.subTest(image=original):
                altered=lift(original)
                self.assertIsNone(cap._clipped_green_status(altered,veto_only=True))
        # A permanent dark column does not become a status simply because
        # some rows fail the relative darkness threshold after brightening.
        source=shallow_status()
        data=np.asarray(source).copy()
        mask=data[:,:,1] < 100
        data[:,331:][mask[:,331:]]=30
        self.assertIsNone(cap._clipped_green_status(lift(Image.fromarray(data)),veto_only=True))

    def test_transient_and_clean_moves_preserve_original_pin_rules(self):
        for kind in ("edge","status"):
            with self.subTest(kind=kind):
                run = self.scenario(kind)
                self.assertEqual(run.drive([3,1]),(2,"count_limit"))
                held=[f for f in run.frames if f["status"]=="mixed_titles"]
                self.assertTrue(held)
                self.assertTrue(all(f["pin"] is None for f in held))
                self.assertGreater(run.end["pin"]["sequence"],held[0]["sequence"])
                self.assertEqual(run.end["pin"]["sequence"],run.end["first_valid"]["sequence"])
                clean = self.scenario(kind)
                self.assertEqual(clean.drive([1]),(2,"count_limit"))

    def test_alternative_never_resolves_ambiguous_artwork_for_positive_move(self):
        run=self.scenario("status",distinct=False)
        count,reason=run.drive([1])
        self.assertEqual(count,1,reason)
        self.assertIn("uncertain",reason)
        self.assertTrue(any(f["displacement"]["outcome"]=="fallback" for f in run.frames))
        self.assertFalse(any(f["status"]=="mixed_titles" for f in run.frames))

    def test_reverse_and_same_names_are_separate_from_artist_or_scroll(self):
        run=self.scenario("status")
        before=run.detector.observe(run.images[0]).sig
        after=run.detector.observe(run.images[1]).sig
        # The destination now holds an independently separated stale right
        # title and a different complete left title; compare reverse direction.
        reverse=replace(before,titles=(before.titles[0],after.titles[1],after.titles[2]),
                        mixed_veto_right=after.mixed_veto_right)
        self.assertEqual(after.mixed_fixed_titles(reverse),("different","same"))
        self.assertEqual(after.mixed_fixed_titles(after),())
        clipped=after.titles[0].copy()
        clipped[:,0]=140
        unknown=replace(reverse,titles=(clipped,reverse.titles[1],reverse.titles[2]))
        self.assertEqual(after.mixed_fixed_titles(unknown),())


if __name__ == "__main__":
    unittest.main()
