"""Audit the packaged Windows validation ZIP before publication."""
from hashlib import sha256
import io
from pathlib import Path, PurePosixPath
import re
import struct
import sys
from zipfile import ZipFile

if not __debug__:
    raise RuntimeError("Do not run the artifact audit with Python assertions disabled")

outer = Path(sys.argv[1])
sha = sys.argv[2]
expected_digest = sys.argv[3] if len(sys.argv) > 3 else ""
if expected_digest:
    with outer.open("rb") as f:
        from hashlib import file_digest
        assert "sha256:" + file_digest(f, "sha256").hexdigest() == expected_digest
denied = re.compile(r"^\.env($|\.)|^(?:portal_secret|params_secret|credentials|credentials_encrypted|jacket_webhooks)\.|^config\.json$|\.(?:db|sqlite|sqlite3)(?:-(?:wal|shm|journal))?$|\.(?:log|jsonl)$", re.I)
forbidden = []
def check_members(z, depth=0):
    names = []
    for f in z.infolist():
        n = PurePosixPath(f.filename.replace("\\", "/"))
        assert not n.is_absolute() and ".." not in n.parts, "unexpected ZIP path"
        assert not any(":" in p for p in n.parts), "unexpected drive path"
        if f.is_dir():
            continue
        if denied.search(n.name) or any(p.casefold() in {"logs","sdvx-captures"} for p in n.parts[:-1]):
            forbidden.append(str(n))
        names.append(str(n))
        if depth < 2 and n.suffix.casefold() == ".zip":
            assert f.file_size <= 512 * 2**20, "unexpected nested ZIP size"
            with ZipFile(io.BytesIO(z.read(f))) as nested:
                check_members(nested, depth+1)
    assert len(names) == len(set(n.casefold() for n in names)), "duplicate case-insensitive paths"
    return names

with ZipFile(outer) as z:
    members = [f for f in z.infolist() if not f.is_dir()]
    if len(members) == 1 and PurePosixPath(members[0].filename).name == "sdvx_helper_win64_validation.zip":
        data = z.read(members[0])
    else:
        data = None
with ZipFile(io.BytesIO(data) if data is not None else outer) as app:
    names = check_members(app)
    assert not forbidden, f"unexpected names matching private data policy: {len(forbidden)}"
    assert app.testzip() is None, "CRC error"
    byname = {}
    for item in app.infolist():
        path = PurePosixPath(item.filename.replace(chr(92), "/"))
        if not item.is_dir() and len(path.parts) <= 2:
            byname[path.name] = item.filename
    rev = app.read(byname["validation-revision.txt"]).decode("ascii").strip()
    assert rev == sha, "artifact revision mismatch"
    profile = app.read(byname["validation-profile.json"])
    assert sha256(profile).hexdigest() == "80d562f9f95e2780debacfdbd43ca5dde967402d0d0b281f834be9d68ced6350"
    with app.open(byname["sdvx_helper.exe"]) as exe:
        header = exe.read(64)
        assert header[:2] == b"MZ"
        exe.seek(struct.unpack_from("<I", header, 60)[0])
        assert exe.read(6) == b"PE\0\0\x64\x86", "not a Windows x64 PE executable"
    print(f"Artifact verification passed: revision={rev}; Windows x64 PE; "
          f"{len(names)} files; calibration SHA-256 matches; no credential, "
          "personal configuration, database or log paths (including nested ZIPs); ZIP CRCs pass")
    from hashlib import file_digest
    with outer.open("rb") as stream:
        print("Verified archive SHA-256: " + file_digest(stream, "sha256").hexdigest())
