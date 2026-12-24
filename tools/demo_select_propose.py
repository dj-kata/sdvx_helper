"""Generate a completely synthetic, local PR 4 example (no real game images).

This fixture intentionally implements the image geometry independently of the
proposal tool. It may be used both by reviewers and by regression tests.
"""
import argparse
import json
import random
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageDraw

SLOTS = ("nov", "adv", "exh", "APPEND")
SLOT_SUFFIX = ("novice", "advanced", "exhaust", "maximum")
LEVELS = (3, 8, 14, 17)
DIGITS = (
    ("01110", "11011", "11011", "11011", "11011", "11011", "01110"),
    ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    ("10010", "10010", "10010", "11111", "00010", "00010", "00010"),
    ("11111", "10000", "10000", "11110", "00001", "00001", "11110"),
    ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def chart_key(song, slot):
    return sha256((song + SLOT_SUFFIX[SLOTS.index(slot)]).encode()).hexdigest()


def ahash(image, box, size):
    """Independent reference calculation; do not import either proposal hash."""
    samples = image.crop(box).convert("L").resize((size, size), Image.Resampling.LANCZOS).tobytes()
    total = sum(samples)
    bits = "".join("1" if pixel * len(samples) > total else "0" for pixel in samples)
    return f"{int(bits, 2):0{size * size // 4}x}"


def old_hash(image):
    return ahash(image, (16, 17, 368, 369), 8)


def new_hash(image):
    return ahash(image, (59, 36, 339, 316), 16)


def jacket(seed):
    """Random block art, deliberately unlike song jackets or a game capture."""
    rng = random.Random(seed)
    image = Image.new("RGB", (384, 384))
    pen = ImageDraw.Draw(image)
    for y in range(12):
        for x in range(12):
            color = rng.randrange(3) * 100 + 25
            pen.rectangle((x * 32, y * 32, x * 32 + 31, y * 32 + 31), fill=(color,) * 3)
    return image


def draw_digit(draw, x, y, digit):
    for dy, row in enumerate(DIGITS[digit]):
        for dx, value in enumerate(row):
            if value == "1":
                draw.rectangle((x + dx * 4, y + dy * 4, x + dx * 4 + 3, y + dy * 4 + 3), fill="white")


def levels_image(levels, selected):
    image = Image.new("RGB", (488, 112))
    pen = ImageDraw.Draw(image)
    start = (44, 158, 273, 387)[SLOTS.index(selected)]
    pen.rectangle((start, 4, start + 61, 14), fill="white")
    for x, number in zip((47, 162, 276, 391), levels, strict=True):
        if number is not None:
            draw_digit(pen, x + 3, 31, number // 10)
            draw_digit(pen, x + 30, 31, number % 10)
    return image


def text_marks(draw, box, seed):
    """Synthetic raster glyph-like marks, fixed positions with no text/font dependency."""
    x0, y0, x1, y1 = box
    rng = random.Random(seed)
    for y in range(y0 + 3, y1 - 5, 5):
        for x in range(x0 + 4, x1 - 5, 8):
            if rng.randrange(4) == 0:
                draw.rectangle((x, y, x + 4, y + 2), fill="white")


def title_images(seed):
    left = Image.new("RGB", (384, 68))
    right = Image.new("RGB", (408, 42))
    pen = ImageDraw.Draw(left)
    text_marks(pen, (2, 3, 382, 31), seed)
    text_marks(pen, (2, 35, 382, 64), seed + 1000)
    text_marks(ImageDraw.Draw(right), (2, 5, 406, 35), seed + 2000)
    return left, right


def difficulty_image(slot, level, background=(0, 0, 0), *, variant=0):
    image = Image.new("RGB", (84, 72), background)
    pen = ImageDraw.Draw(image)
    # Two independently variable glyph regions. No template depends on
    # the combination of level and slot; the background is not evidence.
    draw_digit(pen, 20, 9, level // 10)
    draw_digit(pen, 45, 9, level % 10)
    start = 8 + 16 * SLOTS.index(slot)
    for x in range(start, start + 16, 4):
        pen.rectangle((x, 52 + 3 * variant, x + 2, 61), fill="white")
    return image


def capture(root, source, image, slot, levels=LEVELS, title_seed=27, meta=None):
    folder = root / source
    folder.mkdir(parents=True)
    image.save(folder / "jacket.png")
    levels_image(levels, slot).save(folder / "levels.png")
    difficulty_image(slot, levels[SLOTS.index(slot)] or 0).save(folder / "difficulty.png")
    title, right = title_images(title_seed)
    title.save(folder / "title.png")
    right.save(folder / "title_right.png")
    if meta is not None:
        write_json(folder / "meta.json", meta)
    return folder


def calibration(base):
    reference = base / "reference"
    reference.mkdir()
    digits = {}
    right = []
    for digit in range(10):
        name = f"digit_{digit}.png"
        levels_image((digit, None, None, None), "nov").save(reference / name)
        digits[str(digit)] = [{"image": f"reference/{name}", "slot": "nov", "position": "ones"}]
    for slot, level in zip(SLOTS, LEVELS, strict=True):
        name = f"right_{slot}.png"
        difficulty_image(slot, level).save(reference / name)
        right.append({"image": f"reference/{name}", "slot": slot, "level": level})
    write_json(base / "calibration.json", {"digits": digits, "right": right})


def generate(base):
    """Make only fixtures, rejecting an existing nonempty or linked destination."""
    base = Path(base).absolute()
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
           for p in (base, *base.parents)):
        raise ValueError("Linked demo destination is not allowed")
    if base.exists() and (not base.is_dir() or any(base.iterdir())):
        raise ValueError("Use a new empty demo directory")
    base.mkdir(parents=True, exist_ok=True)
    root = base / "captures"
    root.mkdir()
    calibration(base)
    # Each of 4 A jackets is a different synthetic drawing. Only NOV is
    # registered in legacy. B and D have old hashes in all slots; C has none.
    images = {}
    hashes = []
    seed = 11
    for label in ("A", "B", "C", "D"):
        for slot in SLOTS:
            for _ in range(1000):
                image = jacket(seed)
                seed += 1
                h = int(old_hash(image), 16)
                h16 = int(new_hash(image), 16)
                # Keep an independent, guaranteed-sensitive ROI probe in the
                # actual demo (regardless of the installed Pillow version).
                if (label, slot) in {("B", "nov"), ("C", "nov"), ("C", "adv")}:
                    if h == int(ahash(image, (17, 17, 369, 369), 8), 16):
                        continue
                if h and h16 and all((h ^ other).bit_count() >= 18 and
                                     (h16 ^ other16).bit_count() > 16
                                     for other, other16 in hashes):
                    break
            else:
                raise RuntimeError("Could not construct distinct synthetic jacket")
            images[label, slot] = image
            hashes.append((h, h16))
    # Master songs are deliberately made distinct, except for equal levels.
    master = {
        "titles": {label: [f"Synthetic {label}", f"Artist {label}", "", *LEVELS]
                   for label in ("A", "B", "C", "D")},
        "jacket": {slot: {label: old_hash(images[label, slot])
                         for label in ("B", "D")}
                   for slot in SLOTS},
    }
    master["jacket"]["nov"]["A"] = old_hash(images["A", "nov"])
    write_json(base / "master.json", master)
    for label, slots, title_seed in (("A", SLOTS, 27), ("B", ("nov",), 42),
                                      ("C", ("nov", "adv"), 58)):
        for slot in slots:
            capture(root, f"chart_{label}_{slot}", images[label, slot],
                    slot, title_seed=title_seed)
    capture(root, "chart_transition", jacket(900), "nov",
            title_seed=999, meta={"transition": True})
    folder = capture(root, "chart_missing", jacket(901), "nov", title_seed=1001)
    (folder / "title_right.png").unlink()
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    args = parser.parse_args()
    generate(args.base)
    base = args.base
    print(f'python -m tools.select_propose "{base / "captures"}" "{base / "proposals"}" '
          f'--calibration "{base / "calibration.json"}" --synthetic-master "{base / "master.json"}"')


if __name__ == "__main__":
    main()
