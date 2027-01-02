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
        automatic = self.install(self.approved)
        self.assertEqual(set(automatic.hybrid.limits), {"nov"})
        self.assertEqual(self.c.reader.read_from_select()["title"], "A")
        self.assertFalse(automatic.last["switched"])
        self.assertIsNone(self.install(None))
        self.assertEqual(self.c.reader.read_from_select()["title"], "A")

    def test_v4_remote_approval_cycle_and_cache(self):
        from src import musiclist_v4 as v, songinfo

        db = self.c.songs
        for approval, active in ((None, False), (self.approved, True),
                                 (dict(self.approved, state="candidate"), False),
                                 (None, False), (self.approved, True)):
            raw = v.encode(self.payload, self.addon, json.dumps(approval).encode())
            with patch.object(songinfo, "_download", return_value=raw):
                update = songinfo.update_musiclist_from_remote(db)
            self.assertEqual(update.sha, v.digest(raw))
            db.publish(update, "test")
            for current in (db, songinfo.SongDatabase()):
                index = current._snapshot.shadow
                self.assertIsNone(index.last)
                self.assertEqual(index.origin, "embedded")
                if active:
                    self.assertEqual(set(index.hybrid.limits), {"nov"})
                else:
                    self.assertIsNone(index.hybrid)
            self.c.reader.read_from_select()
            self.assertIs(db._snapshot.shadow.last["switched"], active)
        stale = v.encode(self.payload, self.addon+b" ", json.dumps(self.approved).encode())
        self.assertIsNone(db._prepare(stale).shadow.hybrid)

    def test_external_cannot_borrow_embedded(self):
        from src import musiclist_v4 as v

        raw = v.encode(self.payload, self.addon, json.dumps(self.approved).encode())
        os.environ.update(SDVXH_SELECT_ADDON=str(self.c.addon), SDVXH_SELECT_CONDITION="jp")
        del os.environ["SDVXH_SELECT_APPROVAL"]
        index = self.c.songs._prepare(raw).shadow
        self.assertEqual(index.origin, "external")
        self.assertFalse(index.hybrid.limits)
        os.environ["SDVXH_SELECT_ADDON"] += ".missing"
        self.assertIsNone(self.c.songs._prepare(raw).shadow)

    def test_gui_revocation_discards_old_selection(self):
        from unittest.mock import Mock
        from src import musiclist_v4 as v
        from src.classes import detect_mode
        from tests.test_pr64_review import methods

        gui = methods("sdvx_helper.pyw", "MainWindow",
                      ["_on_musiclist_update_finished", "_hold_select"])()
        gui._account_closing = False
        gui._restart = gui._account_pending_registry = None
        gui.song_database = db = self.c.songs
        gui.result_database = Mock(song_database=db)
        gui.screen_reader = self.c.reader
        gui.current_mode = detect_mode.select
        gui.current_title = "A"
        gui.score_viewer = Mock()
        gui._write_obs_text = Mock()
        gui._select_frame_source = ("spout", True)
        gui.screen_reader.select_edit_token = b"old"
        self.install(self.approved)
        update = db._prepare(v.encode(self.payload, self.addon))
        gui._on_musiclist_update_finished(update)
        self.assertIs(gui.result_database.song_database._snapshot, update)
        self.assertIsNone(gui.current_title)
        self.assertIsNone(gui.screen_reader.select_edit_token)
        self.assertIsNone(gui._select_frame_source)
        gui.result_database.ws_server.clear_selection.assert_called_once()
        gui._write_obs_text.assert_called_once_with("")
        gui.result_database.broadcast_vf_data.assert_called_once_with()
        gui.result_database.broadcast_stats_data.assert_called_once_with()
