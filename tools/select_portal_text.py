"""Display-only text helpers for the offline selection tools.

Identity, catalogue hashes, approval state and file formats always use the
original master/proposal strings. These helpers are intentionally not imported
by the runtime, the catalogue or any serializer.
"""
from functools import lru_cache
from html.entities import html5
import re

_REFERENCE = re.compile(r"&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);")


def _expand(match):
    original = match.group()
    name = original[1:]
    if not name.startswith("#"):
        # html5 includes some historical alternatives without a semicolon;
        # look up the FULL matched name, including the semicolon.
        return html5.get(name, original)
    number = name[1:-1]
    base = 10
    if number.startswith(("x", "X")):
        base, number = 16, number[1:]
    number = number.lstrip("0") or "0"
    if len(number) > (6 if base == 16 else 7):
        return original
    cp = int(number, base)
    # Reject invalid scalar positions and noncharacters, as well as invalid
    # HTML numeric controls. Never use replacement characters or Windows-1252
    # remapping, which would conceal the original invalid reference.
    if (cp == 0 or cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF
            or 0xFDD0 <= cp <= 0xFDEF or (cp & 0xFFFF) in (0xFFFE, 0xFFFF)
            or cp < 0x20 and cp not in (9, 10, 12, 13)
            or 0x7F <= cp <= 0x9F):
        return original
    return chr(cp)


@lru_cache(maxsize=8192)
def portal_display(value: str) -> str:
    """Expand only complete, recognized references in one pass, as plain text."""
    if "&" not in value:
        return value
    return _REFERENCE.sub(_expand, value)


def master_artist(master, song):
    if master is None:
        return ""
    row = master.get("titles", {}).get(song, ())
    return row[1] if len(row) > 1 and isinstance(row[1], str) else ""


def portal_search_text(*values) -> str:
    """Ephemeral search text; keep original AND visible text searchable.

    Never use this as a key, group id or title to save. Casefold belongs to the
    query operation, not to the display or source values.
    """
    raw = [str(value) for value in values]
    return (" ".join(raw) + " " + " ".join(portal_display(value) for value in raw)).casefold()
