"""Local profile registry and direct, immutable score-store addressing.

The registry contains no credentials. An account's original store ID is its
own UUID, even while it borrows another account's store. The default store
and account retain the legacy locations.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

DEFAULT_ID = "default"
_ID = re.compile(r"[0-9a-f]{32}\Z")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


class AccountError(ValueError):
    """Invalid account configuration or unsafe storage operation."""


def valid_id(value):
    return isinstance(value, str) and (value == DEFAULT_ID or _ID.fullmatch(value) is not None)


def _json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_json_atomic(path, data):
    """Commit a complete UTF-8 document or leave the previous file intact."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    color: str = "#3976ad"
    image_path: str = ""
    store_id: str = DEFAULT_ID


@dataclass(frozen=True)
class AccountPaths:
    root: Path
    account: Account

    def _data_dir(self, account_id):
        if not valid_id(account_id):
            raise AccountError("Invalid account/store ID")
        if account_id == DEFAULT_ID:
            return self.root
        base = self.root / "accounts"
        path = base / account_id
        # An existing symlink could point a new store at someone's legacy DB.
        if path.resolve() != path.absolute() or base.is_symlink():
            raise AccountError("Unsafe account directory")
        return path

    @property
    def score_db(self):
        return self._checked_file(self._data_dir(self.account.store_id) / "sdvx_helper.db")

    @property
    def rival_db(self):
        name = "sdvx_helper.db" if self.account.store_id == DEFAULT_ID else "rivals.db"
        return self._checked_file(self._data_dir(self.account.store_id) / name)

    @property
    def out_dir(self):
        path = self._data_dir(self.account.id) / "out"
        if self.account.id != DEFAULT_ID and path.resolve() != path.absolute():
            raise AccountError("Unsafe account output directory")
        return path

    @property
    def portal_history(self):
        return self.history_for("")

    def history_for(self, folder):
        if folder != "" and not re.fullmatch("[0-9a-f]{32}", folder):
            raise AccountError("Invalid Portal history directory")
        path = self._data_dir(self.account.store_id) / "out" / folder
        return self._checked_file(path / "uploaded_score.pkl")

    def _checked_file(self, path):
        # Preserve default legacy paths, including user-managed symlinks.
        if path.is_relative_to(self.root / "accounts") and (
            path.resolve() != path.absolute() or (path.exists() and path.stat().st_nlink > 1)
        ):
            raise AccountError("Unsafe account data path")
        return path


class Accounts:
    """Editable in-memory snapshot; save atomically after UI confirmation.

    A missing registry represents the legacy default account without writing
    anything. Invalid existing registry data is deliberately not a default.
    """

    def __init__(self, path="accounts.json"):
        self.path = Path(path).resolve()
        self.root = self.path.parent
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raw = None
        self._original = raw
        if raw is None:
            self.profiles = {DEFAULT_ID: Account(DEFAULT_ID, DEFAULT_ID)}
            self.active_id = DEFAULT_ID
        else:
            try:
                data = json.loads(raw)
                if type(data) is not dict or type(data["version"]) is not int or data["version"] != 1:
                    raise AccountError("Unsupported account format")
                if not isinstance(data["profiles"], list):
                    raise AccountError("Invalid profile list")
                # Account's constructor supplies a default for a newly-created
                # default profile only. Persisted records must always identify
                # their direct store explicitly; never infer default.
                if any(type(record) is not dict or "store_id" not in record
                       for record in data["profiles"]):
                    raise AccountError("Persisted account is missing store_id")
                records = [Account(**r) for r in data["profiles"]]
                self.profiles = {r.id: r for r in records}
                if len(records) != len(self.profiles):
                    raise AccountError("Duplicate account ID")
                self.active_id = data["active_id"]
            except (ValueError, TypeError, KeyError) as exc:
                raise AccountError("Invalid accounts.json") from exc
            self.validate()

    @property
    def active(self):
        return self.profiles[self.active_id]

    def paths(self, account_id=None):
        return AccountPaths(self.root, self.profiles[account_id or self.active_id])

    def copy(self):
        result = object.__new__(type(self))
        result.path, result.root, result._original = self.path, self.root, self._original
        result.profiles = self.profiles.copy()
        result.active_id = self.active_id
        return result

    @staticmethod
    def _check_account(profile):
        if not valid_id(profile.id) or not valid_id(profile.store_id):
            raise AccountError("Invalid account/store ID")
        if not isinstance(profile.name, str) or not profile.name.strip() or len(profile.name) > 100:
            raise AccountError("Account name must contain 1–100 characters")
        if any(ord(ch) < 32 for ch in profile.name):
            raise AccountError("Account name contains control characters")
        if not isinstance(profile.color, str) or not _COLOR.fullmatch(profile.color):
            raise AccountError("Invalid display color")
        if not isinstance(profile.image_path, str) or "\0" in profile.image_path:
            raise AccountError("Invalid image path")

    def validate(self):
        if DEFAULT_ID not in self.profiles or self.profiles[DEFAULT_ID].store_id != DEFAULT_ID:
            raise AccountError("The default account must retain its legacy store")
        if not valid_id(self.active_id) or self.active_id not in self.profiles:
            raise AccountError("Unknown active account")
        names = set()
        for account_id, profile in self.profiles.items():
            self._check_account(profile)
            if account_id != profile.id or profile.store_id not in self.profiles:
                raise AccountError("Unknown score-store owner")
            name = profile.name.strip().casefold()
            if name in names:
                raise AccountError("Duplicate account name")
            names.add(name)

    def _store(self, account_id, share_with):
        if share_with is None:
            return account_id
        if share_with == account_id and account_id in self.profiles:
            return self.profiles[account_id].store_id
        if not valid_id(share_with) or share_with not in self.profiles:
            raise AccountError("Invalid sharing target")
        # Direct store ID: moving/deleting the intermediate account has no effect.
        return self.profiles[share_with].store_id

    def _replace(self, profiles):
        old = self.profiles
        self.profiles = profiles
        try:
            self.validate()
        except Exception:
            self.profiles = old
            raise

    def add(self, name, color="#3976ad", image_path="", share_with=None):
        account_id = uuid4().hex
        while account_id in self.profiles or (self.root / "accounts" / account_id).exists():
            account_id = uuid4().hex
        account = Account(account_id, name.strip(), color, image_path,
                          self._store(account_id, share_with))
        self._replace({**self.profiles, account.id: account})
        return account

    def edit(self, account_id, name, color, image_path="", share_with=None):
        if not valid_id(account_id) or account_id not in self.profiles:
            raise AccountError("Unknown account")
        account = Account(account_id, name.strip(), color, image_path,
                          self._store(account_id, share_with))
        self._replace({**self.profiles, account.id: account})
        return account

    def delete(self, account_id):
        if account_id == DEFAULT_ID or account_id == self.active_id:
            raise AccountError("Default and active accounts cannot be deleted")
        if not valid_id(account_id) or account_id not in self.profiles:
            raise AccountError("Unknown account")
        used_by = [p.name for p in self.profiles.values()
                   if p.id != account_id and p.store_id == account_id]
        if used_by:
            raise AccountError("Score store in use: " + ", ".join(used_by))
        self._replace({k: v for k, v in self.profiles.items() if k != account_id})

    def select(self, account_id):
        if not valid_id(account_id) or account_id not in self.profiles:
            raise AccountError("Unknown account")
        self.active_id = account_id

    def save(self):
        self.validate()
        try:
            current = self.path.read_bytes()
        except FileNotFoundError:
            current = None
        if current != self._original:
            raise AccountError("Account registry changed; reopen the dialog")
        raw = self.serialized()
        write_json_atomic(self.path, raw)
        # No fallible read after the atomic commit point.
        self._original = raw

    def serialized(self):
        return _json_bytes({
            "version": 1, "active_id": self.active_id,
            "profiles": [asdict(p) for p in self.profiles.values()],
        })
