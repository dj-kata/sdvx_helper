"""Offscreen widget unit tests for staging and account-management guards."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDialog

from src.account_dialog import AccountDialog, _AccountEditor
from src.accounts import Accounts, DEFAULT_ID


class AccountDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "accounts.json"
        self.accounts = Accounts(self.path)

    def _dialog(self, cls, *args):
        dialog = cls(self.accounts, *args)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def _highlight(self, dialog, account_id):
        for row in range(dialog.table.rowCount()):
            if dialog.table.item(row, 0).data(256) == account_id:
                dialog.table.selectRow(row)
                return
        self.fail("Account not displayed")

    def test_create_japanese_account_is_staged_only(self):
        editor = self._dialog(_AccountEditor, None, True)
        editor.name.setText("新しいアカウント")
        editor.color = "#abcdef"
        editor.image_path.setText("画像 保存先")
        self.assertIsNone(editor.store.currentData())
        editor.accept()
        self.assertEqual(editor.result(), QDialog.DialogCode.Accepted)
        profile = editor.result_profile
        self.assertEqual((profile.name, profile.color, profile.image_path, profile.store_id),
                         ("新しいアカウント", "#abcdef", "画像 保存先", profile.id))
        self.assertEqual(list(self.accounts.profiles), [DEFAULT_ID])
        self.assertFalse(self.path.exists())

    def test_shared_owner_represented_by_actual_peer(self):
        owner = self.accounts.add("Owner")
        borrower = self.accounts.add("Borrower", share_with=owner.id)
        self.accounts.edit(owner.id, owner.name, owner.color, share_with=DEFAULT_ID)
        editor = self._dialog(_AccountEditor, borrower.id, False)
        # Borrower is sole user of original owner's store; own store must be
        # preserved even when no other peer can represent it.
        self.assertEqual(editor.store.currentData(), borrower.id)
        editor.name.setText("Renamed borrower")
        editor.accept()
        self.assertEqual(editor.result_profile.store_id, owner.id)
        self.assertEqual(editor.result_profile.name, "Renamed borrower")

    def test_change_store_confirmation_cancel_and_accept(self):
        owner = self.accounts.add("B")
        profile = self.accounts.add("C")
        editor = self._dialog(_AccountEditor, profile.id, True)
        editor.store.setCurrentIndex(editor.store.findData(owner.id))
        with patch.object(editor, "_confirm", return_value=False):
            editor.accept()
        self.assertNotEqual(editor.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(editor.accounts.profiles[profile.id].store_id, profile.id)
        with patch.object(editor, "_confirm", return_value=True) as confirm:
            editor.accept()
        confirm.assert_called_once()
        self.assertEqual(editor.accounts.profiles[profile.id].store_id, owner.id)
        self.assertEqual(self.accounts.profiles[profile.id].store_id, profile.id)

    def test_delete_blocked_by_dependents_and_running_account(self):
        owner = self.accounts.add("B")
        borrower = self.accounts.add("C", share_with=owner.id)
        self.accounts.select(borrower.id)
        dialog = self._dialog(AccountDialog, False)
        self._highlight(dialog, owner.id)
        with patch.object(dialog, "_warning") as warning:
            dialog.delete_selected()
        self.assertIn("C", warning.call_args.args[0])
        self._highlight(dialog, DEFAULT_ID)
        dialog.switch_selected()
        self._highlight(dialog, borrower.id)
        with patch.object(dialog, "_warning") as warning:
            dialog.delete_selected()
        warning.assert_called_once()
        self.assertIn(borrower.id, dialog.accounts.profiles)
        self.assertEqual(self.accounts.active_id, borrower.id)

    def test_deletion_preserves_files_and_cancel(self):
        p = self.accounts.add("B")
        db = self.path.parent / "accounts" / p.id / "sdvx_helper.db"
        db.parent.mkdir(parents=True)
        db.write_bytes(b"test store")
        dialog = self._dialog(AccountDialog, True)
        self._highlight(dialog, p.id)
        with patch.object(dialog, "_confirm", return_value=False):
            dialog.delete_selected()
        self.assertIn(p.id, dialog.accounts.profiles)
        with patch.object(dialog, "_confirm", return_value=True):
            dialog.delete_selected()
        self.assertNotIn(p.id, dialog.accounts.profiles)
        self.assertEqual(db.read_bytes(), b"test store")
        self.assertIn(p.id, self.accounts.profiles)
        self.assertFalse(self.path.exists())

    def test_default_cannot_change_store(self):
        self.accounts.add("B")
        editor = self._dialog(_AccountEditor, DEFAULT_ID, True)
        self.assertFalse(editor.store.isEnabled())
        editor.name.setText("既存")
        editor.store.setCurrentIndex(1)
        editor.accept()
        self.assertEqual(editor.result_profile.store_id, DEFAULT_ID)

    def test_switch_confirmation_is_staged(self):
        p = self.accounts.add("B")
        dialog = self._dialog(AccountDialog, False)
        self._highlight(dialog, p.id)
        dialog.switch_selected()
        self.assertEqual(dialog.selected_id, p.id)
        with patch.object(dialog, "_confirm", return_value=False):
            dialog.accept()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
        with patch.object(dialog, "_confirm", return_value=True):
            dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.accounts.active_id, p.id)
        self.assertEqual(self.accounts.active_id, DEFAULT_ID)
        self.assertFalse(self.path.exists())
