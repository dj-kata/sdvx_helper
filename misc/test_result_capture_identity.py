"""Input-bound result settlement with the real SQLite and session-image store."""
from contextlib import chdir
from datetime import datetime
from functools import partial
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from src.capture_identity import capture_input_key
from src.classes import clear_lamp, detect_mode as Mode, difficulty
from src.define import DETECT_CAPTURE_DELAY
from src.developer_api_state import DeveloperApiState
from src.funcs import calc_chart_id
from src.result_database import ResultDatabase


class Sink:
    def __init__(self):
        self.events = []

    def play_generation(self):
        return None

    def submit(self, topic, event, **kwargs):
        self.events.append(event)
        return True

    def last_play(self):
        return next(e for e in reversed(self.events) if e["type"] == "play" and e["data"]["active"])

    def confirmed(self):
        return [e for e in self.events if e["type"] == "result" and e["data"]["status"] == "confirmed"]


class ResultCaptureIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "sdvx_helper.pyw"
        cls.window = runpy.run_path(str(source), run_name="test_result_capture_identity")["MainWindow"]

    def start(self, *, obs=False, api_on=True, spout=False):
        capture_method = "spout" if spout else "obs_websocket" if obs else "direct_window"
        self.cfg = cfg = NS(capture_method=capture_method,
                            direct_capture_title="Game A", monitor_source_name="View A",
                            developer_api_enabled=api_on, developer_api_port=8770,
                            screen_orientation_override=None, game_overlay_enabled=False,
                            result_image_cache_enabled=True, keep_on_top=False, autosave_image=False,
                            autosave_result_info_area_only=False, save_result_rivals=False, player_name="ME",
                            load_config=Mock())
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        songs = Mock(_songs={})
        songs.get_song_info.return_value.get_level.return_value = 18
        with patch("src.result_database.SongDatabase", return_value=songs):
            self.db = ResultDatabase()
        self.addCleanup(self.db.shutdown)
        # Assign after startup so the real DB has no active servers or listeners.
        self.db.config = cfg
        self.sink = Sink()
        self.reader = Mock(current_image=Image.new("RGB", (64, 32), "red"))
        logger = Mock()
        self.logger = logger
        self.globals = self.window.main_loop.__globals__
        self.enterContext(patch.dict(self.globals, logger=logger,
                                     ScreenReader=Mock(return_value=self.reader),
                                     generate_summary=Mock(), post_unknown_result_jacket=Mock()))
        self.app = app = Mock(config=cfg, song_database=songs, screen_reader=self.reader,
                              result_database=self.db, _developer_api_state=DeveloperApiState(self.sink) if api_on else None,
                              _developer_api_closing=False, _developer_api_port=8770 if api_on else None,
                              current_mode=Mode.init, current_title=None, current_diff=None,
                              detect_read_done=False, _result_capture_input_key=capture_input_key(cfg),
                              start_time_with_offset=0, play_count=0, _portal_pending_results=[],
                              _text_summary_results=[], score_viewer=None)
        methods = (
            "_apply_config_changes", "_sync_result_capture_input", "_reset_capture_reader",
            "_sync_result_spout_sample", "_reset_capture_input_state",
            "_sync_developer_api", "open_obs_dialog", "main_loop", "_on_mode_changed",
            "_reset_result_capture", "_process_detect", "_process_result", "_result_rival_rows",
            "_should_include_summary_result",
        )
        for name in methods:
            setattr(app, name, partial(getattr(self.window, name), app))
        app._result_data_key = self.window._result_data_key
        app._is_result_updated = self.window._is_result_updated
        app._reset_result_capture()
        app.obs_manager.is_spout_capture.return_value = False
        app.obs_manager.is_capture_ready.return_value = True

        def screenshot(**_kwargs):
            app.obs_manager.screen = self.reader.current_image

        app.obs_manager.screenshot.side_effect = screenshot
        if spout:
            from src.obs_websocket_manager import OBSWebSocketManager
            from src.spout_capture import SpoutCapture

            self.spout_capture = SpoutCapture()
            app.obs_manager.spout_capture = self.spout_capture
            app.obs_manager.is_spout_capture.return_value = True
            app.obs_manager.screenshot.side_effect = partial(OBSWebSocketManager.screenshot, app.obs_manager)
            self.reader.update_screen.side_effect = lambda image: setattr(self.reader, "current_image", image)
            self.publish_spout(generation=1)
        self.decide("Chart A")
        self.tick(Mode.init)

    def publish_spout(self, generation, *, missing=False, brightness=None):
        import numpy as np
        capture = self.spout_capture
        light = generation * 60 if brightness is None else brightness
        with capture._lock:
            capture._generation = generation
            capture._sequence += 1
            capture._latest_frame = None if missing else np.full((32, 64, 3), light, dtype=np.uint8)
            capture._sample_at = monotonic()

    def tick(self, mode):
        self.reader.detect_screen.return_value = mode
        self.app.main_loop()
        self.assertFalse(self.logger.error.called, self.logger.error.call_args)

    def decide(self, title):
        self.reader.read_detect_images.return_value = None
        self.reader.read_from_detect.return_value = dict(title=title, difficulty=difficulty.maximum)
        self.tick(Mode.detect)
        self.app.detect_enter_time -= DETECT_CAPTURE_DELAY + 1
        self.tick(Mode.detect)
        self.assertEqual(self.app.current_title, title)

    def result(self, title, *, diff=difficulty.maximum, mode=Mode.result, score=9123456, exscore=2345):
        self.reader.read_from_result.return_value = dict(
            title=title, difficulty=diff, score=score, exscore=exscore,
            lamp=clear_lamp.clear, detect_mode=mode, jacket_img=self.reader.current_image,
        )
        self.tick(mode)

    def rows(self):
        return [tuple(row) for row in self.db.db.execute(
            "SELECT title, difficulty, score FROM personal_results ORDER BY id"
        ).fetchall()]

    def change(self, **settings):
        prior = vars(self.cfg).copy()
        vars(self.cfg).update(settings)
        self.app._apply_config_changes(prior)

    def assert_changed_input_without_chart(self, *, mid_play=False, api_on=True):
        self.start(api_on=api_on)
        old_play = None
        if mid_play:
            self.tick(Mode.play)
            if api_on:
                old_play = self.sink.last_play()["play_id"]
        self.change(capture_method="obs_websocket")
        self.assertIsNone(self.app.current_diff)
        self.assertFalse(self.app.detect_read_done)
        self.tick(Mode.play)
        if api_on:
            event = self.sink.last_play()
            self.assertIsNone(event["data"]["music"])
            self.assertNotEqual(event["play_id"], old_play)
        self.result(None)
        self.result(None)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.sink.confirmed(), [])
        self.assertFalse(self.db._jacket_file_exists(calc_chart_id("Chart A", difficulty.maximum)))
        self.assertEqual(self.db._session_images[self.app._session_result_image_id].title,
                         "Unknown result")

    def check_decision_retry_isolation(self, *, api_on, first, title, diff, expected):
        self.start(api_on=api_on)
        self.tick(Mode.detect)
        self.app.detect_enter_time -= DETECT_CAPTURE_DELAY + 1
        self.app._write_obs_text.reset_mock()
        self.app._broadcast_nowplaying.reset_mock()
        self.app._send_discord_result.reset_mock()
        self.app._send_unknown_discord_result_once.reset_mock()
        self.reader.read_from_detect.reset_mock()
        self.reader.read_from_detect.side_effect = [
            first, dict(title="Chart X", difficulty=difficulty.exhaust,
                        difficulty_hash_matched=True)]
        self.tick(Mode.detect)
        self.tick(Mode.detect)
        self.assertEqual(self.reader.read_from_detect.call_count, 2 if api_on else 1)
        self.tick(Mode.init)
        self.tick(Mode.play)
        if api_on:
            self.assertEqual(self.sink.last_play()["data"]["music"]["title"], "Chart X")
        for _ in range(2):
            self.result(title, diff=diff)
        # The actual SQLite row and normal notification must be independent
        # of optional API-only recognition attempts.
        self.assertEqual(self.rows(), expected)
        self.assertEqual([tuple(row) for row in self.db.db.execute(
            "SELECT title, difficulty, score, exscore, lamp, level FROM personal_results ORDER BY id"
        ).fetchall()], [(t, d, score, 2345, clear_lamp.clear.value, 18) for t, d, score in expected])
        self.assertEqual(self.app._send_discord_result.call_count, len(expected))
        self.assertEqual(len(self.sink.confirmed()), len(expected) if api_on else 0)
        self.assertEqual(self.app._broadcast_nowplaying.call_count, int(first is not None))
        self.assertEqual(self.app._write_obs_text.call_count, int(first is not None))
        if first:
            self.assertEqual(self.app._broadcast_nowplaying.call_args.args[1:3],
                             (first["title"], first["difficulty"]))
        if diff is None:
            self.assertFalse(self.app._result_registered)
            self.assertFalse(self.app._send_unknown_discord_result_once.called)
            self.globals["post_unknown_result_jacket"].assert_not_called()
            # A known result difficulty still permits the original title fallback.
            for _ in range(2):
                self.result(None, diff=difficulty.maximum)
            self.assertEqual(self.rows(), [("Chart A", 3, 9123456)])
            self.assertEqual(len(self.sink.confirmed()), int(api_on))
        elif not expected:
            self.assertTrue(self.app._send_unknown_discord_result_once.called)

    def test_unknown_badge_no_settlement_or_stale_rival(self):
        self.start()
        self.tick(Mode.play)
        self.cfg.autosave_image = self.cfg.save_result_rivals = True
        self.cfg.image_save_path = "snapshots"
        self.app.save_image = partial(self.window.save_image, self.app)
        self.app._current_result_screen.return_value = self.reader.current_image
        self.assertEqual(self.app.current_diff, difficulty.maximum)
        self.db.get_cursong_rival_items = Mock(return_value=[])
        for _ in range(4):
            self.result(None, diff=None)
        self.assertEqual(self.rows(), [])
        self.assertIsNone(self.app.result_data_pre)
        self.assertFalse(self.app._result_registered)
        self.assertEqual(self.app._portal_pending_results, [])
        self.assertEqual(self.sink.confirmed(), [])
        self.globals["post_unknown_result_jacket"].assert_not_called()
        self.app._send_unknown_discord_result_once.assert_not_called()
        self.assertFalse(self.db._jacket_file_exists(calc_chart_id("Chart A",difficulty.maximum)))
        self.assertIsNone(self.app._result_image_path)
        self.assertFalse(self.db.results)
        cache = self.db._session_images[self.app._session_result_image_id]
        self.assertIsNone(cache.difficulty)
        self.assertIsNone(cache.chart_id)
        self.assertEqual(cache.title, "Unknown result")
        self.assertEqual(len(list(Path("snapshots").glob("*.png"))),1)
        manual = self.app.save_image(screen=self.reader.current_image)
        self.assertRegex(manual.name, r"^sdvx_\d{8}_\d{6}\.png$")
        self.db.get_cursong_rival_items.assert_not_called()
        self.tick(Mode.init)
        self.assertEqual(self.rows(), [])
        # The next play must not attach that anonymous file to its history.
        self.tick(Mode.play)
        self.cfg.save_result_rivals = False
        self.cfg.autosave_image = False
        self.result("Chart B", diff=difficulty.exhaust)
        self.result("Chart B", diff=difficulty.exhaust)
        self.assertEqual(self.rows(), [("Chart B", 2, 9123456)])
        self.assertIsNone(self.db.results[-1].image_path)

    def test_interrupted_badge_requires_two_new_frames(self):
        self.start()
        self.tick(Mode.play)
        self.result("Chart B",diff=difficulty.exhaust)
        self.result(None,diff=None)
        cache = self.db._session_images[self.app._session_result_image_id]
        self.assertIsNone(cache.difficulty)
        self.result("Chart B",diff=difficulty.exhaust)
        self.assertEqual(self.rows(), [])
        for _ in range(3):
            self.result("Chart B",diff=difficulty.exhaust)
        self.assertEqual(self.rows(), [("Chart B",2,9123456)])
        self.assertEqual(len(self.sink.confirmed()),1)
        self.assertEqual(len(self.app._portal_pending_results),1)
        self.assertEqual(self.db._session_images[self.app._session_result_image_id].difficulty,
                         difficulty.exhaust)
        self.globals["post_unknown_result_jacket"].assert_not_called()

    def test_same_level_result_identity_both_displays(self):
        import numpy as np
        from src import result_badge
        from src.classes import result_score_display_mode as Display
        from src.screen_reader import ScreenReader
        self.start()
        self.app.song_database.get_song_info.return_value.get_level.return_value = 15
        self.cfg.autosave_image = True
        self.cfg.image_save_path = "snapshots"
        self.app.save_image = partial(self.window.save_image, self.app)
        title = "Same level"
        for i,(mode, display, idx, diff) in enumerate([
                (Mode.result,Display.score,2,difficulty.exhaust),
                (Mode.result_exscore,Display.exscore,4,difficulty.maximum)]):
            self.tick(Mode.play)
            self.app.result_timestamp = 1797800123+i
            db = Mock()
            db.identify_jacket.return_value = title
            sr = ScreenReader(db)
            sr._img = Image.new("RGB",(1080,1920))
            pixels = result_badge.templates()[idx].reshape(21,62,3).astype(np.uint8)
            sr._img.paste(Image.fromarray(pixels),(66,875))
            sr._detect_result_score_display_mode = Mock(return_value=display)
            sr._read_lamp_from_result = Mock(return_value=clear_lamp.clear)
            sr._read_score_8digit = Mock(return_value=9123456)
            sr._read_digits_as_int = Mock(return_value=2345 if not i else 9123456)
            sr._read_digits_as_int_allow_leading_blanks = Mock(return_value=2345)
            self.reader.read_from_result.side_effect = sr.read_from_result
            self.reader.current_image = sr._img
            self.app._current_result_screen.return_value = sr._img
            for _ in range(3):
                self.tick(mode)
            self.assertEqual(db.identify_jacket.call_count,2)
            self.assertEqual(db.identify_jacket.call_args.args[1],diff)
            self.assertEqual(len(self.sink.confirmed()), i+1)
            data = self.sink.confirmed()[-1]["data"]
            self.assertEqual(data["music"]["difficulty"], str(diff))
            self.assertEqual((data["score"],data["ex_score"],data["lamp"],data["score_display"]),
                             (9123456,2345,"clear",("score","ex_score")[i]))
            self.assertIn(f"_{diff}_",self.app._result_image_path.name)
            self.assertTrue(self.app._result_image_path.is_file())
        self.assertEqual([tuple(r) for r in self.db.db.execute(
            "SELECT title,difficulty,score,exscore,lamp,level FROM personal_results ORDER BY id")],
            [(title,d,9123456,2345,clear_lamp.clear.value,15) for d in (2,3)])

    def test_failed_decision_retry_does_not_change_database_api_on(self):
        self.check_decision_retry_isolation(api_on=True, first=None, title=None,
                                            diff=difficulty.exhaust, expected=[])

    def test_failed_decision_retry_does_not_change_database_api_off(self):
        self.check_decision_retry_isolation(api_on=False, first=None, title=None,
                                            diff=difficulty.exhaust, expected=[])

    def test_unmatched_first_chart_waits_for_badge_api_on(self):
        first = dict(title="Chart A", difficulty=difficulty.maximum, difficulty_hash_matched=False)
        self.check_decision_retry_isolation(api_on=True, first=first, title=None, diff=None,
                                            expected=[])

    def test_unmatched_first_chart_waits_for_badge_api_off(self):
        first = dict(title="Chart A", difficulty=difficulty.maximum, difficulty_hash_matched=False)
        self.check_decision_retry_isolation(api_on=False, first=first, title=None, diff=None,
                                            expected=[])

    def test_result_recognized_chart_has_priority_api_on(self):
        self.check_decision_retry_isolation(api_on=True, first=None, title="Chart Y",
                                            diff=difficulty.advanced,
                                            expected=[("Chart Y", difficulty.advanced.value, 9123456)])

    def test_result_recognized_chart_has_priority_api_off(self):
        self.check_decision_retry_isolation(api_on=False, first=None, title="Chart Y",
                                            diff=difficulty.advanced,
                                            expected=[("Chart Y", difficulty.advanced.value, 9123456)])

    def test_load_switch_with_api(self):
        self.assert_changed_input_without_chart()

    def test_midplay_switch_with_api(self):
        self.assert_changed_input_without_chart(mid_play=True)

    def test_load_switch_without_api(self):
        self.assert_changed_input_without_chart(api_on=False)

    def test_midplay_switch_without_api(self):
        self.assert_changed_input_without_chart(mid_play=True, api_on=False)

    def test_unchanged_input_fallback_and_display_changes_keep_result_and_dedup(self):
        self.start()
        self.tick(Mode.play)
        expected_id = self.sink.last_play()["play_id"]
        self.result(None)
        old_image_id = self.app._session_result_image_id
        self.assertEqual(self.rows(), [])
        self.change(keep_on_top=True)
        self.result(None)
        self.result(None)
        self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456)])
        self.assertEqual(self.app._session_result_image_id, old_image_id)
        self.assertEqual(len(self.sink.confirmed()), 1)
        self.assertEqual(self.sink.confirmed()[0]["play_id"], expected_id)
        self.assertTrue(self.db._jacket_file_exists(calc_chart_id("Chart A", difficulty.maximum)))

    def test_obs_dialog_switch_before_acceptance_resets_candidate_and_image_binding(self):
        self.start(obs=True)
        self.tick(Mode.play)
        self.result("Chart B")  # A-frame; the first B-frame has the same recognized values.
        a_image_id = self.app._session_result_image_id
        a_image = self.db.get_mobile_result_image_path(a_image_id)
        before = a_image.read_bytes()

        def modal_exec():
            self.cfg.monitor_source_name = "View B"
            # The real OBS dialog may update the monitor while the Qt timer is running.
            self.reader.current_image = Image.new("RGB", (64, 32), "blue")
            self.assertEqual(self.app.current_mode, Mode.result)
            self.result("Chart B")
            self.assertEqual(self.rows(), [])  # A's observation cannot count as B's first.
            self.assertNotEqual(self.app._session_result_image_id, a_image_id)
            self.assertEqual(a_image.read_bytes(), before)
            return True

        modal = Mock()
        modal.exec.side_effect = modal_exec
        with patch.dict(self.globals, OBSControlDialog=Mock(return_value=modal)):
            self.app.open_obs_dialog()
        b_image_id = self.app._session_result_image_id
        self.result("Chart B")
        self.result("Chart B")
        self.assertEqual(self.rows(), [("Chart B", difficulty.maximum.value, 9123456)])
        self.assertEqual(len(self.sink.confirmed()), 1)
        self.assertEqual(self.sink.confirmed()[0]["data"]["music"]["title"], "Chart B")
        self.assertEqual(self.db.results[0].session_image_id, b_image_id)
        self.assertEqual(a_image.read_bytes(), before)
        self.assertFalse(self.db._jacket_file_exists(calc_chart_id("Chart A", difficulty.maximum)))
        self.assertTrue(self.db._jacket_file_exists(calc_chart_id("Chart B", difficulty.maximum)))

    def test_switch_on_detect_restarts_read_and_uses_only_new_fallback(self):
        self.start(obs=True)
        self.decide("Chart A")
        self.app._last_select_cursong_key = ("Chart A", difficulty.maximum)
        self.assertTrue(self.app.detect_read_done)
        calls = self.reader.read_from_detect.call_count
        with patch("time.time", return_value=1000):
            self.change(monitor_source_name="View B")
            self.assertIsNone(self.app._last_select_cursong_key)
            self.reader.read_from_detect.return_value = dict(title="Chart B", difficulty=difficulty.exhaust)
            # No mode transition: B is already on detect. It must still get a fresh read window.
            self.tick(Mode.detect)
            self.assertIsNone(self.app.current_title)
            self.assertEqual(self.reader.read_from_detect.call_count, calls)
            self.app.detect_enter_time -= DETECT_CAPTURE_DELAY + 1
            self.tick(Mode.detect)
        self.tick(Mode.init)
        self.tick(Mode.play)
        self.assertEqual(self.sink.last_play()["data"]["music"]["title"], "Chart B")
        self.result(None, diff=None)
        self.result(None, diff=None)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.app._result_registered)
        self.result(None, diff=difficulty.exhaust)
        self.result(None, diff=difficulty.exhaust)
        self.assertEqual(self.rows(), [("Chart B", difficulty.exhaust.value, 9123456)])

    def verify_no_mirrored_duplicate(self, *, api_on=True, obs=False):
        self.start(api_on=api_on, obs=obs)
        stamp = 1700000000

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(stamp, tz)

        with patch.dict(self.globals, datetime=NS(datetime=Clock)):
            self.tick(Mode.play)
            self.result("Chart A")
            self.result("Chart A")
            original_images = list(self.db._session_images)
            self.assertEqual(len(original_images), 1)
            image_id = original_images[0]
            self.assertEqual(self.db.results[0].session_image_id, image_id)
            self.assertEqual(self.db.results[0].timestamp, stamp)

            stamp += 3
            self.change(**({"monitor_source_name": "View B"} if obs
                           else {"capture_method": "obs_websocket"}))
            self.result("Chart A")
            self.assertFalse(self.app._result_registered)  # B needs two independent reads.
            self.result("Chart A")
            self.assertTrue(self.app._result_registered)
            self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456)])
            self.assertEqual(list(self.db._session_images), original_images)
            self.assertEqual(self.app.play_count, 1)
            self.app._send_discord_result.assert_called_once()
            self.assertEqual(len(self.sink.confirmed()), int(api_on))

            # A positively observed new play can legitimately achieve the same result.
            stamp += 120
            self.tick(Mode.play)
            self.result("Chart A")
            self.result("Chart A")
            self.assertEqual([r.timestamp for r in self.db.results],
                             [1700000000, stamp])
            self.assertEqual(len(self.db._session_images), 2)
            self.assertEqual(self.app.play_count, 2)
            self.assertEqual(self.app._send_discord_result.call_count, 2)
            self.assertEqual(len(self.sink.confirmed()), 2 * int(api_on))

    def test_mirrored_result_direct_to_obs_is_not_saved_twice(self):
        self.verify_no_mirrored_duplicate()

    def test_mirrored_result_without_api_is_not_saved_twice(self):
        self.verify_no_mirrored_duplicate(api_on=False)

    def test_mirrored_result_different_obs_monitor_is_not_saved_twice(self):
        self.verify_no_mirrored_duplicate(obs=True)

    def test_different_result_after_source_switch_keeps_second_image_and_notice(self):
        self.start(obs=True)
        self.tick(Mode.play)
        self.result("Chart A")
        self.result("Chart A")
        first_id = self.app._session_result_image_id
        self.change(monitor_source_name="View B")
        self.result("Chart B")
        self.assertEqual(len(self.rows()), 1)
        self.result("Chart B")
        self.assertEqual([row[0] for row in self.rows()], ["Chart A", "Chart B"])
        self.assertEqual([event["data"]["music"]["title"] for event in self.sink.confirmed()],
                         ["Chart A", "Chart B"])
        self.assertEqual(self.app.play_count, 2)
        self.assertEqual(self.app._send_discord_result.call_count, 2)
        self.assertEqual(len(self.db._session_images), 2)
        self.assertNotEqual(first_id, self.app._session_result_image_id)

    def test_registered_flag_and_difficulty_do_not_cross_sources(self):
        self.start(obs=True)
        self.tick(Mode.play)
        self.result(None)
        self.result(None)
        self.assertTrue(self.app._result_registered)
        self.change(monitor_source_name="View B")
        self.result("Chart B", diff=None)
        self.result("Chart B", diff=None)
        self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456)])
        self.assertFalse(self.app._result_registered)
        self.result("Chart B", diff=difficulty.exhaust, mode=Mode.result_exscore)
        self.assertEqual(len(self.rows()), 1)
        self.result("Chart B", diff=difficulty.exhaust, mode=Mode.result_exscore)
        self.result("Chart B", diff=difficulty.exhaust, mode=Mode.result_exscore)
        self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456),
                                       ("Chart B", difficulty.exhaust.value, 9123456)])
        self.assertEqual([e["data"]["music"]["title"] for e in self.sink.confirmed()],
                         ["Chart A", "Chart B"])

    def assert_spout_reconnect(self, *, api_on, title):
        self.start(api_on=api_on, spout=True)
        self.publish_spout(1)
        self.tick(Mode.play)
        old_play = self.sink.last_play() if api_on else None
        self.assertEqual(self.app.current_title, "Chart A")
        self.result(None)
        old_image_id = self.app._session_result_image_id
        old_image = self.db.get_mobile_result_image_path(old_image_id)
        old_image_content = old_image.read_bytes()
        self.assertEqual(self.rows(), [])

        self.publish_spout(1, missing=True)
        self.tick(Mode.result)
        self.publish_spout(2)
        self.tick(Mode.play)
        self.assertIsNone(self.app.current_title)
        self.assertIsNone(self.app.current_diff)
        self.assertFalse(self.app.detect_read_done)
        if old_play:
            new_play = self.sink.last_play()
            self.assertNotEqual(old_play["play_id"], new_play["play_id"])
            self.assertIsNone(new_play["data"]["music"])
        for _ in range(3):
            self.publish_spout(2)
            self.result(title)
        rows = [("Chart B", difficulty.maximum.value, 9123456)] if title else []
        self.assertEqual(self.rows(), rows)
        self.assertEqual(len(self.sink.confirmed()), int(bool(title) and api_on))
        self.assertFalse(self.db._jacket_file_exists(calc_chart_id("Chart A", difficulty.maximum)))
        self.assertNotEqual(self.app._session_result_image_id, old_image_id)
        self.assertEqual(old_image.read_bytes(), old_image_content)
        if title:
            self.assertTrue(self.db._jacket_file_exists(calc_chart_id(title, difficulty.maximum)))
            self.assertEqual(self.db.results[0].session_image_id, self.app._session_result_image_id)

    def test_same_spout_sender_reconnect_does_not_use_old_title_api_on(self):
        self.assert_spout_reconnect(api_on=True, title=None)

    def test_same_spout_sender_reconnect_does_not_use_old_title_api_off(self):
        self.assert_spout_reconnect(api_on=False, title=None)

    def test_same_spout_sender_reconnect_saves_new_recognized_title(self):
        self.assert_spout_reconnect(api_on=True, title="Chart B")

    def test_same_spout_generation_short_gap_preserves_chart_and_uses_one_sample(self):
        self.start(spout=True, api_on=False)
        self.publish_spout(1)
        self.tick(Mode.play)
        self.publish_spout(1, missing=True)
        self.tick(Mode.play)
        self.assertEqual(self.app.current_title, "Chart A")
        with patch.object(self.spout_capture, "latest_sample", wraps=self.spout_capture.latest_sample) as read:
            for _ in range(2):
                self.publish_spout(1)
                self.result(None)
            self.assertEqual(read.call_count, 2)
        self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456)])

    def verify_partial_ex_result(self, first, second, *, api_on=True, spout=False, duplicate=True):
        self.start(api_on=api_on, spout=spout)
        stamp = 1700000000

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(stamp, tz)

        with patch.dict(self.globals, datetime=NS(datetime=Clock)):
            generation = 1

            def read(exscore):
                if spout:
                    self.publish_spout(generation)
                self.result("Chart A", exscore=exscore)

            if spout:
                self.publish_spout(generation)
            self.tick(Mode.play)
            read(first)
            read(first)
            image_id = self.app._session_result_image_id
            stamp += 3
            if spout:
                generation += 1
            else:
                self.change(capture_method="obs_websocket")
            read(second)
            self.assertEqual(len(self.rows()), 1)
            read(second)

            expected = [first] if duplicate else [first, second]
            ex_rows = self.db.db.execute(
                "SELECT exscore FROM personal_results ORDER BY id"
            ).fetchall()
            self.assertEqual([r[0] for r in ex_rows], expected)
            self.assertEqual(self.db.results[0].session_image_id, image_id)
            self.assertEqual(len(self.db._session_images), len(expected))
            self.assertEqual(self.app.play_count, len(expected))
            self.assertEqual(self.app._send_discord_result.call_count, len(expected))
            confirmations = [e["data"]["ex_score"] for e in self.sink.confirmed()]
            self.assertEqual(confirmations, expected if api_on else [])

    def test_ex_becomes_unreadable_after_switch_without_duplicate(self):
        self.verify_partial_ex_result(2345, None)

    def test_ex_becomes_unreadable_without_api(self):
        self.verify_partial_ex_result(2345, None, api_on=False)

    def test_ex_becomes_readable_after_switch_without_duplicate(self):
        self.verify_partial_ex_result(None, 2345)

    def test_zero_ex_becomes_unreadable_without_duplicate(self):
        self.verify_partial_ex_result(0, None)

    def test_ex_becomes_unreadable_after_spout_reconnect(self):
        self.verify_partial_ex_result(2345, None, spout=True)

    def test_different_known_ex_values_do_not_match(self):
        self.verify_partial_ex_result(0, 2345, duplicate=False)

    def test_ex_variation_does_not_count_as_stable_on_new_source(self):
        self.start()
        self.tick(Mode.play)
        self.result("Chart A")
        self.result("Chart A")
        self.change(capture_method="obs_websocket")
        self.result("Chart A", exscore=None)
        self.result("Chart A", exscore=2345)
        self.assertFalse(self.app._result_registered)
        self.result("Chart A", exscore=2345)
        self.assertTrue(self.app._result_registered)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(self.db._session_images), 1)

    def test_spout_reconnect_while_same_result_visible_does_not_duplicate(self):
        self.start(spout=True)
        stamp = 1700000000

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(stamp, tz)

        with patch.dict(self.globals, datetime=NS(datetime=Clock)):
            self.publish_spout(1)
            self.tick(Mode.play)
            for _ in range(2):
                self.publish_spout(1)
                self.result("Chart A")
            first_id = self.app._session_result_image_id

            stamp += 3
            self.publish_spout(1, missing=True)
            self.tick(Mode.result)
            for _ in range(2):
                self.publish_spout(2)
                self.result("Chart A")

            self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456)])
            self.assertEqual(list(self.db._session_images), [first_id])
            self.assertEqual(len(self.sink.confirmed()), 1)
            self.assertEqual(self.app.play_count, 1)
            self.app._send_discord_result.assert_called_once()

    def verify_repeated_spout_result(self, *, api_on):
        self.start(spout=True, api_on=api_on)
        self.publish_spout(1)
        self.tick(Mode.play)
        self.publish_spout(2, brightness=20)
        self.result("Chart B", score=9923456)
        image_id = self.app._session_result_image_id
        image_path = self.db.get_mobile_result_image_path(image_id)
        with Image.open(image_path) as preview:
            self.assertEqual(preview.getpixel((0, 0)), (20, 20, 20))

        token, sample_at = self.app.obs_manager.capture_sample, self.app.obs_manager.capture_sample_at
        reads = self.reader.read_from_result.call_count
        detections = self.reader.detect_screen.call_count
        # No new pixels: MainWindow's next tick receives the same real cached sample.
        self.result("Chart B", score=9923456)
        self.assertEqual((self.app.obs_manager.capture_sample, self.app.obs_manager.capture_sample_at),
                         (token, sample_at))
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.reader.read_from_result.call_count, reads)
        self.assertEqual(self.reader.detect_screen.call_count, detections + 1)
        self.assertEqual(self.sink.confirmed(), [])

        for value in (120, 180):
            self.publish_spout(2, brightness=value)
            self.result("Chart B")
        self.assertEqual(self.rows(), [("Chart B", difficulty.maximum.value, 9123456)])
        self.assertEqual(list(self.db._session_images), [image_id])
        self.assertEqual(self.db.results[0].session_image_id, image_id)
        with Image.open(image_path) as confirmed:
            self.assertEqual(confirmed.getpixel((0, 0)), (180, 180, 180))
        self.assertEqual([event["data"]["score"] for event in self.sink.confirmed()],
                         [9123456] if api_on else [])
        self.assertEqual(self.app.play_count, 1)
        self.app._send_discord_result.assert_called_once()

    def test_spout_repeated_sample_cannot_confirm_or_leave_wrong_image(self):
        self.verify_repeated_spout_result(api_on=True)

    def test_spout_repeated_sample_with_api_off(self):
        self.verify_repeated_spout_result(api_on=False)

    def check_fading_footer(self, api_on, *, obs=False, spout=False):
        import numpy as np
        import json
        from time import sleep
        from websockets.sync.client import connect
        from misc.test_portrait_bounds import client, fade
        from src.classes import screen_orientation
        from src.developer_api_transport import DeveloperApiServer
        from src.screen_reader import ScreenReader

        self.start(api_on=api_on, obs=obs, spout=spout)
        if api_on:
            server = DeveloperApiServer(0)
            state = DeveloperApiState(server)
            self.app._developer_api_state = state
            server.start(state.initial())
            self.addCleanup(server.stop, 3)
            deadline = monotonic() + 5
            while not server.bound_port and monotonic() < deadline:
                sleep(.01)
            peer = self.enterContext(connect(
                f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=result", proxy=None))
            self.assertEqual(json.loads(peer.recv(timeout=3))["data"]["status"], "inactive")
        self.tick(Mode.play)
        if api_on:
            original = state._play_id
            self.assertIsNotNone(original)
        # Real geometry, markers and settlement. Hold parsed result fields fixed.
        real = ScreenReader(Mock(), screen_orientation.top_up)
        self.reader.update_screen.side_effect = real.update_screen
        self.reader.detect_screen.side_effect = real.detect_screen
        frame = client()
        for rows in (0, 21, 0, 14, 0, 21):
            self.reader.current_image = fade(frame, rows)
            if spout:
                with self.spout_capture._lock:
                    self.spout_capture._latest_frame = np.array(self.reader.current_image)
                    self.spout_capture._sequence += 1
                    self.spout_capture._sample_at = monotonic()
            self.result("Chart A", mode=Mode.result_exscore)
        self.assertEqual(self.rows(), [("Chart A", difficulty.maximum.value, 9123456)])
        self.assertEqual(self.db.db.execute("SELECT exscore FROM personal_results").fetchone()[0], 2345)
        if api_on:
            events = [json.loads(peer.recv(timeout=3)) for _ in range(2)]
            self.assertEqual([e["data"]["status"] for e in events], ["pending", "confirmed"])
            self.assertEqual([e["play_id"] for e in events], [original, original])
            with self.assertRaises(TimeoutError):
                peer.recv(timeout=.2)
        else:
            self.assertFalse(self.sink.events)

    def test_footer_wire(self):
        self.check_fading_footer(True)

    def test_footer_offline(self):
        self.check_fading_footer(False)

    def test_footer_obs(self):
        self.check_fading_footer(False, obs=True)

    def test_footer_spout(self):
        self.check_fading_footer(False, spout=True)

    def test_held_selection_clears_api_candidate(self):
        self.start()
        self.reader.select_held = True
        self.app._process_select.side_effect = lambda: self.app._developer_api_state.selection(
            "Previous", difficulty.maximum, 18)
        self.tick(Mode.select)
        self.tick(Mode.play)
        self.assertIsNone(self.sink.last_play()["data"]["music"])
