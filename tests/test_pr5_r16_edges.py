"""Additional R16 cases for PR1 exclusion ordering and read-only verification."""
import unittest

from tests import test_pr5_r16 as original
from tools import demo_select_propose as demo


class ExclusionEdges(unittest.TestCase):
    setUp = original.ExclusionIntegrity.setUp
    round_trip = original.ExclusionIntegrity.round_trip
    skip_info = staticmethod(original.ExclusionIntegrity.skip_info)

    def assert_verified(self, s, exported, dest):
        before = {p.name: p.read_bytes() for p in dest.iterdir() if p.is_file()}
        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["normal_approved"], 1)
        self.assertEqual(before, {p.name: p.read_bytes() for p in dest.iterdir() if p.is_file()})

    def assert_tamper_rejected(self, s, exported, dest, mutate):
        report, row = self.skip_info(dest)
        mutate(row)
        demo.write_json(dest / "review.json", report)
        ledger = s.ledger(exported=exported, registration=dest)
        self.assertEqual(ledger["registration_state"], "registration_failed")
        self.assertIsNone(ledger["registration_missing_keys"])

    def test_missing_jacket_takes_precedence_over_transition(self):
        (self.skip / "jacket.png").unlink()
        s, export, dest = self.round_trip("missing_jacket", True)
        _, row = self.skip_info(dest)
        self.assertNotIn("hash", row)
        self.assertNotEqual(row["error"], "transition")
        self.assert_verified(s, export, dest)
        self.assert_tamper_rejected(s, export, dest, lambda r: r.update(error="transition"))

    def test_corrupt_jacket_takes_precedence_over_transition(self):
        (self.skip / "jacket.png").write_bytes(b"not a PNG")
        s, export, dest = self.round_trip("bad_jacket", True)
        _, row = self.skip_info(dest)
        self.assertNotIn("hash", row)
        self.assertNotEqual(row["error"], "transition")
        self.assert_verified(s, export, dest)
        self.assert_tamper_rejected(s, export, dest, lambda r: r.update(error="transition"))

    def test_stable_incomplete_capture_hash_must_match(self):
        s, export, dest = self.round_trip("stable_hash", False)
        self.assert_verified(s, export, dest)
        self.assert_tamper_rejected(s, export, dest, lambda r: r.update(hash="e" * 64))

    def test_excluded_capture_null_hash_is_not_absent(self):
        s, export, dest = self.round_trip("null_hash", True)
        self.assert_verified(s, export, dest)
        self.assert_tamper_rejected(s, export, dest, lambda r: r.update(hash=None))

    def test_missing_title_report_must_match(self):
        s, export, dest = self.round_trip("missing_title", True)
        self.assert_verified(s, export, dest)
        self.assert_tamper_rejected(s, export, dest, lambda r: r.update(missing_titles=[]))


if __name__ == "__main__":
    unittest.main()
