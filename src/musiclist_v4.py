"""One bounded, reproducible master. Digests check consistency, not authorship."""
import bz2
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import pickle
import pickletools
import re
import struct
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZipInfo, ZIP_STORED

from src.select_addon import SLOTS, catalog, exception_conflicts, exception_errors, parse, require, unique, validate

# Publish-time inspection uses only the standard library. Freeze the wire identifier.
ALGORITHM = "select_ahash16_v1"

V3, ADDON, APPROVAL, MANIFEST = "musiclistv3.sdvxh", "addon.json", "approval.json", "manifest.json"
MIB = 1024 * 1024
MAX_BYTES = 8 * MIB
LIMITS = {V3: 2 * MIB, ADDON: 5 * MIB, APPROVAL: 65536, MANIFEST: 8192}
MAX_RAW = 8 * MIB


def digest(payload):
    return sha256(payload).hexdigest()


def bounded(path, limit=MAX_BYTES):
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, "file size limit")
    return data


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    f = NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class _PrimitiveReader(pickle.Unpickler):
    def find_class(self, module, name):
        raise ValueError("global forbidden")

    def persistent_load(self, pid):
        raise ValueError("persistent ID forbidden")


def decode_master(payload):
    decoder = bz2.BZ2Decompressor()
    raw = decoder.decompress(payload, max_length=MAX_RAW + 1)
    require(len(raw) <= MAX_RAW and decoder.eof and not decoder.unused_data, "bz2 size or framing")
    # Reject extensions, persistent IDs, constructors and sparse memo writes
    # before the unpickler sees them. Only the primitive v3 vocabulary.
    allowed = {"PROTO", "FRAME", "EMPTY_DICT", "EMPTY_LIST", "MEMOIZE",
               "SHORT_BINUNICODE", "BINUNICODE", "MARK", "SETITEMS", "SETITEM",
               "BININT1", "BININT2", "NONE", "BINGET", "LONG_BINGET",
               "APPEND", "APPENDS", "STOP"}
    frame_end = 0
    for i, (op, arg, pos) in enumerate(pickletools.genops(raw)):
        require(i < 500000 and op.name in allowed, "unexpected pickle protocol")
        if frame_end and pos >= frame_end:
            require(pos == frame_end, "split pickle frame")
            frame_end = 0
        if op.name == "FRAME":
            require(not frame_end and 0 < arg <= len(raw) - pos - 9, "pickle frame")
            frame_end = pos + 9 + arg
        if isinstance(arg, str):
            require(len(arg) <= 2048, "text limit")
        if op.name == "STOP":
            require(pos + 1 == len(raw), "pickle trailing bytes")
    db = _PrimitiveReader(BytesIO(raw)).load()
    require(isinstance(db, dict) and {"titles", "jacket"} <= db.keys(), "master structure")
    titles = db["titles"]
    require(isinstance(titles, dict) and 0 < len(titles) <= 30000, "titles")
    for song, row in titles.items():
        require(isinstance(song, str) and song and isinstance(row, list) and len(row) in (7, 8)
                and all(isinstance(x, str) for x in row[:3] + row[7:])
                and all(x is None or (type(x) is int and 0 <= x <= 20) for x in row[3:7]), "song fields")
    jackets = db["jacket"]
    require(isinstance(jackets, dict) and jackets.keys() == SLOTS.keys()
            and all(isinstance(slot, dict) and slot for slot in jackets.values()), "missing 8x8 slot")
    for name, section in db.items():
        if name == "titles":
            continue
        require(isinstance(section, dict), "master section")
        if name in ("jacket", "info"):
            require(section.keys() <= SLOTS.keys(), "unknown slot")
            for hashes in section.values():
                # Two historical EXH cells contain a trailing newline.
                require(isinstance(hashes, dict) and all(k in titles and isinstance(v, str)
                        and re.fullmatch(r"[0-9a-fA-F]{16}\n?", v) for k, v in hashes.items()), "8x8 cells")
        else:
            require(isinstance(name, str) and re.fullmatch(r"gradeS_lv[0-9]+", name)
                    and all(isinstance(k, str) and isinstance(v, str) for k, v in section.items()), "grade")
    return db


def _manifest(parts):
    files = {k: {"size": len(v), "sha256": digest(v)} for k, v in parts.items()}
    return json.dumps({"format": "sdvx-helper-musiclist", "version": 4, "files": files},
                      sort_keys=True, separators=(",", ":")).encode()


def encode(v3, addon, approval=b"null"):
    parts = {V3: v3, ADDON: addon, APPROVAL: approval}
    parts[MANIFEST] = _manifest(parts)
    stream = BytesIO()
    with ZipFile(stream, "w", allowZip64=False) as archive:
        for name, data in parts.items():
            require(len(data) <= LIMITS[name], "member size limit")
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_STORED)
    return stream.getvalue()


@dataclass(frozen=True)
class Bundle:
    sha: str
    v3: bytes
    addon: bytes
    master: dict
    counts: dict
    exceptions: int
    approval_raw: bytes
    approval: dict | None


def _finite(token):
    number = float(token)
    require(math.isfinite(number), "nonfinite approval value")
    return number


def verify(payload):
    require(22 <= len(payload) <= MAX_BYTES and payload[-22:-18] == b"PK\x05\x06"
            and struct.unpack_from("<HH", payload, len(payload)-14) == (4, 4)
            and struct.unpack_from("<I", payload, len(payload)-10)[0] < 1024, "ZIP envelope")
    with ZipFile(BytesIO(payload)) as archive:
        require(archive.namelist() == list(LIMITS), "ZIP entries")
        parts = {}
        for entry in archive.infolist():
            require(entry.compress_type == ZIP_STORED and
                    entry.compress_size == entry.file_size <= LIMITS[entry.filename], "ZIP bounds")
            parts[entry.filename] = archive.read(entry)
    require(parts.pop(MANIFEST) == _manifest(parts), "manifest / digest mismatch")
    # Transport only: preserve source bytes; never infer authorisation here.
    approval_raw = parts[APPROVAL]
    approval = json.loads(approval_raw.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=_finite, parse_float=_finite)
    require(approval is None or isinstance(approval, dict), "approval type")
    v3, addon = parts[V3], parts[ADDON]
    require(encode(v3, addon, approval_raw) == payload, "noncanonical ZIP")
    db = decode_master(v3)
    charts = catalog(db["titles"])
    data = parse(addon)
    require(isinstance(data, dict) and isinstance(data.get("normal"), dict)
            and isinstance(data.get("exceptions"), dict), "addon structure")
    validate(data, dict(master=digest(v3), version="1", algorithm=ALGORITHM, screen="select"), charts)
    require(data["normal"], "empty distribution index")
    groups = data["exceptions"]
    require(not exception_errors("select", groups), "conflicting exceptions")
    owners = {}
    counts = Counter()
    for key, value in data["normal"].items():
        chart = charts[key]
        require(owners.setdefault(value, chart["song"]) == chart["song"], "ambiguous normal")
        counts[chart["slot"]] += 1
    collision = next(exception_conflicts(data["normal"].items(), groups), None)
    require(not collision, f"normal overlaps exception: {collision}")
    return Bundle(digest(payload), v3, addon, db, dict(counts), len(groups), approval_raw, approval)
