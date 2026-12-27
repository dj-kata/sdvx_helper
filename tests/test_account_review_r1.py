"""Persisted account records must explicitly identify their score store."""
import json
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.accounts import Accounts, AccountError


class AccountR1Tests(unittest.TestCase):
    def test_persisted_missing_store_id_does_not_select_default_db(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            accounts = Accounts(root / "accounts.json")
            b = accounts.add("B")
            accounts.select(b.id)
            accounts.save()
            default_db = root / "sdvx_helper.db"
            default_db.write_bytes(b"synthetic-existing-default")
            data = json.loads(accounts.path.read_text(encoding="utf-8"))
            del next(x for x in data["profiles"] if x["id"] == b.id)["store_id"]
            accounts.path.write_text(json.dumps(data), encoding="utf-8")
            with patch("src.database_sqlite.sqlite3.connect") as connect:
                with self.assertRaises(AccountError):
                    Accounts(accounts.path)
                connect.assert_not_called()
            self.assertEqual(default_db.read_bytes(), b"synthetic-existing-default")
            # Exercise the startup constructor's actual ordering: registry
            # validation precedes construction of Config/ResultDatabase.
            import ast
            source = ast.parse(Path("sdvx_helper.pyw").read_text(encoding="utf-8"))
            cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
            method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
            scope = {"Accounts": lambda: Accounts(accounts.path), "Config": Mock(), "ResultDatabase": Mock()}
            exec(compile(ast.Module([method], type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
            with self.assertRaises(AccountError):
                scope["__init__"](NS())
            scope["Config"].assert_not_called()
            scope["ResultDatabase"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
