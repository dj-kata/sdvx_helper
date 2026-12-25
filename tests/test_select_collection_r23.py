"""Independently generated central ornament and near-neighbor stroke checks.

The generator defines abstract smooth lobes, not a sampled or reconstructed
game panel. No external files or private measurements are read.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Route, Walk
from tools.select_collection_simulate import frame

Y, X = np.indices((50, 54))
BOX = (0, 0, 54, 50)
VARIANTS = ((25.5, 28, 22, 1.0), (27.5, 31, 24, .92), (26.5, 33, 23, 1.1))


def blob(cx, cy, sx, sy):
    return np.exp(-((X-cx)**2/(2*sx*sx)+(Y-cy)**2/(2*sy*sy)))


def panel(cx, cy, contrast, aspect):
    lobes = sum(blob(cx+sign*distance, yy, sx, sy)
                for yy,distance,sx,sy in ((16,13,2.3,2.7),(45,12,2.6,2.5))
                for sign in (-1,1))
    gray = 25+.08*Y+21*lobes+contrast*blob(cx,cy,2.3*aspect,2.6/aspect)
    return np.uint8(np.stack((gray,gray+3,gray+6),axis=-1))


def stroke(rgb,cx,cy,sx,sy,strength):
    rgb = np.uint8(np.clip(rgb.astype(float)+strength*blob(cx,cy,sx,sy)[:,:,None],0,255))
    return Image.fromarray(rgb)


class CentralOrnament(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(root)
        self.det=cap.Detector(cap.load_calibration(root/"calibration.json"))

    def test_positive_varied_center_across_all_selected_slots(self):
        for variant in VARIANTS:
            image=Image.fromarray(panel(*variant))
            self.assertTrue(cap._blank_cell(image,BOX))
            for slot in range(3):
                im=frame(1,slot)
                im.paste(image,(415,1060))
                ob=self.det.observe(im)
                self.assertEqual((ob.kind,ob.slot,ob.levels),
                                 ("song",slot,(3,8,14,None)),ob.reason)

    def test_center_and_neighbor_blurred_strokes(self):
        # Vary phase, axis, length, aspect and contrast independently of
        # the generated base. A symmetric mark can be ambiguous even when
        # the component's bounding rectangle still looks fairly round.
        checked=0
        for cx,cy,contrast,aspect in VARIANTS:
            rgb=panel(cx,cy,contrast,aspect)
            for power in (14,16,20):
                for xx in (cx-2,cx,cx+2):
                    for yy in (cy-4,cy-2,cy,cy+2,cy+4):
                        for sx,sy in ((3.5,1.25),(1.25,3.5),(2.8,1.6),(1.6,2.8)):
                            checked+=1
                            with self.subTest(center=(cx,cy), power=power, point=(xx,yy), shape=(sx,sy)):
                                self.assertFalse(cap._blank_cell(stroke(rgb,xx,yy,sx,sy,power),BOX))
        self.assertEqual(checked,540)

    def test_ambiguous_center_never_starts_all_or_saves(self):
        cx,cy,contrast,aspect=VARIANTS[0]
        roi=stroke(panel(cx,cy,contrast,aspect),cx,cy-4,3.5,1.25,16)
        for slot in range(3):
            image=frame(1,slot)
            image.paste(roi,(415,1060))
            obs=self.det.observe(image)
            self.assertEqual(obs.kind,"unknown")
            now=0.
            saves=[]; keys=[]
            walk=Walk(Route("all",1),now,clock=lambda:now)
            for seq in range(1,100):
                now=seq*.16
                try:
                    walk.frame(obs,generation=1,sequence=seq,timestamp=now,
                               save=lambda ob:saves.append(ob.kind) or "saved",tap=keys.append)
                except Halt:
                    break
            self.assertFalse(walk.completed)
            self.assertEqual((saves,keys,walk.songs),([],[],0))
