"""Independent weak status-edge tests on generated graphics and virtual input."""
import unittest
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw

from tests import test_select_collection_live_transition as live
from tests import test_select_collection_title_coherence as coherence
from tests.test_select_collection_r32 import panel
from tests.select_collection_test_support import neighbor
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap


def generated_band(*, count=1, weak=(69,87,70), seed=29):
    image=panel(seed=seed,top=13,width=90)
    # Generate independent darker row shading around the status field.
    # Preserve the dark backing and the tall/green glyphs exactly.
    data=np.asarray(image).copy()
    dim=(data[:,:,0]==data[:,:,1])&(data[:,:,1]==data[:,:,2])&(data[:,:,0]>=25)&(data[:,:,0]<80)
    data[dim]-=16
    image=Image.fromarray(data)
    rgb=np.asarray(image,dtype=np.int16)
    r,g,b=rgb.transpose(2,0,1)
    chromatic=(g>60)&(g-r>15)&(g-b>15)
    ys,xs=np.nonzero(chromatic)
    # Select gray backing immediately alongside strong glyphs, not hardcoded
    # pixel coordinates or copied examples. The original strong component
    # remains as independent support for every added pixel.
    candidates=[]
    for y in range(int(ys.min())+1,int(ys.max())):
        for x in range(int(xs.min())+1,int(xs.max())):
            if not chromatic[y,x] and chromatic[y-1:y+2,x-1:x+2].any():
                candidates.append((x,y))
    rng=np.random.default_rng(seed)
    points=[candidates[i] for i in rng.choice(len(candidates),size=count,replace=False)]
    for point in points:
        image.putpixel(point,weak)
    return image, points


def shift(image, amount, *, uniform=False):
    box=cap.TITLE_BOXES[2][1]
    result=image.copy()
    result.paste(image.crop(box).point(lambda v:min(255,v+amount) if uniform or v<83 else v),box)
    return result


class GreenFringe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.Movements.setUpClass()

    def scene(self,before_panel,after_panel):
        run=live.Movements()
        self.addCleanup(run.doCleanups)
        source,target,later=[x.copy() for x in run.images]
        target.paste(before_panel,cap.BOXES["title_right"][:2])
        # Build a genuinely distinct three-row list, distinct from the
        # generic fixture whose B/C art deliberately collides.
        later.paste(demo.jacket(967),cap.BOXES["jacket"][:2])
        later.paste(later.crop((116,263,424,450)).resize((146,88)),(578,884))
        source=neighbor(neighbor(source,target,174),later,348)
        target=neighbor(target,later,174)
        target.paste(after_panel,cap.BOXES["title_right"][:2])
        mixed=target.copy()
        coherence.copy_pane(mixed,source,0)
        run.images=[source,target,later,mixed]
        return run

    def test_distributed_green_fringe_is_veto_only_not_an_absolute_pixel_limit(self):
        for count in (1,11,24):
            with self.subTest(count=count):
                raw,_=generated_band(count=count,weak=(69,87,70))
                altered=shift(raw,8)
                self.assertIsNotNone(cap._clipped_green_status(raw))
                self.assertIsNone(cap._clipped_green_status(altered))
                self.assertIsNotNone(cap._clipped_green_status(altered,veto_only=True))
                ordinary,alternate=cap._right_title_masks(altered,collect_veto=True)
                self.assertIsNotNone(alternate)
                expected=cap._text_mask(altered.crop(cap.TITLE_BOXES[2][1]),(404,15))
                np.testing.assert_array_equal(expected,ordinary)
                self.assertTrue(cap._may_scroll(ordinary))
                self.assertFalse(cap._may_scroll(alternate))

    def test_one_channel_transition_and_uniform_drift(self):
        first,points=generated_band(weak=(68,84,68))
        self.assertIsNotNone(cap._clipped_green_status(first))
        altered=first.copy()
        altered.putpixel(points[0],(69,84,68))
        self.assertIsNone(cap._clipped_green_status(altered))
        self.assertIsNotNone(cap._clipped_green_status(altered,veto_only=True))
        # A weak edge below the absolute brightness floor before a uniform
        # shift can cross it without any change to its hue or position.
        faint,_=generated_band(count=9,weak=(61,73,61),seed=31)
        uniform=shift(faint,9,uniform=True)
        self.assertIsNotNone(cap._clipped_green_status(faint))
        self.assertIsNone(cap._clipped_green_status(uniform))
        self.assertIsNotNone(cap._clipped_green_status(uniform,veto_only=True))

    def test_white_or_detached_color_never_count_as_weak_fringe(self):
        raw,points=generated_band(count=2)
        altered=shift(raw,8)
        self.assertIsNotNone(cap._clipped_green_status(altered,veto_only=True))
        for color in ((101,101,101),(79,80,78),(120,131,120)):
            with self.subTest(color=color):
                invalid=altered.copy(); invalid.putpixel(points[0],color)
                self.assertIsNone(cap._clipped_green_status(invalid,veto_only=True))
        # A muted green island separated from existing glyph ink cannot
        # borrow support from another softened pixel.
        def as_chroma(im):
            a=np.asarray(im,dtype=np.int16)
            r,g,b=a.transpose(2,0,1)
            return (g>60)&(g-r>15)&(g-b>15)
        chromatic=as_chroma(altered)
        ys,xs=np.nonzero(chromatic)
        for y in range(ys.min()+1,ys.max()):
            for x in range(xs.min()+1,xs.max()):
                if not chromatic[y-1:y+2,x-1:x+2].any():
                    invalid=altered.copy(); invalid.putpixel((x,y),(73,86,73))
                    self.assertIsNone(cap._clipped_green_status(invalid,veto_only=True))
                    return
        self.fail("fixture must contain an independently unsupported gap")

    def test_shape_gap_backing_and_long_title_rejections_survive(self):
        for raw in (panel(backing=False),panel(touched=True),panel(main=False),
                    panel(color=(224,224,224)),panel(full_title=True,touched=True)):
            self.assertIsNone(cap._clipped_green_status(shift(raw,8),veto_only=True))
        raw,_=generated_band(count=5)
        altered=shift(raw,8)
        # Any bright content in the genuine separation gap must veto the
        # alternative, even if its green hue looks like the status band.
        rgb=np.asarray(altered,dtype=np.int16)
        r,g,b=rgb.transpose(2,0,1)
        _,xs=np.nonzero((g>60)&(g-r>15)&(g-b>15))
        invalid=altered.copy()
        invalid.putpixel((int(xs.min())-3,17),(72,86,72))
        self.assertIsNone(cap._clipped_green_status(invalid,veto_only=True))
        # A tall white terminal stroke is real competing title content.
        invalid=altered.copy()
        ImageDraw.Draw(invalid).rectangle((400,9,407,36),fill=(217,217,217))
        self.assertIsNone(cap._clipped_green_status(invalid,veto_only=True))

    def test_route_holds_mixed_crops_but_can_recover_before_deadline(self):
        raw,_=generated_band(count=13)
        after=shift(raw,8)
        run=self.scene(raw,after)
        observation=run.detector.observe(run.images[3])
        self.assertIsNotNone(observation.sig.mixed_veto_right)
        self.assertEqual(observation.parts["title_right"].tobytes(),after.tobytes())
        self.assertEqual(observation.sig.exact_key,cap.crop_digest(observation.parts))
        self.assertEqual(run.drive([3])[0],1)
        self.assertTrue(any(f["status"]=="mixed_titles" for f in run.frames))
        self.assertIsNone(run.end["pin"])
        run=self.scene(raw,after)
        self.assertEqual(run.drive([3,1]),(2,"count_limit"))
        held=[f for f in run.frames if f["status"]=="mixed_titles"]
        self.assertTrue(held)
        self.assertTrue(all(f["pin"] is None for f in held))
        self.assertGreater(run.end["pin"]["sequence"],held[0]["sequence"])
        self.assertEqual(run.end["first_valid"]["sequence"],run.end["pin"]["sequence"])
        self.assertEqual(self.scene(raw,after).drive([1]),(2,"count_limit"))

    def test_same_names_and_clipped_or_scroll_history_do_not_create_mixed_veto(self):
        raw,_=generated_band()
        run=self.scene(raw,shift(raw,8))
        a,b=[run.detector.observe(x).sig for x in run.images[:2]]
        self.assertEqual(b.mixed_fixed_titles(b),())
        clipped=b.titles[0].copy();clipped[:,0]=140
        fresh=replace(b,titles=(clipped,b.titles[1],b.titles[2]))
        self.assertEqual(a.mixed_fixed_titles(fresh),())
        # A paused historical marquee remains unknown rather than a fixed
        # old title merely because its current pixels fit.
        mixed=run.detector.observe(run.images[3]).sig
        known_scroll=SimpleNamespace(panes=tuple(SimpleNamespace(scroll_history=i==0) for i in range(3)))
        self.assertEqual(a.mixed_fixed_titles(mixed,source_panes=known_scroll),())
        reverse=replace(a,titles=(a.titles[0],b.titles[1],b.titles[2]),
                        mixed_veto_right=b.mixed_veto_right)
        self.assertEqual(b.mixed_fixed_titles(reverse),("different","same"))


if __name__=="__main__":
    unittest.main()
