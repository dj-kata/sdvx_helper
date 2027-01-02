import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from src.result_database import ResultDatabase
from src.websocket_server import DataWebSocketServer
from tests.test_pr64_review import Main
from tools.select_transition import Trace


class TraceTests(unittest.TestCase):
    def test_separate_repeated_samples_and_write_error(self):
        with TemporaryDirectory() as home:
            root = Path(home)
            trace = Trace(root, 2)
            # Windows monotonic readings can tie during a fast crop/PNG write.
            with patch("tools.select_transition.time") as clock:
                t = trace.start
                clock.monotonic.side_effect = (t, t, t + .25, t + .375)
                clock.time_ns.return_value = 100
                for _ in range(2):
                    trace.record("select", image=Image.new("RGB", (1080, 1920)), sample=(2, 10))
            data = [json.loads(x) for x in (root / "trace.jsonl").read_text().splitlines()]
            self.assertEqual([r["event"] for r in data], [1, 2])
            self.assertNotEqual(data[0]["image"], data[1]["image"])
            with Image.open(root / data[0]["image"]) as sheet:
                self.assertLess(sheet.width, 1080)
            self.assertEqual([r["record_ms"] for r in data], [0.0, 125.0])
            with patch.object(Path, "open", side_effect=OSError("full")):
                trace.record("tick")
            self.assertTrue(trace.stopped)

    def test_timeout_does_not_create_log(self):
        with TemporaryDirectory() as home:
            trace = Trace(Path(home), 1)
            trace.start -= 2
            trace.record("tick")
            self.assertTrue(trace.stopped)
            self.assertEqual(list(Path(home).iterdir()), [])

    def test_hold_clears_and_blocks_viewer_rebroadcast_until_recovered(self):
        window = Main()
        window.current_title = "prior"
        window.score_viewer = None
        window._write_obs_text = Mock()
        window.result_database = db = ResultDatabase.__new__(ResultDatabase)
        db.ws_server = server = DataWebSocketServer()
        server.cursong_data = {"best_score": 1}
        server.nowplaying_data = {"images": {"jacket": "previous"}}
        server.vf_data = {"total_vf": 12}
        window._hold_select(None)
        window._hold_select(None)
        window._write_obs_text.assert_called_once_with("")
        self.assertEqual(server.cursong_data, {})
        self.assertEqual(server.nowplaying_data, {})
        self.assertEqual(server.vf_data, {"total_vf": 12})
        self.assertEqual(db.get_mobile_current_folder_data()["items"], [])
        db.get_cursong_data = Mock()
        db.broadcast_cursong_data("prior", 0)
        db.get_cursong_data.assert_not_called()
        window.screen_reader = Mock(select_held=False)
        window.screen_reader.read_from_select.return_value = dict(title="new", difficulty=0)
        window.song_database = Mock()
        db.save_jacket_image = Mock(return_value=False)
        window._broadcast_nowplaying = Mock()
        window._process_select()
        db.get_cursong_data.assert_called_once_with("new", 0)


class Connected(unittest.IsolatedAsyncioTestCase):
    async def test_hold_broadcast_and_reconnect(self):
        server = DataWebSocketServer()
        server.loop = asyncio.get_running_loop()
        server._broadcast = AsyncMock()
        server.clear_selection()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual([x.args for x in server._broadcast.await_args_list],
                         [("cursong", {}), ("nowplaying", {})])
        client = AsyncMock()
        await server._send_latest(client)
        self.assertEqual([json.loads(x.args[0])["data"] for x in client.send.await_args_list], [{}, {}])


class InputChecks(unittest.TestCase):
    def test_session_game_confirmation_not_ui_and_reset_on_sender_change(self):
        from misc import test_result_capture_identity as fixture
        from src.classes import detect_mode
        case = fixture.ResultCaptureIdentityTests()
        case.setUpClass()
        self.addCleanup(case.doCleanups)
        case.start(spout=True)
        case.cfg.language = "ja"
        action = case.app.select_japanese = Mock()
        action.isChecked.return_value = False
        action.setChecked.side_effect = lambda value: setattr(action.isChecked, "return_value", value)
        case.tick(detect_mode.select)
        setter = case.app.song_database.set_select_source
        setter.assert_called_with(spout=True, japanese=False)
        action.setChecked(True)
        case.tick(detect_mode.select)
        setter.assert_called_with(spout=True, japanese=True)
        case.cfg.spout_sender_name = "another"
        case.tick(detect_mode.select)
        setter.assert_called_with(spout=True, japanese=False)

    def test_priority_frame_loss_and_changed_sender_clear_before_next_read(self):
        from functools import partial
        from misc import test_result_capture_identity as fixture
        from src.classes import detect_mode
        case = fixture.ResultCaptureIdentityTests()
        case.setUpClass()
        self.addCleanup(case.doCleanups)
        case.start(spout=True)
        app = case.app
        app.select_japanese = Mock()
        app.select_japanese.isChecked.return_value = True
        app.song_database.select_frame_failed.return_value = True
        app._hold_select = partial(case.window._hold_select, app)
        app.score_viewer = Mock()
        case.tick(detect_mode.select)
        app.current_title = "prior"
        app.obs_manager.is_capture_ready.return_value = False
        case.tick(detect_mode.select)
        self.assertIsNone(app.current_title)
        self.assertTrue(case.db.selection_blocked)
        self.assertTrue(app.score_viewer.update_select_data.call_args.kwargs["held"])
        self.assertIsNone(app._select_frame_source)
        app.obs_manager.is_capture_ready.return_value = True
        app.score_viewer.reset_mock()
        case.cfg.spout_sender_name = "new"
        app._process_select.side_effect = lambda: self.assertTrue(
            app.score_viewer.update_select_data.called)
        case.tick(detect_mode.select)
        app._process_select.assert_called()
