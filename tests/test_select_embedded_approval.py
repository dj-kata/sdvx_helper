"""Synthetic, in-memory contract across the C envelope / D decision boundary."""
import json
import os
import unittest
from unittest.mock import patch

from src.select_shadow import load_shadow
from tests import test_select_hybrid as fixtures


class Embedded(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.HybridTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.reload()
        self.c = fixture.c
        self.payload = self.c.master.read_bytes()
        self.addon = self.c.addon.read_bytes()
        self.approved = fixture.approval
        self.assertGreater(len(json.dumps(self.approved).encode()), 1024)
        # Even though SDVXH_SELECT_APPROVAL still points at a valid external
        # file, an embedded addon must only use its own approval.
        os.environ.pop("SDVXH_SELECT_ADDON")
        os.environ.pop("SDVXH_SELECT_CONDITION")

    def install(self, approval, *, addon=None):
        db = self.c.songs
        snapshot = db._snapshot
        index = load_shadow(self.payload, self.c.db["titles"], snapshot.shadow,
                            embedded=addon or self.addon, approval=approval)
        self.assertIsNot(index, snapshot.shadow)
        db._snapshot = snapshot._replace(shadow=index)
        return index

    def test_approval_only_updates_and_no_inheritance(self):
        for bad in (None, {}, dict(self.approved, approval_version=2),
                    dict(self.approved, approval_version=True),
                    dict(self.approved, state="candidate"), dict(self.approved, master="b"*64),
                    dict(self.approved, addon_sha256="c"*64), dict(self.approved, screen="result"),
                    dict(self.approved, algorithm="other"), dict(self.approved, logic="unknown")):
            active = self.install(self.approved)
            self.assertEqual(set(active.hybrid.limits), {"nov"})
            self.assertEqual(self.c.reader.read_from_select()["title"], "A")
            self.assertTrue(active.last["switched"])
            current = self.install(bad)
            self.assertIsNone(current.hybrid)
            self.assertIsNone(current.last)
            self.assertEqual(self.c.reader.read_from_select()["title"], "A")
            self.assertFalse(current.last["switched"])
        self.assertIsNone(self.install(self.approved, addon=self.addon+b" ").hybrid)

    def test_mode_and_runtime_source(self):
        with patch.dict(os.environ, SDVXH_SELECT_MODE="shadow"):
            index = self.install(self.approved)
            self.assertIsNone(index.hybrid)
            self.c.reader.read_from_select()
            self.assertFalse(index.last["switched"])
        index = self.install(self.approved)
        self.c.songs.set_select_source(spout=False, japanese=True)
        self.c.reader.read_from_select()
        self.assertFalse(index.last["switched"])
        os.environ.pop("SDVXH_SELECT_MODE")
        self.assertIsNone(self.install(self.approved))
        self.assertEqual(self.c.reader.read_from_select()["title"], "A")
