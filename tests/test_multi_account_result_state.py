"""Account-switch availability across result lifecycle, with actual SQLite."""
import sqlite3
import unittest
from unittest.mock import patch

from misc import test_result_capture_identity as capture
from src.classes import detect_mode as Mode


class AccountResultStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture.ResultCaptureIdentityTests.setUpClass()

    def start(self, *, spout=False):
        h = capture.ResultCaptureIdentityTests()
        self.addCleanup(h.doCleanups)
        h.start(api_on=False, spout=spout)
        h.app._account_unfinished = False
        h.app._account_busy.return_value = False
        return h

    def assert_select_available(self, h):
        h.tick(Mode.select)
        self.assertFalse(h.app._account_unfinished)
        self.assertTrue(h.window._can_change_account(h.app))

    def test_play_direct_to_select_aborted(self):
        h = self.start()
        h.tick(Mode.play)
        self.assertTrue(h.app._account_unfinished)
        self.assert_select_available(h)
        self.assertEqual(h.rows(), [])

    def test_play_init_select_only_positive_selection_releases(self):
        h = self.start()
        h.tick(Mode.play)
        h.tick(Mode.init)
        self.assertTrue(h.app._account_unfinished)
        self.assertFalse(h.window._can_change_account(h.app))
        self.assert_select_available(h)
        self.assertEqual(h.rows(), [])

    def test_unrecognized_result_then_select_has_no_unsaved_validated_result(self):
        h = self.start()
        h.tick(Mode.play)
        h.reader.read_from_result.return_value = None
        h.tick(Mode.result)
        h.tick(Mode.result)
        self.assertTrue(h.app._account_unfinished)
        self.assertFalse(h.window._can_change_account(h.app))
        self.assert_select_available(h)
        self.assertEqual(h.rows(), [])

    def test_capture_disconnect_reconnect_selection_is_positive_end(self):
        h = self.start()
        h.tick(Mode.play)
        h.app.obs_manager.is_capture_ready.return_value = False
        h.tick(Mode.init)
        self.assertTrue(h.app._account_unfinished)
        self.assertFalse(h.window._can_change_account(h.app))
        h.app.obs_manager.is_capture_ready.return_value = True
        self.assert_select_available(h)
        self.assertEqual(h.rows(), [])

    def test_spout_generation_change_without_result_allows_positive_selection(self):
        h = self.start(spout=True)
        h.publish_spout(generation=1)
        h.tick(Mode.play)
        h.publish_spout(generation=1, missing=True)
        h.tick(Mode.init)
        self.assertTrue(h.app._account_unfinished)
        h.publish_spout(generation=2)
        self.assert_select_available(h)
        self.assertEqual(h.rows(), [])

    def test_single_unsettled_observation_is_not_a_failed_db_write(self):
        h = self.start()
        h.tick(Mode.play)
        h.result("Chart A")
        self.assertEqual(h.rows(), [])
        self.assert_select_available(h)

    def test_successful_save_then_select(self):
        h = self.start()
        h.tick(Mode.play)
        h.result("Chart A")
        h.result("Chart A")
        self.assertEqual(len(h.rows()), 1)
        self.assert_select_available(h)

    def failed_add(self, h):
        h.tick(Mode.play)
        h.result("Chart A")
        with patch.object(h.db.db, "insert_personal_result",
                          side_effect=sqlite3.OperationalError("synthetic disk full")):
            h.app.main_loop()
        self.assertTrue(h.logger.error.called)
        h.logger.error.reset_mock()
        self.assertEqual(h.rows(), [])
        self.assertFalse(h.app._result_registered)

    def test_failed_save_remains_blocked_on_select_and_later_successful_play(self):
        h = self.start()
        self.failed_add(h)
        h.tick(Mode.select)
        self.assertTrue(h.app._account_unfinished)
        self.assertFalse(h.window._can_change_account(h.app))
        h.tick(Mode.play)
        h.result("Chart B")
        h.result("Chart B")
        h.tick(Mode.select)
        self.assertEqual(len(h.rows()), 1)
        self.assertTrue(h.app._account_unfinished)
        self.assertFalse(h.window._can_change_account(h.app))

    def test_successful_retry_of_same_unsaved_result_releases(self):
        h = self.start()
        self.failed_add(h)
        h.result("Chart A")
        self.assertEqual(len(h.rows()), 1)
        self.assert_select_available(h)

    def test_redundant_commit_failure_after_add_keeps_switch_blocked_without_retry(self):
        h = self.start()
        h.tick(Mode.play)
        h.result("Chart A")
        with patch.object(h.db, "save", side_effect=sqlite3.OperationalError("synthetic save failure")):
            h.app.main_loop()
        self.assertTrue(h.logger.error.called)
        h.logger.error.reset_mock()
        self.assertTrue(h.app._result_registered)
        self.assertEqual(len(h.rows()), 1)
        h.result("Chart A")
        self.assertEqual(len(h.rows()), 1)
        h.tick(Mode.select)
        self.assertTrue(h.app._account_unfinished)
        self.assertFalse(h.window._can_change_account(h.app))


if __name__ == "__main__":
    unittest.main()
