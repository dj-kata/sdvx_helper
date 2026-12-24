"""Check delete-result UI decisions without creating a window or contacting Portal."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.score_viewer import ScoreViewer


class PortalDeleteResultTests(unittest.TestCase):
    def test_delete_result_refreshes_and_warns_only_on_unconfirmed_result(self):
        for status in (None, 302, 401, 403, 500, 200):
            with self.subTest(status=status):
                viewer = Mock()
                viewer._portal_table.selectedItems.return_value = []
                response = (None if status is None else
                            SimpleNamespace(status_code=status, text="untrusted-response"))
                with patch("src.score_viewer.QMessageBox.warning") as warn:
                    ScoreViewer._on_portal_delete_result(viewer, response)
                    viewer._show_portal_uploads.assert_called_once_with(
                        viewer._selected_title, viewer._selected_diff)
                    self.assertIsNone(viewer._pending_delete_entry)
                    self.assertIsNone(viewer._delete_worker)
                    viewer._portal_del_btn.setText.assert_called_once_with("選択を削除")
                    if status == 200:
                        warn.assert_not_called()
                    else:
                        warn.assert_called_once()
                        msg = warn.call_args.args[2]
                        self.assertNotIn("ローカルの記録は削除しました", msg)
                        self.assertNotIn("untrusted-response", msg)
                        if status is not None:
                            self.assertIn("送信履歴は保持しました", msg)
                        else:
                            self.assertIn("Portalの状態", msg)


if __name__ == "__main__":
    unittest.main()
