"""Synthetic collection fixtures shared by tests, never live game assets.

Keep the original test modules' exports for older external fixtures. This
module defines no TestCase or test methods and holds no mutable Detector,
clock, capture path, image, or global route state across independent tests.
"""
from pathlib import Path
import random
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection import Sample
from tools.select_collection_route import Halt
from tools.select_collection_simulate import frame


def generated_calibration():
    """Build and load an isolated synthetic calibration without a lasting path."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        demo.calibration(root)
        return cap.load_calibration(root / "calibration.json")


class FakeClock:
    now = 0.
    def __call__(self):
        return self.now
    def sleep(self, dt):
        self.now = round(self.now + dt, 6)


class Source:
    def __init__(self, clock, *, folder=False):
        self.clock, self.folder = clock, folder
        self.song = self.slot = 0
        self.generation = 1
        self.cache = {}
    def poll(self):
        index = self.song, self.slot
        if index not in self.cache:
            self.cache[index] = frame(min(self.song, 2), self.slot,
                                      folder=self.folder or self.song >= 2)
        return Sample(self.cache[index], self.generation, round(1000*self.clock.now), self.clock.now,
                      sender_new=True)


class Keys:
    F8, F9 = 0x77, 0x78
    def __init__(self, source, clock, *, hold=False, focus_loss=None):
        self.source, self.clock = source, clock
        self.hold, self.focus_loss = hold, focus_loss
        self.armed, self.taps = False, []
    def pressed(self, key):
        if key == self.F9:
            return self.clock.now > (2.5 if self.hold or self.source.folder else 60)
        return 0.9 <= self.clock.now < 1.15 or self.hold
    def arm(self):
        self.armed = True
    def check(self):
        if self.focus_loss and self.clock.now >= self.focus_loss:
            raise Halt("focus lost")
        if not self.armed:
            raise Halt("not armed")
    def tap(self, key):
        self.check()
        self.taps.append(key)
        if key == "DOWN":
            self.source.song += 1
            self.source.slot = min(self.source.slot, 2)
        elif key == "RIGHT":
            self.source.slot += 1
        else:
            self.source.slot -= 1
    def disarm(self):
        self.armed = False


def strokes(seed, width, height, *, long=False):
    """Generated text-like strokes, independent of any game glyphs/frames."""
    rng = random.Random(seed)
    strip = Image.new("RGB", (width if not long else width+80, height), (28, 28, 28))
    d = ImageDraw.Draw(strip)
    x = 0 if long else rng.randrange(8, 18)
    stop = strip.width if long else min(width-18, rng.randrange(148, 235))
    while x < stop:
        top, bottom = rng.randrange(1, 9), rng.randrange(height-9, height-1)
        d.rectangle((x, top, x+rng.randrange(2, 6), bottom), fill=(225, 225, 225))
        if rng.random() < .5:
            d.rectangle((x, top+3, x+7, top+5), fill=(245, 245, 245))
        x += rng.randrange(6, 15)
    return strip


def title(scene, seed, *, long=False, shift=0):
    # Left title and the complete right title are separate evidence.
    left = strokes(seed, 380, 28, long=long)
    scene.paste(left.crop((shift, 0, shift+380, 28)), (150, 915))
    right = strokes(seed+101, 408, 30)
    scene.paste((28, 28, 28), (648, 1002, 1056, 1044))
    scene.paste(right, (648, 1007))
    return scene


def chart(song, slot, seed):
    image = title(frame(song, slot), seed)
    image.paste((205, 215, 220), (748, 960, 1044, 1002))
    return image
