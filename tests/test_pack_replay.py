"""No game, sender, live capture, submissions or registration."""
from hashlib import sha256
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from tools import pack_replay, pack_manual
from tests import test_pack_archive


class Replay(unittest.TestCase):
    def setUp(self):
        self.fixture = test_pack_archive.Archive()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.enterContext(patch("tools.select_collection_route.Win.__init__", side_effect=AssertionError))
        self.enterContext(patch("tools.select_collection_route.Win.tap", side_effect=AssertionError))

    def test_full_and_partial_in_both_orders(self):
        for count in (7, 3):
            src = self.fixture.build(self.fixture.paths[:count],
                                     "boundary" if count == 7 else "timeout")
            before = sha256(src.read_bytes()).digest()
            contents = set(self.fixture.root.rglob("*"))
            for reverse in (True, False):
                report = pack_replay.replay(src, reverse=reverse)
                self.assertTrue(report["simulation"])
                self.assertTrue(report["roundtrip"], report)
                self.assertEqual(report["charts"], count)
                self.assertEqual(report["groups"][0]["slot"], (4 if count == 7 else 3) if reverse else 1)
                self.assertEqual(set(self.fixture.root.rglob("*")), contents)
                self.assertEqual(sha256(src.read_bytes()).digest(), before)

    def test_original_validation_and_uncertainty(self):
        src = self.fixture.build()
        with patch.object(pack_manual, "explicit_boundary", return_value="ambiguous"):
            result = pack_replay.replay(src)
            self.assertFalse(result["roundtrip"])
        with ZipFile(src, "a") as bundle:
            bundle.writestr("unwanted.txt", b"not a capture")
        with self.assertRaises(ValueError):
            pack_replay.replay(src)
