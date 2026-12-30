"""Explicit local capture-only materials, never ordinary chart_* inputs.

The storage namespace, names and schema are deliberately different from PR4
chart directories. A missing flag must not turn material into a normal source.
The caller holds the same Catalog lock used by ordinary collection.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import uuid
import time

from PIL import Image

from src.select_addon import parse
from tools import select_propose as proposal
from tools import select_collection_capture as cap
from tools.select_capture import capture_digest
from tools.select_collection_route import SLOTS, Win, guard


MANUAL_DIR = cap.MANUAL_CAPTURE_DIR
MANUAL_SCHEMA = "sdvx-select-manual-capture-v1"
MANUAL_NAMES = {key+".png": "capture-"+key+".png" for key in cap.BOXES}
META_NAME = "capture.json"
PROGRESS_NAME = "capture-only-progress.json"
NAME_PATTERN = cap.MANUAL_CAPTURE_NAME
META_KEYS = {"schema", "captured_at", "capture_id", "previous_capture",
             "capture_order", "reference_size", "boxes_ltrb", "source",
             "observed_slot", "observed_levels", "identity_ready", "reason",
             "stable", "transition", "png_digest"}
SOURCE_KEYS = {"method", "geometry", "capture_region", "generation", "sequence",
               "at", "first_at", "stable_frames", "stable_ms"}


def _path_parts(folder, root):
    return Path(folder).relative_to(root).parts


def is_manual_path(folder, root):
    """Recognize misplaced reserved paths too, so they cannot be normal."""
    parts = _path_parts(folder, root)
    return any(p.casefold() == MANUAL_DIR or p.casefold().startswith("capture_")
               for p in parts)


def discover_manual(root):
    """Enumerate potential records, including malformed/misplaced paths."""
    root = proposal.safe_path(root)
    found = []
    def onerror(exc):
        raise exc
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        parent = Path(directory)
        for name in sorted(files):
            path = parent/name
            if (parent.name.casefold() == MANUAL_DIR or
                    name.casefold() == MANUAL_DIR or name.casefold().startswith("capture_")):
                found.append(path)
        for name in sorted(dirs[:]):
            path = parent/name
            linked = proposal.is_link(path.lstat())
            if (parent.name.casefold() == MANUAL_DIR or
                    name.casefold().startswith("capture_")):
                found.append(path)
                dirs.remove(name)
            elif name.casefold() == MANUAL_DIR:
                if linked or parent != root or name != MANUAL_DIR:
                    found.append(path)
                    dirs.remove(name)
            elif linked:
                dirs.remove(name)
    return sorted(set(found), key=lambda p: p.relative_to(root).as_posix())


manual_paths = discover_manual


def _id(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _snapshot(folder, expected):
    entries = {p.name for p in folder.iterdir()}
    if entries != expected:
        raise ValueError("capture-only file set missing, changed or unexpected")
    result = [_id(folder.lstat())]
    for name in sorted(expected):
        st = (folder/name).lstat()
        if (proposal.is_link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1):
            raise ValueError("capture-only linked or nonordinary file")
        result.append(_id(st))
    return tuple(result)


def _integer(value, low, high=None):
    return type(value) is int and value >= low and (high is None or value <= high)


def _time_value(v):
    return type(v) in (int, float) and 0 <= v <= 10**15 and math.isfinite(v)


def _generation(v):
    return ((isinstance(v, str) and 0 < len(v) <= 300 and not any(ord(c) < 32 for c in v))
            or _integer(v, 0)
            or (isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)
                and _generation(v[0]) and _integer(v[1], 0)))


def _validate_meta(meta, expected_name):
    if not isinstance(meta, dict) or set(meta) != META_KEYS or meta["schema"] != MANUAL_SCHEMA:
        raise ValueError("unsupported capture-only schema or metadata fields")
    if (meta["capture_id"] != expected_name or not NAME_PATTERN.fullmatch(expected_name)
            or not _integer(meta["capture_order"], 1, 2**63-1)):
        raise ValueError("invalid capture-only identity/order")
    previous = meta["previous_capture"]
    if (previous is not None and (not isinstance(previous, str) or not NAME_PATTERN.fullmatch(previous)
                                 or previous == expected_name)):
        raise ValueError("invalid capture-only previous capture")
    try:
        stamp = datetime.fromisoformat(meta["captured_at"])
        if stamp.utcoffset() is None:
            raise ValueError("capture time must have timezone")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid capture-only timestamp") from exc
    if (meta["reference_size"] != list(cap.SIZE)
            or meta["boxes_ltrb"] != {k:list(b) for k,b in cap.BOXES.items()}
            or meta["stable"] is not True or meta["transition"] is not False
            or type(meta["identity_ready"]) is not bool
            or not isinstance(meta["reason"], str) or not 0 < len(meta["reason"]) <= 400
            or any(ord(c) < 32 for c in meta["reason"])
            or not isinstance(meta["png_digest"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", meta["png_digest"])):
        raise ValueError("invalid capture-only evidence metadata")
    source = meta["source"]
    if (not isinstance(source, dict) or set(source) != SOURCE_KEYS
            or source["method"] != "spout" or not _generation(source["generation"])
            or not _integer(source["sequence"], 0)
            or not _time_value(source["at"]) or not _time_value(source["first_at"])
            or source["at"] < source["first_at"]
            or not _integer(source["stable_frames"], 3)
            or not _integer(source["stable_ms"], 300)
            or abs(source["stable_ms"]-round((source["at"]-source["first_at"])*1000)) > 1):
        raise ValueError("invalid capture-only source stability")
    geo = source["geometry"]
    def coords(v, n):
        return isinstance(v, list) and len(v) == n and all(type(x) is int for x in v)
    if (not isinstance(geo, list) or len(geo) != 4 or not coords(geo[0],2)
            or min(geo[0]) < 320 or not coords(geo[1],4) or type(geo[2]) is not bool
            or type(geo[3]) is not int or geo[3] not in cap.TURN
            or tuple(geo[1]) != cap.centered(geo[0], geo[3] in (90,270))
            or min(geo[1][2]-geo[1][0], geo[1][3]-geo[1][1]) < 320):
        raise ValueError("invalid capture-only geometry")
    region = source["capture_region"]
    if region is not None and (not coords(region,4) or min(region[:2]) < 0
                               or region[2:] != geo[0]):
        raise ValueError("invalid capture-only region")
    slot, levels = meta["observed_slot"], meta["observed_levels"]
    if (slot not in SLOTS or not isinstance(levels,list) or len(levels) != 4
            or any(not _integer(v,1,20) for v in levels[:3])
            or levels[3] is not None and not _integer(levels[3],1,20)
            or levels[SLOTS.index(slot)] is None):
        raise ValueError("invalid capture-only slot/levels")
    return meta


def _read_manual_record(folder, expected_name):
    folder = proposal.safe_path(folder)
    if not folder.is_dir():
        raise ValueError("capture-only record is not a directory")
    expected = set(MANUAL_NAMES.values()) | {META_NAME}
    before = _snapshot(folder, expected)
    raw = proposal.read_bytes(folder/META_NAME, proposal.MAX_JSON_BYTES)
    meta = _validate_meta(parse(raw), expected_name)
    payloads = {name: proposal.read_bytes(folder/dest, proposal.MAX_PNG_BYTES)
                for name,dest in MANUAL_NAMES.items()}
    if capture_digest(sorted(payloads.items())) != meta["png_digest"]:
        raise ValueError("capture-only image digest mismatch")
    parts = {}
    for k,(x,y,r,b) in cap.BOXES.items():
        payload = payloads[k+".png"]
        with Image.open(BytesIO(payload)) as check:
            if check.mode != "RGB":
                raise ValueError("capture-only crop is not original RGB")
        parts[k] = proposal.decode_png(payload,(r-x,b-y))
    if cap.tab_measure(parts["levels"])[0] != meta["observed_slot"]:
        raise ValueError("capture-only selected tab mismatch")
    if _snapshot(folder, expected) != before or proposal.read_bytes(folder/META_NAME, proposal.MAX_JSON_BYTES) != raw:
        raise ValueError("capture-only record changed during read")
    return parts,meta,payloads,raw


def read_manual_record(folder):
    folder = Path(folder)
    if folder.parent.name != MANUAL_DIR or not NAME_PATTERN.fullmatch(folder.name):
        raise ValueError("capture-only record outside reserved namespace")
    return _read_manual_record(folder, folder.name)


read_manual = read_manual_record


def manual_order_issues(records):
    """Local order/link warnings, never evidence of same song or coverage."""
    records = list(records)
    by_name = {path.name:meta for path,meta in records}
    by_order = {}
    for path,meta in records:
        by_order.setdefault(meta["capture_order"],[]).append(path)
    reasons = {}
    for path,meta in records:
        found = []
        order = meta["capture_order"]
        previous = meta["previous_capture"]
        if len(by_order[order]) != 1:
            found.append("duplicate_capture_order")
        if previous is not None:
            prior = by_name.get(previous)
            if order == 1:
                found.append("previous_capture_order_inconsistent")
            elif prior is None:
                found.append("previous_capture_missing")
            elif prior["capture_order"] >= order:
                found.append("previous_capture_order_inconsistent")
        elif order != 1:
            found.append("previous_capture_unknown")
        if found:
            reasons[path] = tuple(found)
    return reasons


class ManualCaptureStore:
    """Store only manual-link material; never update ordinary Catalog coverage."""
    def __init__(self, catalog, *, log=print):
        self.catalog, self.log = catalog, log
        self.root = catalog.root/MANUAL_DIR
        catalog._check()
        proposal.safe_path(self.root, missing=True)
        self.root.mkdir(exist_ok=True)
        if not self.root.is_dir():
            raise ValueError("capture-only namespace is not a directory")
        self._root_id = cap._file_id(self.root.stat())
        self.records = []
        self.index = {}
        self.saved = self.duplicates = 0
        self.latest = None
        self.last_observed = None
        self.issues = 0
        verified = []
        for path in discover_manual(catalog.root):
            try:
                if path.parent != self.root:
                    raise ValueError("capture-only record misplaced")
                parts,meta,_,raw = read_manual_record(path)
                key = (cap.crop_digest(parts), meta["observed_slot"], tuple(meta["observed_levels"]))
                verified.append((path,meta,key,sha256(raw).digest()))
                self.records.append((meta["capture_order"], path.name))
            except (OSError,ValueError,TypeError,KeyError,Image.DecompressionBombError,SyntaxError,EOFError) as exc:
                self.issues += 1
                log(f"[CAPTURE_ONLY WARN] {path.name}: {exc}")
        order_warnings = manual_order_issues((p,m) for p,m,_,_ in verified)
        for path,meta,key,meta_hash in verified:
            warnings = order_warnings.get(path,())
            if warnings:
                self.issues += 1
                log(f"[CAPTURE_ONLY WARN] {path.name}: local provenance {', '.join(warnings)}")
            # A missing earlier file is not a contradiction about this frame.
            # Contradictory order metadata must not suppress a new capture.
            if not any(w in warnings for w in ("duplicate_capture_order","previous_capture_order_inconsistent")):
                self.index.setdefault(key,[]).append((path,meta_hash))
        if self.records:
            order = max(x[0] for x in self.records)
            candidates = [x[1] for x in self.records if x[0] == order]
            self.latest = (order,candidates[0] if len(candidates) == 1 else None)
        log(f"[CAPTURE_ONLY] manual materials={len(self.records)} invalid={self.issues}; assignment separate")

    def _check(self):
        self.catalog._check()
        if cap._file_id(proposal.safe_path(self.root).stat()) != self._root_id:
            raise ValueError("capture-only namespace changed")

    def record(self, evidence, *, sample, window, region=None,
               check=lambda: None, commit_check=lambda: None):
        self._check()
        # Only an explicit E evidence, never a fabricated legacy song.
        from tools.select_collection_e import FrameEvidence, ManualCaptureWindow
        guard(isinstance(window,ManualCaptureWindow) and window.accepted is evidence
              and window.generation == sample.generation and window.sequence == sample.sequence
              and window.last == sample.at and not window.failed,
              "capture-only evidence is not the current accepted acquisition")
        check()
        first_at,stable_frames = window.start,window.count
        guard(isinstance(evidence,FrameEvidence) and evidence.quality_ready
              and evidence.slot in range(4) and evidence.parts is not None,
              "capture-only evidence not verified")
        guard(evidence.eligible, "capture-only eligibility missing")
        guard(sample.sender_new is True and _time_value(first_at)
              and _integer(stable_frames,3) and sample.at >= first_at+.3,
              "capture-only live stability missing")
        key = (cap.crop_digest(evidence.parts), SLOTS[evidence.slot], tuple(evidence.levels))
        for path,meta_hash in self.index.get(key,()):
            try:
                parts,meta,_,raw = read_manual_record(path)
                matches = (sha256(raw).digest() == meta_hash and
                           (cap.crop_digest(parts),meta["observed_slot"],tuple(meta["observed_levels"])) == key)
            except (OSError,ValueError,TypeError,KeyError,Image.DecompressionBombError):
                # Never suppress a new capture because an old record became invalid.
                self.log(f"[CAPTURE_ONLY WARN] {path.name}: prior material invalid")
                continue
            if matches:
                commit_check()
                self._check()
                self.duplicates += 1
                self._progress("capture_only_duplicate", path)
                self.log(f"[CAPTURE_ONLY DUPLICATE] {path.name}; manual assignment remains unchanged")
                return "duplicate", path
        now = datetime.now().astimezone()
        name = "capture_"+now.strftime("%Y%m%d_%H%M%S_%f")+"_"+uuid.uuid4().hex[:10]
        order = self.latest[0]+1 if self.latest else 1
        source = {"method":"spout","geometry":evidence.geometry,
                  "capture_region":region,"generation":sample.generation,
                  "sequence":sample.sequence,"at":sample.at,"first_at":first_at,
                  "stable_frames":stable_frames,"stable_ms":round(1000*(sample.at-first_at))}
        stage = Path(tempfile.mkdtemp(prefix=".pending-",dir=self.root))
        target = self.root/name
        try:
            # Same durable PNG sequence and strict decode as normal Catalog, but
            # names/schema are intentionally incompatible with ordinary data.
            cap._write_capture_pngs(stage, evidence.parts,
                                    {k:MANUAL_NAMES[k+".png"] for k in cap.BOXES},
                                    before_each=check)
            check()
            payloads = {n:proposal.read_bytes(stage/dest,proposal.MAX_PNG_BYTES)
                        for n,dest in MANUAL_NAMES.items()}
            meta = {"schema":MANUAL_SCHEMA,"captured_at":now.isoformat(),"capture_id":name,
                    "previous_capture":self.latest[1] if self.latest else None,"capture_order":order,
                    "reference_size":cap.SIZE,"boxes_ltrb":cap.BOXES,"source":source,
                    "observed_slot":key[1],"observed_levels":key[2],
                    "identity_ready":evidence.identity_ready,"reason":evidence.reason,
                    "stable":True,"transition":False,
                    "png_digest":capture_digest(sorted(payloads.items()))}
            with (stage/META_NAME).open("x",encoding="utf-8",newline="\n") as stream:
                json.dump(meta,stream,ensure_ascii=False,allow_nan=False,indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            staged,_,_,staged_raw = _read_manual_record(stage,name)
            if cap.crop_digest(staged) != key[0]:
                raise ValueError("staged capture-only RGB crop mismatch")
            cap._sync_directory(stage)
            commit_check()
            self._check()
            if target.exists() or target.is_symlink():
                raise ValueError("capture-only destination already exists")
            stage.rename(target)
            cap._sync_directory(self.root)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        self.latest = (order,name)
        self.records.append(self.latest)
        self.index.setdefault(key,[]).append((target,sha256(staged_raw).digest()))
        self.saved += 1
        self._progress("capture_only_saved",target)
        self.log(f"[CAPTURE_ONLY SAVED] {target.name} slot={key[1]}; assignment required (normal coverage unchanged)")
        return "saved",target

    def _progress(self, reason, path=None):
        """Non-authoritative local hint; never auto-resume a selection or approve."""
        self._check()
        destination = self.catalog.root/PROGRESS_NAME
        if destination.exists() or destination.is_symlink():
            info = proposal.safe_path(destination).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("invalid capture-only progress file")
        if path is not None:
            self.last_observed = path.name
        data = {"schema":MANUAL_SCHEMA,"capture_only_materials":len(self.records),
                "invalid_materials":self.issues,"saved_this_run":self.saved,
                "duplicates_this_run":self.duplicates,"stop_reason":reason,
                "last_material":self.latest[1] if self.latest else None,
                "last_observed_material":self.last_observed,
                "automatic_keys":0,"confirmed_charts":0,
                "next_manual_position":"手動で選曲位置を確認。ReviewNewで個別紐付け"}
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.catalog.root,prefix=".manual-progress-",
                                             suffix=".tmp",delete=False) as stream:
                temp = Path(stream.name)
                stream.write((json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode())
                stream.flush()
                os.fsync(stream.fileno())
            self._check()
            os.replace(temp,destination)
            cap._sync_directory(self.catalog.root)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def finish(self, reason):
        self._progress(reason)


class ManualForeground:
    """Read-only F8/F9 and foreground identity; deliberately has no tap API.

    Reuse existing Win foreground/check/mutex methods, but do not create any
    SendInput structure, binding, or keyboard sender.
    """
    F8, F9 = Win.F8,Win.F9
    exclusive, pressed, foreground = Win.exclusive,Win.pressed,Win.foreground
    process_path, arm, disarm = Win.process_path,Win.arm,Win.disarm
    _check_target, check = Win._check_target,Win.check

    def __init__(self):
        guard(os.name == "nt","capture-only foreground gate is Windows-only")
        import ctypes as c
        from ctypes import wintypes as w
        self.c,self.dword = c,w.DWORD
        self.u = c.WinDLL("user32",use_last_error=True)
        self.k = c.WinDLL("kernel32",use_last_error=True)
        def api(f,result,*types):
            f.restype,f.argtypes = result,types
        api(self.u.GetForegroundWindow,w.HWND)
        api(self.u.GetWindowThreadProcessId,w.DWORD,w.HWND,c.POINTER(w.DWORD))
        api(self.u.GetAsyncKeyState,c.c_short,c.c_int)
        api(self.k.OpenProcess,w.HANDLE,w.DWORD,w.BOOL,w.DWORD)
        api(self.k.QueryFullProcessImageNameW,w.BOOL,w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD))
        api(self.k.CloseHandle,w.BOOL,w.HANDLE)
        api(self.k.CreateMutexW,w.HANDLE,w.LPVOID,w.BOOL,w.LPCWSTR)
        self.target,self._image_path = None,None

    def check_final(self):
        self.check()
        guard(self.process_path(self.target) == self._image_path,
              "foreground process identity changed")
        self.check()


def _fresh_verified(sample, now):
    return (sample is not None and sample.sender_new is True
            and sample.generation is not None and _integer(sample.sequence,0)
            and _time_value(sample.at) and _time_value(now)
            and 0 <= now-sample.at <= .350)


def run_capture_only(source, detector, store, gate, *, region=None,
                     clock=time.monotonic, sleep=time.sleep, log=print):
    """Explicit F8 single-shot capture. No Route, sender, retry or auto-resume."""
    from tools.select_collection_e import ManualCaptureWindow, same_static_selection, inspect_frame

    # A deliberate separate pre-arm stability window prevents an already
    # held F8 from authorizing the first available capture.
    window = ManualCaptureWindow(detector, settle=.3)
    last_seen = None
    ready = pinned = None
    armed_at = release_at = None
    latch = gate.pressed(gate.F8)
    reason = "capture_only_stop"
    last_reason = None
    try:
        log("[WAIT] 撮影のみ: READY後にゲーム前面でF8を押して離す。実キー送信なし。F9停止")
        while not gate.pressed(gate.F9):
            if armed_at is not None:
                gate.check()
            ready_before = ready
            active = gate.pressed(gate.F8)
            sample = source.poll()
            now = clock()
            guard(not gate.pressed(gate.F9), "F9 stop")
            if armed_at is not None:
                guard(now-armed_at <= 5., "capture-only observation expired")
                guard(_fresh_verified(sample,now), "capture-only acquisition unavailable or stale")
            elif not _fresh_verified(sample,now):
                # Waiting before an explicit arm cannot reuse a previous
                # eligible frame. A failed arm will not be deferred.
                window = ManualCaptureWindow(detector, settle=.3)
                ready = last_seen = None
                latch = active
                sleep(.05)
                continue
            token = (sample.generation,sample.sequence,sample.at)
            new = token != last_seen
            if armed_at is not None and new:
                old_gen,old_sequence,old_at = last_seen
                guard(sample.generation == old_gen and sample.sequence > old_sequence
                      and 0 < sample.at-old_at <= .350, "capture-only continuity lost")
            if armed_at is not None and release_at is None and not active and latch:
                release_at = now
                # Independent stability begins after actual F8 release.
                # No pre-release acquisition may count toward this window.
                window = ManualCaptureWindow(detector, settle=.3)
                log("[WAIT] F8解放済み。新規取得の安定・画質・選択枠を確認中")
            elif armed_at is not None and release_at is not None:
                guard(not active, "capture-only F8 pressed again; restart explicitly")

            accepted = None
            if new:
                last_seen = token
                if release_at is not None and sample.at <= release_at:
                    # Veto only. Never seed the independent post-release window.
                    boundary = inspect_frame(detector, cap.apply_region(sample.image,region), pinned.geometry)
                    guard(same_static_selection(pinned,boundary),
                          "capture-only selected chart or stable evidence changed")
                else:
                    accepted = window.observe(cap.apply_region(sample.image,region),
                        generation=sample.generation, sequence=sample.sequence,
                        at=sample.at, now=now, sender_new=sample.sender_new)
                    guard(not gate.pressed(gate.F9), "F9 stop")
                    if window.reason != last_reason:
                        log("[CAPTURE_ONLY OBS] "+window.reason+" "+json.dumps(window.latest.quality if window.latest else {}))
                        last_reason = window.reason
                    if armed_at is not None:
                        guard(not window.failed and window.latest is not None
                              and same_static_selection(pinned,window.latest),
                              "capture-only selected chart or stable evidence changed")
                    else:
                        ready = accepted
                        if window.failed:
                            window = ManualCaptureWindow(detector, settle=.3)
                            ready = None
                        elif accepted is not None and ready_before is None:
                            log("[READY] 撮影のみ・紐付けは後で確認。F8受付可能")
            if armed_at is None and active and not latch:
                if (ready_before is None or ready is None
                        or not same_static_selection(ready_before,ready)
                        or not _fresh_verified(sample,clock())):
                    log("[REJECT] 撮影可能な新規安定取得がありません。離して再度F8")
                else:
                    # Requires an explicit F8 and foreground sv6c. The
                    # read-only gate cannot emit a key or manipulate focus.
                    gate.arm()
                    guard(_fresh_verified(sample,clock()), "capture-only pre-arm image stale")
                    pinned,armed_at = ready,clock()
                    log("[ARMED] F8を離してください。失焦・F9で停止")
            elif accepted is not None and release_at is not None:
                def gate_check():
                    gate.check_final()
                    guard(not gate.pressed(gate.F9) and not gate.pressed(gate.F8)
                          and clock()-armed_at <= 5., "capture-only final stop request / deadline")
                gate_check()
                final = source.poll()
                guard(_fresh_verified(final,clock()) and final.generation == sample.generation
                      and final.sequence >= sample.sequence, "capture-only final acquisition lost")
                if final.sequence != sample.sequence:
                    guard(0 < final.at-sample.at <= .350,
                          "capture-only final acquisition discontinuity")
                    accepted = window.observe(cap.apply_region(final.image,region),
                        generation=final.generation,sequence=final.sequence,
                        at=final.at,now=clock(),sender_new=final.sender_new)
                    sample = final
                else:
                    guard(final.at == sample.at,"capture-only acquisition identity changed")
                gate_check()
                guard(accepted is not None and _fresh_verified(sample,clock())
                      and same_static_selection(pinned,accepted), "capture-only final check failed")

                def commit_check():
                    # F9/focus are checked between PNG writes; after all
                    # staging, the latest source must still corroborate the
                    # same selection. This is veto-only, not a fresh capture
                    # nor a way to rescue a failed old stable window.
                    gate_check()
                    current = source.poll()
                    guard(_fresh_verified(current,clock()) and current.generation == sample.generation
                          and current.sequence >= sample.sequence, "capture-only source lost during write")
                    if current.sequence != sample.sequence:
                        guard(0 < current.at-sample.at <= .350,
                              "capture-only source continuity lost during write")
                        latest = inspect_frame(detector,cap.apply_region(current.image,region),
                                               accepted.geometry)
                        guard(same_static_selection(accepted,latest), "capture-only chart changed during write")
                    else:
                        guard(current.at == sample.at,"capture-only source identity changed during write")
                    gate_check()
                    guard(_fresh_verified(current,clock()),"capture-only write check stale")
                store.record(accepted,sample=sample,window=window,region=region,
                             check=gate_check,commit_check=commit_check)
                reason = "capture_only_once"
                return 0
            latch = active
            sleep(.05)
        reason = "F9 stop"
        return 0
    except KeyboardInterrupt:
        reason = "Ctrl+C"
        return 0
    except Exception as exc:
        reason = str(exc)
        raise
    finally:
        try:
            gate.disarm()
        finally:
            store.finish(reason)
