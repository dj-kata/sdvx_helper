"""Conservative ownership checks for folder-based result-image import.

An account suffix identifies a capturing profile, not its historical score
store. Only an exclusive current-store DB reference permits unattended
selection. Unknown/foreign/conflicting entries require explicit approval.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import stat

from src.accounts import Account, AccountPaths, Accounts, AccountError, DEFAULT_ID, valid_id


_SUFFIX = re.compile(r"^sdvx_(?:.*_)?[0-9]{8}_[0-9]{6}_([0-9a-f]{32})$")
_IMAGE_EXTENSIONS = frozenset((".png", ".jpg", ".jpeg"))


def _path_key(path):
    return os.path.normcase(str(Path(path).resolve()))


@dataclass(frozen=True)
class ImageImportScope:
    root: Path
    account_id: str
    store_id: str
    account_name: str
    store_name: str
    profiles: tuple

    @classmethod
    def for_database(cls, result_database):
        bound = result_database.account_paths
        if bound is not None and not isinstance(bound, AccountPaths):
            raise AccountError("Image import has no valid account binding")
        root = bound.root.resolve() if bound else Path.cwd().resolve()
        accounts = Accounts(root / "accounts.json")
        account = bound.account if bound else Account(DEFAULT_ID, DEFAULT_ID)
        active = accounts.active
        if active.id != account.id or active.store_id != account.store_id:
            raise AccountError("Account selection changed; restart before importing")
        db_path = accounts.paths().score_db
        if _path_key(db_path) != _path_key(result_database.db.db_path):
            raise AccountError("Image import database does not match the selected account")
        return cls(root, active.id, active.store_id, active.name,
                   accounts.profiles[active.store_id].name,
                   tuple(sorted((p.id, p.store_id) for p in accounts.profiles.values())))

    def check_binding(self, result_database):
        if self.for_database(result_database) != self:
            raise AccountError("Account selection changed; restart before importing")


@dataclass(frozen=True)
class FileIdentity:
    resolved: str
    canonical: str
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    links: int

    @classmethod
    def from_stat(cls, resolved, info):
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Not a regular image file")
        return cls(resolved, os.path.normcase(resolved), info.st_dev, info.st_ino, info.st_size,
                   info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def file_identity(path):
    resolved = str(Path(path).resolve())
    return FileIdentity.from_stat(resolved, Path(path).stat())


@dataclass(frozen=True)
class ImageImportEntry:
    path: Path
    identity: FileIdentity
    marker: str | None
    stores: frozenset
    reason: str

    @property
    def automatic(self):
        return self.reason == "owned"


@dataclass(frozen=True)
class ImageImportPlan:
    scope: ImageImportScope
    folder: Path
    entries: tuple[ImageImportEntry, ...]
    complete: bool

    @property
    def automatic(self):
        return tuple(e for e in self.entries if e.automatic)

    @property
    def review(self):
        return tuple(e for e in self.entries if not e.automatic)


def _store_paths(scope):
    # Include retained stores even if their owner was deleted or currently
    # shares another store. Never follow an unsafe additional-store path.
    paths = [(DEFAULT_ID, scope.root / "sdvx_helper.db")]
    complete = True
    ids = {ident for ident, _ in scope.profiles if ident != DEFAULT_ID}
    directory = scope.root / "accounts"
    try:
        if directory.is_symlink() or directory.resolve() != directory.absolute():
            complete = False
        elif directory.is_dir():
            ids.update(p.name for p in directory.iterdir()
                       if p.name != DEFAULT_ID and valid_id(p.name))
        elif directory.exists():
            complete = False
    except OSError:
        complete = False
    for ident in sorted(ids):
        try:
            path = AccountPaths(scope.root, Account(ident, ident, store_id=ident)).score_db
            paths.append((ident, path))
        except (AccountError, OSError, RuntimeError):
            complete = False
    return paths, complete


def _references(scope, candidates, cancelled):
    """Read only path references from score DBs; never create/migrate them."""
    refs = {e.canonical: set() for e in candidates}
    paths, complete = _store_paths(scope)
    for store_id, path in paths:
        if cancelled():
            return refs, False
        try:
            try:
                info = path.stat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                complete = False
                continue
            # mode=ro includes committed WAL data; immutable=1 would silently
            # ignore newer WAL contents. Do not instantiate a writable DB.
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                         uri=True, timeout=0.5)) as db:
                columns = {r[1] for r in db.execute("PRAGMA table_info(personal_results)")}
                if not columns:
                    complete = False
                    continue
                if "image_path" not in columns:
                    # A legacy DB predating this column has no path evidence.
                    continue
                for (value,) in db.execute(
                    "SELECT DISTINCT image_path FROM personal_results "
                    "WHERE image_path IS NOT NULL AND image_path <> ''"
                ):
                    if cancelled():
                        return refs, False
                    if not isinstance(value, str) or "\0" in value:
                        complete = False
                        continue
                    path_ref = Path(value)
                    if not path_ref.is_absolute():
                        path_ref = scope.root / path_ref
                    key = _path_key(path_ref)
                    if key in refs:
                        refs[key].add(store_id)
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            complete = False
    return refs, complete


def scan_image_import(scope, folder, *, exact_paths=None, cancelled=lambda: False):
    """Build an immutable plan, optionally restricted to the original files."""
    folder = Path(folder).resolve()
    paths = sorted(folder.iterdir()) if exact_paths is None else tuple(exact_paths)
    identities = {}
    seen = set()
    for path in paths:
        if cancelled():
            return ImageImportPlan(scope, folder, (), False)
        path = Path(path)
        if path.parent != folder or path.suffix.lower() not in _IMAGE_EXTENSIONS:
            continue
        try:
            identity = file_identity(path)
        except (OSError, RuntimeError, ValueError):
            continue
        # Avoid selecting two aliases of the same file in one batch.
        if identity.canonical in seen:
            continue
        seen.add(identity.canonical)
        identities[path] = identity
    if not identities:
        return ImageImportPlan(scope, folder, (), True)
    refs, complete = _references(scope, identities.values(), cancelled)
    mapping = dict(scope.profiles)
    entries = []
    for path, identity in identities.items():
        match = _SUFFIX.fullmatch(path.stem)
        marker = match.group(1) if match else None
        stores = frozenset(refs[identity.canonical])
        if len(stores) > 1:
            reason = "multiple_stores"
        elif stores and scope.store_id not in stores:
            reason = "foreign_store"
        elif not complete or identity.links > 1:
            reason = "unverified"
        elif stores == {scope.store_id}:
            reason = "owned"
        elif marker is None:
            reason = "legacy_or_external"
        elif mapping.get(marker) == scope.store_id:
            reason = "same_group_unlinked"
        else:
            reason = "other_or_unknown_account"
        entries.append(ImageImportEntry(path, identity, marker, stores, reason))
    return ImageImportPlan(scope, folder, tuple(entries), complete)


def confirmed_entries(original, fresh, approved_paths):
    """No new files, renamed/replaced files, or changed evidence enter the batch."""
    if original.scope != fresh.scope or original.folder != fresh.folder:
        return ()
    checked = {Path(p) for p in approved_paths}
    after = {e.path: e for e in fresh.entries}
    return tuple(e for e in original.entries
                 if (e.automatic or e.path in checked)
                 and after.get(e.path) == e)
