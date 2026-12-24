"""Reversible representation of a distributable Portal client value.

Anyone with the ZIP can recover the value. CRC32 detects accidental damage only.
Never put a user token or a credential requiring secrecy in this resource.
"""
from base64 import b64decode, b64encode
from binascii import crc32
from pathlib import Path
from stat import S_ISREG

CLIENT_FILE = "portal-client.dat"
MAX_SIZE = 8192
_PREFIX = b"SDVX-PORTAL\x01"


def encode_client(value: str) -> bytes:
    if not value or value.strip() != value or not value.isprintable():
        raise ValueError("Missing or invalid distributable Portal value")
    data = value.encode("utf-8")
    if len(data) > 4096:
        raise ValueError("Portal client value too long")
    return _PREFIX + crc32(data).to_bytes(4, "big") + b64encode(data)


def decode_client(blob: bytes) -> str:
    if len(blob) > MAX_SIZE or not blob.startswith(_PREFIX):
        raise ValueError("Invalid Portal resource")
    try:
        value = b64decode(blob[len(_PREFIX) + 4:], validate=True).decode("utf-8")
        if encode_client(value) == blob:
            return value
    except ValueError:
        pass
    raise ValueError("Invalid Portal resource")


def read_client(app: Path, *, missing_ok: bool = False) -> str | None:
    path = app / CLIENT_FILE
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    # An existing directory, symlink (even a broken one), or unreadable
    # resource is not an absent validation-build resource.
    if not S_ISREG(mode):
        raise ValueError("Invalid Portal resource file")
    with path.open("rb") as source:
        return decode_client(source.read(MAX_SIZE + 1))
