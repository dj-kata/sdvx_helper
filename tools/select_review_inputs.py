"""Strict immutable PR4 inputs and transactional local PR5 work directories.

No registration writes occur here. Inputs are re-derived using PR4, not
trusted because an edited JSON still contains apparently valid chart keys.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile

from src.select_addon import parse
from tools import select_propose as proposal
from tools.select_progress import atomic
from tools.select_propose_match import title_trace, title_components
from tools.select_snapshot import Snapshot, recording


STATE_SCHEMA = "select-jacket-review-v1"
STATE_NAME = "review_state.json"
LOCK_NAME = ".review.lock"
# PR4's 9,000-capture regression produces >32 MiB of proposal JSON.
MAX_REPORT_BYTES = 256 * 1024 * 1024
MAX_STATE_BYTES = 64 * 1024 * 1024


def _canonical_hash(value):
    # Exact JSON type-sensitive identity (true != 1), with tuples normalized
    # to JSON arrays. Compact encoding avoids the duplicated pretty output.
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass
class Inputs:
    root: Path
    report: Path
    calibration: Path
    addon_path: Path | None
    condition: str | None
    synthetic_master: Path | None
    rows: list
    charts: dict
    master: dict
    header: dict
    addon: dict | None
    identity: dict
    protected_paths: tuple
    _snapshot: Snapshot
    problem: str = ""
    title_links: dict | None = None

    def __post_init__(self):
        self._memory = self._memory_hash()

    def _memory_hash(self):
        paths = (self.root, self.report, self.calibration, self.addon_path,
                 self.synthetic_master, *self.protected_paths, proposal.MASTER)
        return _canonical_hash(([str(path) for path in paths], self.condition,
                                self.identity, self.rows, self.charts, self.header,
                                self.master["titles"], self.master["jacket"], self.addon,
                                self.title_links, proposal.SETTINGS, proposal.SIZES))

    @property
    def changed(self):
        return bool(self.problem)

    def mark_changed(self, reason):
        self.problem = str(reason) or "原本を再確認してください"

    def image_bytes(self, path):
        try:
            path = Path(path)
            proposal.require(path.is_relative_to(self.root) and path.name in proposal.SIZES,
                             f"撮影画像ではありません: {path}")
            return self._snapshot.read(path)
        except (OSError, ValueError) as exc:
            self.mark_changed(exc)
            raise

    def check_memory(self, *, draft=False):
        proposal.require(self._memory == self._memory_hash(),
                         "解析結果または判定設定の変更。再解析してください")
        if not draft:
            proposal.require(not self.changed, self.problem)

    @property
    def synthetic(self):
        return self.synthetic_master is not None

    def revalidate(self):
        self.check_memory(draft=True)
        try:
            self._snapshot.verify(self.root)
            self.check_memory(draft=True)
        except (ValueError, OSError) as exc:
            self.mark_changed(exc)
            raise
        self.problem = ""
        return self


def generate_inputs(root, out, calibration, *, addon=None, condition=None,
                    synthetic_master=None):
    """Only our own synchronous PR4 execution can hand off a calculation."""
    root = proposal.safe_path(root)
    with recording(root) as trace:
        return _verified(root, None, calibration, addon, condition, synthetic_master, trace, out=out)


def load_inputs(root, report, calibration, *, addon=None, condition=None,
                synthetic_master=None):
    root = proposal.safe_path(root)
    with recording(root) as trace:
        return _verified(root, report, calibration, addon, condition, synthetic_master, trace)


def _verified(root, report, calibration, addon, condition, synthetic_master, trace, *, out=None):
    with title_trace() as parents:
        return _analyze(root, report, calibration, addon, condition, synthetic_master, trace, parents, out)


def _analyze(root, report, calibration, addon, condition, synthetic_master, trace, parents, out):
    result = None
    if out is not None:
        result = proposal.run(root, out, calibration, addon=addon, condition=condition,
                              synthetic_master=synthetic_master)
        report = Path(out) / "proposals.json"
    root, report, calibration = map(proposal.safe_path, (root, report, calibration))
    addon_path = proposal.safe_path(addon) if addon is not None else None
    synthetic_master = (proposal.safe_path(synthetic_master)
                        if synthetic_master is not None else None)
    proposal.require(root.is_dir(), "capture root must be a directory")
    proposal.require(condition is None or (isinstance(condition, str)
                        and re.fullmatch(r"[A-Za-z0-9_-]+", condition)), "invalid display condition")
    raw = proposal.read_bytes(report, MAX_REPORT_BYTES)
    given = parse(raw)
    proposal.require(isinstance(given, dict)
                     and given.get("schema") == proposal.SCHEMA
                     and given.get("approval") == "unapproved",
                     "expected unapproved PR4 proposals.json")
    settings = given.get("settings")
    proposal.require(isinstance(settings, dict)
                     and settings.get("evaluation_excluded_songs") == [],
                     "evaluation reports cannot enter the review workflow")
    given_master = given.get("master")
    proposal.require(isinstance(given_master, dict)
                     and given_master.get("synthetic") is (synthetic_master is not None),
                     "synthetic and production masters must not be mixed")
    given_hash = _canonical_hash(given)
    # Release the possibly large input object before allocating native image
    # features in the fresh PR4 run.
    report_hash = sha256(raw).hexdigest()
    del given, given_master, settings, raw
    if result is None:
        result = proposal.calculate(root, calibration, synthetic_master=synthetic_master,
                                    addon_path=addon_path, condition=condition)
    proposal.require(_canonical_hash(result) == given_hash,
                     "stale/edited/incomplete PR4 report; regenerate proposals")
    # Keep JSON-compatible rows (PR4 in-memory objects may contain tuples).
    # A single round-trip avoids mixing equality semantics between on-disk
    # report and state while retaining the freshly verified data.
    rows = json.loads(json.dumps(result["rows"], ensure_ascii=False, allow_nan=False))
    master, charts, header = proposal.load_master(synthetic_master)
    proposal.require(all(result["master"][k] == v for k, v in header.items()),
                     "master changed during verification")
    addon_data, addon_identity = proposal.load_addon(addon_path, header, charts)
    proposal.require(addon_identity == result["addon"], "addon changed during verification")
    # Every file supplying a reference is independently protected even when
    # the calibration JSON and other inputs share a parent directory.
    references = tuple(proposal.safe_path(calibration.parent / ref["image"])
                       for ref in result["calibration"]["templates"])
    protected = tuple(dict.fromkeys(p for p in (
        root, report.parent, calibration, proposal.MASTER, synthetic_master,
        addon_path.parent if addon_path is not None else None, *references,
    ) if p is not None))
    identity = {
        "report_sha256": report_hash,
        "canonical_sha256": given_hash,
        "master": result["master"],
        "addon": result["addon"],
        "calibration": result["calibration"],
        "settings": result["settings"],
        # Local state only: prevents accidentally applying a previous round's
        # decisions to another path, even if contents initially match.
        "paths": {"root": str(root), "report": str(report),
                  "calibration": str(calibration), "addon": str(addon_path) if addon_path else None,
                  "synthetic_master": str(synthetic_master) if synthetic_master else None},
    }
    # Detect report replacement before presenting any initial state.
    proposal.require(sha256(proposal.read_bytes(report, MAX_REPORT_BYTES)).hexdigest() == report_hash,
                     "report changed during verification")
    snapshot = Snapshot(root, *trace)
    # A fresh process must find the same tree, including ignored auxiliary files.
    identity["source_tree"] = _canonical_hash([
        sorted(snapshot.names),
        sorted((str(path), size, digest.hex()) for path, (size, digest) in snapshot.files.items())
    ])
    return Inputs(root, report, calibration, addon_path, condition, synthetic_master,
                  rows, charts, master, header, addon_data, identity, protected, snapshot,
                  title_links=title_components(parents))


def _validate_destination(inputs, out, extra, *, new):
    path = proposal.safe_path(out, missing=new)
    proposal.require(proposal.safe_path(path.parent).is_dir(), "output parent must exist")
    if new:
        proposal.require(not path.exists() and not path.is_symlink(),
                         "destination must be a new directory")
    else:
        proposal.require(path.is_dir(), "review work directory required")
    protected = (*inputs.protected_paths, proposal.REPO,
                 *(proposal.safe_path(p, missing=True) for p in extra))
    for other in protected:
        proposal.require(not proposal.overlap(path, other),
                         "work/output overlaps capture, proposal, calibration, registration, or repository")
    # Never nest a new export or work directory inside an existing PR1/4/5
    # output, including an earlier registration directory not passed as
    # --addon. Path names are private but their product-specific markers
    # make this conservative check possible without scanning other folders.
    prior_markers = (STATE_NAME, "proposals.json", "decisions.json",
                     "demo-decisions.json", "addon.json", "addon.transaction",
                     "addon.next", "local_approvals.json")
    for parent in path.parents:
        proposal.require(not any((parent / name).exists() or (parent / name).is_symlink()
                                 for name in prior_markers),
                         "destination is inside an existing review/registration result")
    return path


def check_new_output(inputs, out, extra=()):
    return _validate_destination(inputs, out, extra, new=True)


def _file_identity(info):
    return info.st_dev, info.st_ino


def _dir_identity(path):
    info = proposal.safe_path(path).stat()
    proposal.require(stat.S_ISDIR(info.st_mode), "expected a directory")
    return _file_identity(info)


def _same_dir(path, identity):
    try:
        return _dir_identity(path) == identity
    except (OSError, ValueError):
        return False


def _owned_unlink(path, identity):
    try:
        current = path.lstat()
        if not proposal.is_link(current) and _file_identity(current) == identity:
            path.unlink()
    except OSError:
        pass


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def _sync_dir(path):
    # Rename is atomic on Windows and Linux. Flush directory metadata where
    # supported; never turn an already committed rename into a false failure.
    if os.name != "nt":
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass


def _encoded(value):
    return value if isinstance(value, bytes) else (
        value.encode("utf-8") if isinstance(value, str) else _json_bytes(value))


def _publish_directory(inputs, out, files, extra, marker, *, final_check=None):
    proposal.require(marker in files, "success marker required")
    # File names are fixed, flat, local and exclusive. No user-derived path
    # components, Windows alternate data streams, or device name escapes.
    used = set()
    payloads = {}
    for name, value in files.items():
        proposal.require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                         and name not in (".", "..") and not name.endswith(".")
                         and name.split(".")[0].upper() not in {
                             "CON", "PRN", "AUX", "NUL",
                             *(f"COM{i}" for i in range(1, 10)),
                             *(f"LPT{i}" for i in range(1, 10)),
                         } and name.lower() not in used,
                         "invalid or colliding output file name")
        used.add(name.lower())
        payloads[name] = _encoded(value)
    out = check_new_output(inputs, out, extra)
    out.mkdir(exist_ok=False)
    identity = _dir_identity(out)
    written = {}
    try:
        for name in [n for n in payloads if n != marker] + [marker]:
            proposal.require(_same_dir(out, identity), "destination changed during write")
            path = out / name
            if name != marker:
                with path.open("xb") as stream:
                    written[path] = _file_identity(os.fstat(stream.fileno()))
                    stream.write(payloads[name])
                    stream.flush()
                    os.fsync(stream.fileno())
                continue
            # A crash while writing the last JSON must never leave a
            # partially written file at the success-marker name.
            with NamedTemporaryFile(dir=out, prefix=".publishing-", suffix=".tmp",
                                    delete=False) as stream:
                staged = Path(stream.name)
                file_id = _file_identity(os.fstat(stream.fileno()))
                written[staged] = file_id
                stream.write(payloads[name])
                stream.flush()
                os.fsync(stream.fileno())
            if final_check is not None:
                final_check()
                # Hashing a large collection leaves time for external edits.
                # Re-check each staged product before exposing the marker.
                for item, expected_id in written.items():
                    payload = payloads[marker if item == staged else item.name]
                    info = proposal.safe_path(item).lstat()
                    proposal.require(info.st_nlink == 1 and _file_identity(info) == expected_id
                                     and proposal.read_bytes(item, len(payload)) == payload,
                                     f"出力の変更: {item}")
            proposal.require(_same_dir(out, identity)
                             and _file_identity(proposal.safe_path(staged).lstat()) == file_id
                             and not path.exists() and not path.is_symlink(),
                             "destination changed before commit")
            # Our exclusively created directory is unshared by this tool.
            # A staged, fully written file takes the success name atomically.
            # On Windows os.rename also refuses to replace an existing marker.
            with atomic():
                if os.name == "nt":
                    os.rename(staged, path)
                else:
                    os.replace(staged, path)
            written[path] = file_id
            written.pop(staged)
        _sync_dir(out)
    except BaseException:
        if _same_dir(out, identity):
            for path, file_id in reversed(list(written.items())):
                _owned_unlink(path, file_id)
            try:
                out.rmdir()
            except OSError:
                pass
        raise
    return out


def _registration_safe_root(root):
    """PR1 scans all chart folders, not just sources with approved decisions.

    PR4 intentionally reports linked captures as invalid. PR5 may display
    those diagnostics, but must not hand a root with links to PR1's looser
    legacy scanner. The operator can make a clean new collection instead.
    """
    def onerror(exc):
        raise exc
    for directory, folders, files in os.walk(root, followlinks=False, onerror=onerror):
        parent = Path(directory)
        for names, predicate in ((folders, stat.S_ISDIR), (files, stat.S_ISREG)):
            for name in names:
                item = (parent / name).lstat()
                proposal.require(not proposal.is_link(item) and predicate(item.st_mode),
                                 "linked/non-ordinary capture tree; use a clean copy and regenerate proposals")


def save_new_output(inputs, out, files, *, extra=(), success_marker="decisions.json", final_check=None):
    """Create a new isolated, completed result; never touch an old export."""
    check_new_output(inputs, out, extra)
    if inputs.synthetic:
        # PR1 will never see production-form decisions from an arbitrary
        # JSON synthetic master, even if its song identifiers collide.
        proposal.require("DEMO" in files
                         and all(name.lower() != "decisions.json" for name in files)
                         and success_marker != "DEMO",
                         "synthetic master requires DEMO and non-registration decisions")

    def verify():
        inputs.revalidate()
        if final_check is not None:
            final_check()

    inputs.check_memory(draft=True)
    return _publish_directory(inputs, out, files, extra, success_marker, final_check=verify)


def create_work(inputs, work):
    state = {"schema": STATE_SCHEMA, "identity": inputs.identity,
             "revision": 0, "decisions": {}, "imports": {}, "aliases": {}, "position": 0, "individual": {}}
    _publish_directory(inputs, work, {LOCK_NAME: b"\0", STATE_NAME: state}, (), STATE_NAME)
    return state


def _state_file(work):
    path = proposal.safe_path(work / STATE_NAME)
    info = path.lstat()
    proposal.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                     "state must be an ordinary, unshared file")
    return path


def _validate_state(inputs, state):
    proposal.require(isinstance(state, dict)
                     and type(state.get("unverified", False)) is bool
                     and isinstance(state.get("candidate_files", {}), dict)
                     and all(isinstance(path, str) and isinstance(digest, str)
                             and re.fullmatch(r"[0-9a-f]{64}", digest)
                             for path, digest in state.get("candidate_files", {}).items())
                     and set(state) - {"overview", "candidate_files", "unverified", "reading_holds"} == {"schema", "identity", "revision", "decisions", "imports", "aliases", "position", "individual"}
                     and isinstance(state["individual"], dict)
                     and isinstance(state["imports"], dict) and isinstance(state["aliases"], dict)
                     and type(state["position"]) is int and state["position"] >= 0
                     and state["schema"] == STATE_SCHEMA
                     and _canonical_hash(state["identity"]) == _canonical_hash(inputs.identity)
                     and type(state["revision"]) is int and state["revision"] >= 0
                     and isinstance(state["decisions"], dict),
                     "state does not match these verified inputs")
    if "reading_holds" in state:
        holds = state["reading_holds"]
        sources = {row["source"] for row in inputs.rows}
        proposal.require(isinstance(holds, list)
                         and all(isinstance(s, str) and s in sources for s in holds)
                         and len(holds) == len(set(holds)), "invalid reading holds")
    # Old drafts only contain the pixel fallback. Do not migrate on read:
    # the unchanged envelope is also used to detect concurrent edits.
    if "overview" in state:
        view = state["overview"]
        proposal.require(isinstance(view, dict) and set(view) == {"filter", "query", "source", "offset"}
                         and isinstance(view["filter"], str) and isinstance(view["query"], str)
                         and (view["source"] is None or isinstance(view["source"], str))
                         and type(view["offset"]) is int and view["offset"] >= 0,
                         "invalid overview bookmark")
    # Row semantics/approval invariants are validated by the review model.
    return state


def load_state(inputs, work):
    work = _validate_destination(inputs, work, (), new=False)
    return _validate_state(inputs, parse(proposal.read_bytes(_state_file(work), MAX_STATE_BYTES)))


@contextmanager
def work_lock(inputs, work):
    """Nonblocking process lock, released by the OS even after a crash."""
    work = _validate_destination(inputs, work, (), new=False)
    original = _dir_identity(work)
    path = proposal.safe_path(work / LOCK_NAME)
    info = path.lstat()
    proposal.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 1,
                     "invalid review lock file")
    with path.open("r+b") as lock:
        proposal.require(_same_dir(work, original)
                         and _file_identity(info) == _file_identity(os.fstat(lock.fileno())),
                         "review lock changed while opening")
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("review work is busy; retry after the other save/export") from exc
        try:
            proposal.require(_same_dir(work, original)
                             and _file_identity(proposal.safe_path(path).lstat()) == _file_identity(info),
                             "review lock changed")
            yield work
        finally:
            # Closing releases the kernel lock on all supported platforms.
            # Do not remove the lock file: a second process might have opened
            # that very inode, and removing it would permit a third lock.
            pass


def state_fingerprint(state):
    """Fingerprint a saved envelope before editing its in-memory decisions."""
    return _canonical_hash(state)


def save_state(inputs, work, state, expected_revision, *, expected_fingerprint=None):
    _validate_state(inputs, state)
    proposal.require(type(expected_revision) is int and state["revision"] == expected_revision,
                     "invalid expected revision")
    with work_lock(inputs, work) as work:
        original = _dir_identity(work)
        current = load_state(inputs, work)
        proposal.require(current["revision"] == expected_revision
                         and (expected_fingerprint is None
                              or state_fingerprint(current) == expected_fingerprint),
                         "review state changed in another process; reload before saving")
        new = {**state, "revision": expected_revision + 1}
        payload = _json_bytes(new)
        proposal.require(len(payload) <= MAX_STATE_BYTES, "review state too large")
        temp = None
        file_id = None
        try:
            with NamedTemporaryFile(dir=work, prefix=".review-", suffix=".tmp",
                                    delete=False) as stream:
                temp = Path(stream.name)
                file_id = _file_identity(os.fstat(stream.fileno()))
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            proposal.require(_same_dir(work, original), "review work changed during save")
            dest = _state_file(work)
            # Compare the old revision again under our lock, preserving
            # existing state if anyone edited it outside our protocol.
            proposal.require(_canonical_hash(load_state(inputs, work)) == _canonical_hash(current),
                             "review state modified during save")
            proposal.require(_file_identity(proposal.safe_path(temp).lstat()) == file_id,
                             "staged state changed")
            with atomic():
                os.replace(temp, dest)
            _sync_dir(work)
        finally:
            if temp is not None and _same_dir(work, original):
                _owned_unlink(temp, file_id)
        return new
