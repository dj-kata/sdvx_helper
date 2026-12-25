"""Generated counterexamples for the first-save/first-input motion veto."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame
from tools.select_collection_start import _position_shift
from tests.test_select_collection_r35 import Source, FakeClock, Keys


def pane():
    """Artificial antialiased strokes, variable gaps and uneven contrast."""
    rng = np.random.default_rng(20270430)
    im = Image.new("RGB", (380, 28), (37, 37, 37))
    draw = ImageDraw.Draw(im)
    x = 2
    while x < 355:
        w, h, y, v = map(int, rng.integers([3, 13, 2, 176], [7, 23, 6, 225]))
        draw.rectangle((x, y, x+w, min(26, y+h)), fill=(v,)*3)
        if x % 3:
            draw.rectangle((x, y+5, x+w+3, y+8), fill=(v,)*3)
        x += w+int(rng.integers(4, 9))
    return im.filter(ImageFilter.GaussianBlur(1.2))


def render(offset=0, light=0, *, isolated_noise=False):
    p = Image.new("RGB", (380, 28), (37,)*3)
    p.paste(pane(), (offset, 0))
    pixels = np.asarray(p, dtype=np.int16) + light
    if isolated_noise:
        pixels[12:14, 100:102] += 36
    x, y, _, _ = cap.BOXES["title"]
    image = frame(0, 0)
    image.paste(Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)), (x+2, y+3))
    return image


class FirstInputMotion(TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.detector = cap.Detector(cap.load_calibration(root/"calibration.json"))

    def execute(self, base, changed, *, mode="down", count=2, when="before"):
        clock = FakeClock()
        class Observed(Source):
            last_at = None
            polls = 0
            seq = 0
            def poll(self):
                self.polls = self.polls+1 if self.last_at == clock.now else 1
                self.last_at = clock.now
                self.seq += 1
                return replace(super().poll(), sequence=self.seq)

        def choose(t, s):
            if keys.taps:
                # A real different selection if an unsafe arrow is sent.
                return replace(s, image=frame(source.song, source.slot))
            moved = (
                (when == "before" and t >= 1.05)
                or (when == "alternating" and t >= 1.05 and source.seq % 2)
                or (when == "post" and recorder.saved)
                or (when == "current" and recorder.saved and source.polls == 2)
                or (when == "final" and recorder.saved and source.polls == 3)
            )
            return replace(s, image=changed if moved else base)

        source = Observed(clock, base, choose)
        keys = Keys(source, clock)
        with TemporaryDirectory() as tmp, cap.Catalog(Path(tmp)/"captures") as catalog:
            recorder = app.Recorder(catalog, mode, "mock", log=lambda _:None)
            try:
                app.run_auto(source, self.detector, recorder, keys, mode=mode,
                             count=count, clock=clock, sleep=clock.sleep, log=lambda _:None)
            except Halt:
                pass
            return recorder.saved, recorder.duplicates, keys.taps, catalog.progress["stop_reason"]

    def assert_veto(self, result, saved):
        self.assertEqual(result[:3], (saved, 0, []), result)
        self.assertIn("initial", result[3], result)

    def test_both_directions_and_both_brightness_signs(self):
        for pos, movement, light in ((-22,-1,5), (23,1,-5),(-37,1,-6),(39,-1,6)):
            with self.subTest(pos=pos, movement=movement, light=light):
                a,b = render(pos),render(pos+movement, light)
                self.assertEqual(_position_shift(self.detector.observe(a).sig.titles[0],
                                                  self.detector.observe(b).sig.titles[0]), "ambiguous")
                self.assert_veto(self.execute(a,b), 0)

    def test_all_never_captures_moving_start(self):
        self.assert_veto(self.execute(render(-20),render(-21,5),mode="all",
                                      count=1,when="alternating"),0)

    def test_down_post_save_first_current_poll(self):
        self.assert_veto(self.execute(render(-20),render(-21,5),when="current"),1)

    def test_down_post_save_first_final_poll(self):
        self.assert_veto(self.execute(render(-20),render(-21,5),when="final"),1)

    def test_all_post_save_next_frame_or_presend_poll(self):
        for phase in ("post","current","final"):
            with self.subTest(phase=phase):
                self.assert_veto(self.execute(render(-20),render(-21,5),
                                              mode="all",count=1,when=phase), 1)

    def test_stationary_photometry_and_small_noise_still_save(self):
        for light,noise in ((5,False),(-5,False),(2,True)):
            with self.subTest(light=light,noise=noise):
                a,b = render(-20),render(-20,light,isolated_noise=noise)
                self.assertIsNone(_position_shift(self.detector.observe(a).sig.titles[0],
                                                  self.detector.observe(b).sig.titles[0]))
                self.assertEqual(self.execute(a,b,count=1)[:4],(1,0,[],"count_limit"))

    def test_repeating_pattern_does_not_prove_unique_translation(self):
        a = np.tile(np.array([0, 0, 92, 92, 112, 82, 0, 0], dtype=np.int16), (14,47))
        b = np.roll(a,1,axis=1)+5
        self.assertEqual(_position_shift(a,b),"ambiguous")

    def test_short_partial_overlap_does_not_prove_motion(self):
        a = np.zeros((14,378),dtype=np.int16)
        a[3:11,10:18]=100
        b = np.roll(a,25,axis=1)+5
        self.assertIsNone(_position_shift(a,b))

    def test_spread_out_stationary_noise_is_not_motion(self):
        a = np.asarray(self.detector.observe(render(-20)).sig.titles[0],dtype=np.int16)
        b = a.copy()
        for x in (15,70,115,160,205,300):
            b[7,x] = min(140,int(b[7,x])+32) if b[7,x]<100 else int(b[7,x])-32
        self.assertIsNone(_position_shift(a,b))
