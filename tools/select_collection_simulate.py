"""Deterministic, generated-only two-song and folder traversal; no live input."""
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw
from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_propose_image import TAB_X


LEVELS = (demo.LEVELS, (3, 8, 14, None))



def shaded_cell(image, x, *, pack=False):
    """Clearly empty generated number panel with smooth shading and bevels."""
    x, y = 24+x, 1060
    if pack:
        for dx in range(54):
            v = 14+dx//2
            image.paste((v+8, v+3, v), (x+dx, y, x+dx+1, y+50))
        ImageDraw.Draw(image).polygon(
            [(x+53, y+49), (x+49, y+49), (x+53, y+41)], fill=(71, 68, 66))
    else:
        for dy in range(50):
            v = 22+dy//3
            image.paste((v, v+3, v+6), (x, y+dy, x+54, y+dy+1))
        pen = ImageDraw.Draw(image)
        pen.polygon([(x, y), (x+4, y), (x, y+8)], fill=(65, 65, 65))
        pen.polygon([(x+52, y), (x+53, y), (x+53, y+3)], fill=(62, 62, 62))


def shaded_folder(image, *, pack=False):
    """Separate all-song/pack synthetic backgrounds, not real game samples."""
    for tab in TAB_X:
        if pack:
            for dx in range(62):
                v = 24+dx//3
                image.paste((v+4,v,v+7), (24+tab+dx,1044,24+tab+dx+1,1056))
        else:
            for dy in range(12):
                v = 18+3*dy
                image.paste((v,v+7,v+10), (24+tab,1044+dy,24+tab+62,1045+dy))
    for dx in (47, 162, 276, 391):
        shaded_cell(image, dx, pack=pack)
    for top in (915,947):
        for dy in range(29):
            v = 10+2*dy if not pack else 62-dy
            image.paste((v,v,v), (150,top+dy,530,top+dy+1))
    if pack:
        # Three broad horizontal bands; all are empty (no badge text).
        image.paste((42,52,38), cap.BOXES["difficulty"])
        image.paste((101,119,63), (564,990,648,1011))
        image.paste((62,67,40), (564,1011,648,1044))
    else:
        image.paste((73,58,24), cap.BOXES["difficulty"])
        ImageDraw.Draw(image).polygon(
            [(564,1013),(648,1022),(648,1044),(564,1044)], fill=(138,108,44))

def frame(song=0, slot=0, *, folder=False, pack=False, shaded=False):
    """Artificial blocks/text strokes, not a real game screenshot."""
    image = Image.new("RGB", (1080, 1920))
    image.paste(demo.jacket(1 + song*17 + slot), (78, 225))
    title, right = demo.title_images(27 + song*64 + int(pack)*101)
    title.paste("black", (175, 0, title.width, title.height))
    right.paste("black", (190, 0, right.width, right.height))
    if not folder:
        levels = LEVELS[song]
        image.paste(demo.levels_image(levels, demo.SLOTS[slot]), (24, 1040))
        image.paste(demo.difficulty_image(demo.SLOTS[slot], levels[slot]), (564, 972))
        image.paste(title, (148, 912))
        if shaded and levels[3] is None:
            shaded_cell(image, 391, pack=pack)
    elif shaded:
        shaded_folder(image, pack=pack)
    image.paste(right, (648, 1002))
    for box in ((568, 867, 1050, 874), (568, 1046, 1050, 1053), (536, 893, 542, 1024),
                (105, 235, 436, 239), (88, 251, 92, 555), (449, 251, 453, 555)):
        image.paste("white", box)
    image.paste(image.crop((116, 263, 424, 450)).resize((146, 88)), (578, 884))
    return image


class Simulation:
    """Virtual sender at 100 Hz and an armed game window. No OS calls."""
    F8, F9 = 8, 9
    now = 0
    song = 0
    armed = False

    def __init__(self, slot=0, reverse=False, *, pack=False, shaded=False):
        self.slot, self.reverse = slot, reverse
        self.pack, self.shaded = pack, shaded
        self.keys = []
        self.cache = {}

    def sleep(self, duration):
        self.now = round(self.now + duration, 6)

    def pressed(self, key):
        return key == self.F8 and .1 <= self.now < .15

    def arm(self):
        self.armed = True

    def disarm(self):
        self.armed = False

    def check(self):
        assert self.armed

    def tap(self, key):
        self.keys.append(key)
        if key == "DOWN":
            self.song += 1
        else:
            self.slot = self.selected + (1 if (key == "RIGHT") != self.reverse else -1)

    @property
    def selected(self):
        return min(self.slot, 2) if self.song == 1 else self.slot

    def poll(self):
        from tools.select_collection import Sample
        index = self.song, self.selected
        if index not in self.cache:
            self.cache[index] = frame(*index, folder=self.song >= 2, pack=self.pack, shaded=self.shaded)
        seq = int(self.now * 100 + 1e-6)
        return Sample(self.cache[index], 1, seq, seq / 100, True)


def traversal(detector, catalog, mode="all", count=2, reverse=False, *, pack=False, shaded=False, log=print):
    from tools.select_collection import Recorder, run_auto
    from types import SimpleNamespace
    game = Simulation(reverse=reverse, pack=pack, shaded=shaded)
    recorder = Recorder(catalog, mode, "simulate", log=log)
    run_auto(game, detector, recorder, game, mode=mode, count=count, reverse=reverse,
             clock=lambda: game.now, sleep=game.sleep, log=log)
    return SimpleNamespace(**catalog.progress["metrics"]), game.keys


def simulate(mode, count, reverse=False):
    print("[SIMULATE] 2人工曲とフォルダ境界。実キー・実画像・ネットワークなし。", flush=True)
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        demo.calibration(base)
        detector = cap.Detector(cap.load_calibration(base / "calibration.json"))
        with cap.Catalog(base / "captures") as catalog:
            walk, keys = traversal(detector, catalog, mode, count, reverse, shaded=True)
            print(f"reason={walk.reason} songs={walk.songs} captures={walk.saved} "
                  f"duplicates={walk.duplicates} simulated_keys={keys}")
            return 0
