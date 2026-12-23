"""Pure select_ahash16_v1 calculations. No application state."""

from PIL import Image

ALGORITHM = "select_ahash16_v1"
ORIGINS = {(384, 384): (17, 18), (1080, 1920): (95, 243)}


def region(size):
    x, y = ORIGINS[size]
    return tuple(
        origin + (350 * percent + 50) // 100
        for origin, percent in zip((x, y, x, y), (12, 5, 92, 85))
    )


def pack(pixels):
    if len(pixels) != 256:
        raise ValueError("expected 256 luminances")
    total = sum(pixels)
    value = 0
    for pixel in pixels:
        value = (value << 1) | (pixel * 256 > total)
    return value


def select_hash(image: Image.Image) -> int:
    if image.size not in ORIGINS:
        raise ValueError("expected upright screen or collected jacket")
    gray = image.crop(region(image.size)).convert("RGB").convert("L")
    return pack(gray.resize((16, 16), Image.Resampling.LANCZOS).tobytes())


def registration_hash(image: Image.Image) -> str:
    if image.size != (384, 384):
        raise ValueError("expected 384x384 jacket")
    value = select_hash(image)
    if not value:
        raise ValueError("flat jacket")
    return value.to_bytes(32, "big").hex()
