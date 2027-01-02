"""Session-local source fingerprints, never imported from a report or cache."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import os
import stat
from types import MappingProxyType

from tools import select_propose as proposal
from tools.select_progress import progress


_recording = ContextVar("proposal_reads", default=None)


def _fingerprint(payload):
    return len(payload), sha256(payload).digest()


def observe(path, payload):
    """Tap the exact input to decoding, before PR4 can discard it."""
    reads = _recording.get()
    if reads is not None:
        fingerprint = _fingerprint(payload)
        if reads.setdefault(path, fingerprint) != fingerprint:
            # PR4 may handle invalid captures and continue. Fail at seal time.
            reads[path] = None


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_nlink, info.st_mode,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _inventory(root, *, strict):
    """Include empty directories, absent/present metadata, and unselected files."""
    proposal.require(proposal.safe_path(root).is_dir(), f"原本フォルダなし: {root}")
    pending = [root]
    entries = {root: _stamp(root.lstat())}
    while pending:
        progress("原本構成の照合")
        parent = proposal.safe_path(pending.pop())
        with os.scandir(parent) as listing:
            for entry in listing:
                path = parent / entry.name
                info = path.lstat()
                if proposal.is_link(info) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    proposal.require(not strict, f"linked/non-ordinary capture tree: {path}")
                    continue  # PR4 still permits reviewing its invalid-row diagnostics.
                entries[path] = _stamp(info)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
    return entries


def _same(before, after):
    if before != after:
        path = next((p for p in before if before[p] != after.get(p)), None)
        if path is None:
            path = next(p for p in after if p not in before)
        raise ValueError(f"原本の構成または内容が変更されました: {path}")


@contextmanager
def recording(root):
    entries = _inventory(root, strict=False)
    reads = {}
    token = _recording.set(reads)
    try:
        yield entries, reads
    finally:
        _recording.reset(token)


class Snapshot:
    def __init__(self, root, entries, reads):
        _same(entries, _inventory(root, strict=False))
        for path, stamp in entries.items():
            if stat.S_ISREG(stamp[3]) and path not in reads:
                # PR4 may not consume auxiliary files and invalid captures.
                reads[path] = _fingerprint(proposal.read_bytes(path, proposal.MAX_JSON_BYTES))
        for path, fingerprint in reads.items():
            proposal.require(fingerprint is not None, f"解析中に入力が変更されました: {path}")
        self.files = MappingProxyType(reads.copy())
        self.names = frozenset((str(path), stat.S_ISDIR(info[3])) for path, info in entries.items())

    def read(self, path):
        try:
            expected = self.files.get(path)
            proposal.require(expected is not None, "解析対象外")
            payload = proposal.read_bytes(path, expected[0])
            proposal.require(_fingerprint(payload) == expected, "指紋不一致")
            return payload
        except (ValueError, OSError) as exc:
            raise ValueError(f"原本の変更または読込失敗: {path} ({exc})") from exc

    def verify(self, root):
        before = _inventory(root, strict=True)
        delta = self.names.symmetric_difference((str(p), stat.S_ISDIR(info[3]))
                                                for p, info in before.items())
        if delta:
            raise ValueError(f"原本の構成変更: {next(iter(delta))[0]}")
        external = [path for path in self.files if path not in before]
        for path in external:
            before[path] = _stamp(proposal.safe_path(path).lstat())
        # Metadata is only a supplementary race fence. Never skip content
        # verification for equal file sizes or unchanged timestamps.
        total = len(self.files)
        progress("原本照合", 0, total)
        for i, path in enumerate(self.files, 1):
            if path.is_relative_to(root) and proposal.is_manual_path(path.parent, root):
                proposal.require(before[path][2] == 1, f"撮影のみ原本の共有リンク: {path}")
            self.read(path)
            progress("原本照合", i, total)
        after = _inventory(root, strict=True)
        for path in external:
            after[path] = _stamp(proposal.safe_path(path).lstat())
        _same(before, after)
