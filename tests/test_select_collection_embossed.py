"""Independent generated backgrounds for collector blank-panel evidence.

No private measurements, templates, calibration or screenshots are used.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Recorder, run_images
from tools.select_collection_route import Route, Walk
from tools.select_collection_simulate import frame


def embossed(*, shift=0, spread=0, strength=24):
    """Generate a low-contrast mirrored ornament with independently chosen
    positions, sizes and shading (not a reconstruction of any measured ROI).
    """
    y, x = np.indices((50, 54))
    axis = (x.shape[1]-1)/2+shift
    base = 24 + y*.17 + x*.06
    def lobe(cx, cy, sx, sy):
        return np.exp(-((x-cx)**2/(2*sx*sx)+(y-cy)**2/(2*sy*sy)))
    motif = np.zeros_like(x, dtype=float)
    for cy, dx, sx, sy in ((17+spread, 15, 2.1, 2.6),
                           (41-spread, 10, 2.6, 1.9)):
        for sign in (-1, 1):
            motif += lobe(axis+sign*dx, cy, sx, sy)
    motif += lobe(axis, 29, 2.8, 2.5)
    gray = base+strength*motif
    return np.uint8(np.clip(np.stack((gray, gray+3, gray+7), axis=-1),0,255))


def beveled_tabs(*, variant=0):
    y, x = np.indices((12,62))
    tabs=[]
    for i in range(4):
        # Broad raised lower strip, different end lengths and phase.
        brightness = 19+2.1*y+variant*2
        rise = np.maximum(y-7,0)*5
        ends = (x < 4+(i+variant)%3) | (x >= 62-(4+(2*i+variant)%3))
        panel = brightness + np.where(ends, 0, rise)
        # A gentle roll-off at the edges of the raised strip.
        color=np.stack((panel,panel+4,panel+8),axis=-1)
        color[0,0] += 15 if i%2 else 0
        color[0,-1] += 15 if i%2==0 else 0
        tabs.append(np.uint8(color))
    return tabs


def replace_cell(image, rgb, index=3):
    image.paste(Image.fromarray(rgb), (24+(47,162,276,391)[index],1060))
    return image


def replace_tabs(image, tabs):
    for pos, tab in zip(cap.TAB_X,tabs,strict=True):
        image.paste(Image.fromarray(tab),(24+pos,1044))
    return image


class EmbossedEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.root)
        self.cal = cap.load_calibration(self.root/"calibration.json")
        self.det = cap.Detector(self.cal)

    def test_varied_symmetric_background_three_slots(self):
        for shift, spread, strength in ((0,0,24),(-1,1,25),(1,-1,27)):
            for slot in range(3):
                with self.subTest(shift=shift,spread=spread,slot=slot):
                    ob=self.det.observe(replace_cell(frame(1,slot),embossed(
                        shift=shift,spread=spread,strength=strength)))
                    self.assertEqual((ob.kind,ob.levels,ob.slot),
                                     ("song",(3,8,14,None),slot),ob.reason)

    def test_actual_manual_still_path_saves_three_chart_song(self):
        path=self.root/"generated.png"
        replace_cell(frame(1,2),embossed()).save(path)
        with cap.Catalog(self.root/"collection") as catalog:
            rec=Recorder(catalog,"manual","image",log=lambda _:None)
            self.assertEqual(run_images(path,self.det,rec,once=True),0)
            self.assertEqual(len(catalog.paths),1)
            self.assertEqual(catalog.progress["last_confirmed"]["levels"],[3,8,14,None])

    def test_embossed_panel_with_added_dim_stroke_is_not_blank(self):
        for box in ((433,1065,438,1101),(425,1077,429,1084),
                    (441,1084,445,1095),(441,1068,444,1080)):
            with self.subTest(box=box):
                image=replace_cell(frame(1,0),embossed())
                image.paste((73,74,75),box)
                self.assertEqual(self.det.observe(image).kind,"unknown")

    def test_symmetric_strokes_or_single_blob_not_background_evidence(self):
        y,x=np.indices((50,54))
        patterns=(
            24*np.exp(-((x-26.5)**2/7+(y-27)**2/9)),
            23*np.exp(-((x-26.5)**2/4+(y-26)**2/180)),
            26*(np.exp(-((x-12)**2/4+(y-25)**2/150))
                +np.exp(-((x-41)**2/4+(y-25)**2/150))),
        )
        for pattern in patterns:
            gray=25+pattern
            image=replace_cell(frame(1,0),np.uint8(np.stack((gray,gray+4,gray+6),axis=-1)))
            self.assertEqual(self.det.observe(image).kind,"unknown")

    def test_embossed_cells_and_beveled_tabs_folder_with_old_and_new_backgrounds(self):
        for pack in (False,True):
            image=frame(2,folder=True,pack=pack,shaded=True)
            replace_tabs(image,beveled_tabs(variant=int(pack)))
            for n in range(4):
                replace_cell(image,embossed(shift=(n%3)-1,spread=n%2,strength=24+n),n)
            self.assertEqual(self.det.observe(image).kind,"folder")
            # An additional mark in one tab is not explained by shared ends.
            image.paste((71,71,71),(24+cap.TAB_X[1]+20,1046,
                                    24+cap.TAB_X[1]+24,1052))
            self.assertEqual(self.det.observe(image).kind,"unknown")

    def test_symmetric_tab_end_marks_without_raised_background_rejected(self):
        image=frame(2,folder=True,shaded=True)
        tabs=[]
        for _ in range(4):
            tile=np.full((12,62,3),50,dtype=np.uint8)
            tile[-2:,:5]=25
            tile[-2:,-5:]=25
            tabs.append(tile)
        replace_tabs(image,tabs)
        self.assertEqual(self.det.observe(image).kind,"unknown")

    def test_three_slot_all_boundary_count_and_zero_extra_keys(self):
        for pack in (False,True):
            for limit in (1,2):
                with self.subTest(pack=pack,limit=limit):
                    images=[replace_cell(frame(1,slot,pack=pack),embossed(shift=int(pack)))
                            for slot in range(3)]
                    fb=frame(2,folder=True,pack=pack,shaded=True)
                    replace_tabs(fb,beveled_tabs(variant=int(pack)))
                    for n in range(4):
                        replace_cell(fb,embossed(strength=25),n)
                    observations=[self.det.observe(im) for im in images]
                    boundary=self.det.observe(fb)
                    now=0.
                    w=Walk(Route("all",limit),now,clock=lambda:now)
                    keys=[]; saved=[]; slot=0; done=False
                    def tap(key):
                        nonlocal slot,done
                        keys.append(key)
                        if key=="RIGHT": slot+=1
                        elif key=="LEFT": slot-=1
                        else: done=True
                    for i in range(1,200):
                        now=i*.16
                        w.frame(boundary if done else observations[slot],generation=1,
                                sequence=i,timestamp=now,
                                save=lambda ob:(saved.append(ob.slot) or "saved"),tap=tap)
                        if w.done: break
                    self.assertEqual(saved,[0,1,2])
                    self.assertEqual(keys,["RIGHT","RIGHT"] if limit==1 else
                                     ["RIGHT","RIGHT","LEFT","LEFT","DOWN"])
                    self.assertEqual(w.reason,"count_limit" if limit==1 else "folder_boundary")

    def test_many_generated_dim_strokes_cannot_hide_in_background_model(self):
        y,x=np.indices((50,54))
        original=embossed().astype(float)
        for strength in (16,22):
            for blurred in (False,True):
                for cx in range(8,47,6):
                    for cy in range(15,44,7):
                        for vertical in (False,True):
                            if blurred:
                                sx,sy=(1.2,4) if vertical else (4,1.2)
                                mark=np.exp(-((x-cx)**2/(2*sx*sx)+(y-cy)**2/(2*sy*sy)))
                            else:
                                mark=(np.abs(x-cx)<(2 if vertical else 6)) & (
                                      np.abs(y-cy)<(6 if vertical else 2))
                            rgb=np.uint8(np.clip(original+strength*mark[:,:,None],0,255))
                            with self.subTest(strength=strength,blurred=blurred,
                                              x=cx,y=cy,vertical=vertical):
                                self.assertFalse(cap._blank_cell(Image.fromarray(rgb),(0,0,54,50)))

    def test_rotated_scaled_generated_folder_both_view_backgrounds(self):
        def padpaste(image, values, x, y):
            # Model surrounding continuous background at the ROI boundary,
            # rather than introduce an artificial black paste seam.
            pad=3
            extended=np.pad(values,((pad,pad),(pad,pad),(0,0)),mode="edge")
            image.paste(Image.fromarray(extended),(x-pad,y-pad))
        for pack in (False,True):
            image=frame(2,folder=True,pack=pack,shaded=True)
            for pos,tab in zip(cap.TAB_X,beveled_tabs(variant=int(pack)),strict=True):
                padpaste(image,tab,24+pos,1044)
            for n,x in enumerate((47,162,276,391)):
                padpaste(image,embossed(shift=n%3-1,spread=n%2,strength=24+n),24+x,1060)
            landscape=image.transpose(Image.Transpose.ROTATE_90).resize(
                (2048,1152),Image.Resampling.BILINEAR)
            self.assertEqual(self.det.observe(landscape).kind,"folder")
