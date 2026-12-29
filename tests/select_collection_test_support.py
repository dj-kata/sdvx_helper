"""Synthetic collection fixtures shared by tests, never live game assets.

Keep the original test modules' exports for older external fixtures. This
module defines no TestCase or test methods and holds no mutable Detector,
clock, capture path, image, or global route state across independent tests.
"""
from copy import deepcopy
from pathlib import Path
import random
from tempfile import TemporaryDirectory

import numpy as np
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


class IndependentDetector:
    """Fresh detector per test object; class-level legacy reads are fresh too.

    Fixtures traditionally expose a class-level detector to other test
    modules. Keep that name callable while never retaining its mutable
    recognition/cache state across test objects. A class generates its
    synthetic calibration once; each detector takes its own deep copy.
    """

    def __set_name__(self, owner, name):
        self.cache_name = "_independent_fixture_" + name

    def __get__(self, instance, owner):
        if instance is None:
            return cap.Detector(deepcopy(owner._generated_calibration))
        # Tests in a class intentionally reuse the detector within one case,
        # e.g. incremental recognition or simulated movement.
        if self.cache_name not in instance.__dict__:
            instance.__dict__[self.cache_name] = cap.Detector(
                deepcopy(owner._generated_calibration))
        return instance.__dict__[self.cache_name]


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
        return Sample(self.cache[index], self.generation, round(20*self.clock.now), self.clock.now,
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


def scene(song, seed, *, long=False, shift=0):
    slot = 3 if song == 0 else 2
    im = title(frame(song, slot), seed, long=long, shift=shift)
    # An invented two-tone row body and text strip boundary, independent of
    # the thumbnail itself. The narrow light band above the title is present
    # only on a known, complete row.
    im.paste((205, 215, 220), (748, 960, 1044, 1002))
    return im


def add_adjacent(before, after, *, complete_row=True):
    result = before.copy()
    result.paste(after.crop((578, 884, 724, 972)), (578, 1058))
    result.paste(after.crop((648, 1002, 1056, 1044)), (648, 1176))
    if complete_row:
        result.paste((205, 215, 220), (748, 1134, 1044, 1176))
    return result


def neighbor(target, source, offset):
    """Place independent complete row art/title and non-selected structure."""
    result = target.copy()
    result.paste(source.crop((578,884,724,972)), (578,884+offset))
    result.paste(source.crop((648,1002,1056,1044)), (648,1002+offset))
    result.paste((205,215,220), (748,960+offset,1044,1002+offset))
    return result


def text(seed, width=479, gap=43):
    """Artificial variable-width, connected strokes, not real title pixels."""
    rng=np.random.default_rng(seed)
    row=np.zeros((14,width+gap),dtype=np.int16)
    x=3
    while x<width-7:
        w=int(rng.integers(3,7))
        height=int(rng.integers(8,13))
        top=int(rng.integers(0,3))
        y=top+height
        row[top:y,x:x+w]=rng.integers(95,140,(height,w))
        row[top+1:y-1,x+1:x+w-1]=140
        x+=w+int(rng.integers(2,7))
    return row


def window(period,width,phase,light=0):
    return np.clip(np.take(period,np.arange(phase,phase+width),axis=1,mode="wrap")+light,0,140)

SCHEDULES=((0,60),(20,80),(40,60))

SPEEDS=(3,4,5)


def phases(n, *, schedules=SCHEDULES, speeds=SPEEDS):
    return tuple(sum((k-offset)%period>=16 for k in range(1,n+1))*speed
                 for (offset,period),speed in zip(schedules,speeds))


def picture(song,slot,n,*,different_artist=False,different_title=False, include_rows=True,
            phase_fn=phases, frame_fn=frame, text_fn=text):
    image=frame_fn(song,slot)
    offsets=phase_fn(n)
    for i,(file,(x,y,r,b)) in enumerate(cap.TITLE_BOXES):
        bx,by,*_=cap.BOXES[file[:-4]]
        seed=(31,119,827)[i]+song*1013+(777 if different_artist and i==1
                                      or different_title and i in (0,2) else 0)
        period=text_fn(seed,(479,433,524)[i],(43,36,53)[i])
        strip=np.take(period,np.arange(offsets[i],offsets[i]+r-x),axis=1,mode="wrap")
        raw=Image.fromarray(np.asarray(np.clip(strip+70,0,255),dtype=np.uint8)).convert("RGB")
        image.paste(raw.resize((r-x,b-y),Image.Resampling.NEAREST),(bx+x,by+y))
    # Normal selected row structure; upper/below are provided by the live
    # source's actual current simulated list, not by expected labels.
    if include_rows:
        image.paste((205,215,220),(748,960,1044,1002))
    return image
