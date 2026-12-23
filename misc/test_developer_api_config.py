"""Test developer API settings and lifecycle without launching Qt or OBS."""

import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import MethodType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.config import Config


class DeveloperApiConfigTests(TestCase):
    def test_legacy_and_invalid_values_do_not_enable_listener(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for data in (
                {},
                {"developer_api_enabled": "false", "developer_api_port": 0},
                {"developer_api_enabled": 1, "developer_api_port": True},
                {"developer_api_port": 65536},
                {"developer_api_port": "8771"},
            ):
                with self.subTest(data=data):
                    path.write_text(json.dumps(data), encoding="utf-8")
                    cfg = Config(str(path))
                    self.assertIs(cfg.developer_api_enabled, False)
                    self.assertEqual(cfg.developer_api_port, 8770)

    def test_save_and_restart_keep_existing_ports(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = Config(str(path))
            cfg.developer_api_enabled = True
            cfg.developer_api_port = 33770
            cfg.save_config()
            saved = Config(str(path))
            self.assertIs(saved.developer_api_enabled, True)
            self.assertEqual(saved.developer_api_port, 33770)
            self.assertEqual(saved.websocket_port, 4444)
            self.assertEqual(saved.websocket_data_port, 8767)
            self.assertEqual(saved.mobile_score_server_port, 8787)


class DeveloperApiLifecycleTests(TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "sdvx_helper.pyw"
        cls.window = runpy.run_path(str(path), run_name="test_developer_api_lifecycle")["MainWindow"]

    def setUp(self):
        cls_no_calibration = self.window._configured_play_reader
        calibration = patch.dict("os.environ", {"SDVX_PLAY_SCORE_CALIBRATION": ""})
        calibration.start()
        self.addCleanup(calibration.stop)
        self.app = SimpleNamespace(
            config=SimpleNamespace(developer_api_enabled=False, developer_api_port=8770),
            _developer_api_port=None,
            _developer_api_server=None,
            _developer_api_state=None,
            _developer_api_timer=None,
            _developer_api_closing=False,
            _developer_api_failed=Mock(),
            _configured_play_reader=cls_no_calibration,
            _schedule_developer_api_poll=Mock(),
        )
        for name in ("_sync_developer_api", "_poll_developer_api", "_stop_developer_api"):
            setattr(self.app, name, MethodType(getattr(self.window, name), self.app))
        self.servers = []
        self.initial = (("screen", {}),)

        def server_factory(port):
            server = SimpleNamespace(port=port, start_error=None, bound_port=port,
                                     start=Mock(), stop=Mock(return_value=True))
            self.servers.append(server)
            return server

        self.server_factory = Mock(side_effect=server_factory)
        self.state_factory = Mock(side_effect=lambda server: SimpleNamespace(
            transport=server, initial=lambda: self.initial))
        patcher = patch.dict(sys.modules, {
            "src.developer_api_transport": SimpleNamespace(DeveloperApiServer=self.server_factory),
            "src.developer_api_state": SimpleNamespace(DeveloperApiState=self.state_factory),
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_disabled_then_enable_and_no_unrelated_restart(self):
        self.app._sync_developer_api()
        self.server_factory.assert_not_called()
        self.app.config.developer_api_enabled = True
        self.app._sync_developer_api()
        self.servers[0].start.assert_called_once_with(self.initial)
        from src.play_calibration_resource import BUNDLED_PROFILE_SHA256
        self.assertEqual(self.app._developer_play_reader.calibration.sha256, BUNDLED_PROFILE_SHA256)
        state = self.app._developer_api_state
        self.app._sync_developer_api()
        self.server_factory.assert_called_once_with(8770)
        self.assertIs(self.app._developer_api_state, state)

    def test_enabled_at_start_and_reenabled_invalid_override(self):
        import os
        from src.play_calibration_resource import BUNDLED_PROFILE_SHA256
        self.app.config.developer_api_enabled = True
        self.app._sync_developer_api()
        self.assertEqual(self.app._developer_play_reader.calibration.sha256, BUNDLED_PROFILE_SHA256)
        self.app.config.developer_api_enabled = False
        self.app._sync_developer_api()
        self.assertIsNone(self.app._developer_play_reader)
        self.assertIsNone(self.app._developer_api_state)
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "SDVX_PLAY_SCORE_CALIBRATION": str(Path(directory) / "missing.json")
        }):
            self.app.config.developer_api_enabled = True
            self.app._sync_developer_api()
            self.assertIsNone(self.app._developer_play_reader)
            self.assertIsNotNone(self.app._developer_api_state)
        self.app._developer_api_failed.assert_not_called()

    def test_new_port_waits_for_old_listener_and_close_retires_state(self):
        self.app.config.developer_api_enabled = True
        self.app._sync_developer_api()
        self.servers[0].stop.return_value = False
        self.app.config.developer_api_port = 8771
        self.app._sync_developer_api()
        self.server_factory.assert_called_once_with(8770)
        self.assertIsNone(self.app._developer_api_state)
        self.servers[0].stop.return_value = True
        self.app._poll_developer_api()
        self.assertEqual([s.port for s in self.servers], [8770, 8771])
        self.assertIs(self.app._developer_api_state.transport, self.servers[1])
        self.app._stop_developer_api()
        self.assertIsNone(self.app._developer_api_state)
        self.assertIsNone(self.app._developer_api_server)

    def test_bind_failure_stops_only_api_without_retrying(self):
        self.app.config.developer_api_enabled = True
        self.app._sync_developer_api()
        self.servers[0].start_error = "already in use"
        self.app._poll_developer_api()
        self.app._developer_api_failed.assert_called_once_with(8770, "already in use")
        self.assertIsNone(self.app._developer_api_state)
        self.assertIsNone(self.app._developer_api_server)
        self.app._sync_developer_api()
        self.server_factory.assert_called_once_with(8770)

    def test_api_only_saved_change_skips_obs_http_and_image_cache(self):
        cfg = self.app.config
        cfg.keep_on_top = False
        previous = vars(cfg).copy()
        cfg.load_config = Mock(side_effect=lambda: setattr(cfg, "developer_api_enabled", True))
        # Use the same method on both revisions of config, not a change in itself.
        previous["load_config"] = cfg.load_config
        self.app.obs_manager = Mock()
        self.app.result_database = Mock()
        self.assertFalse(self.window._apply_config_changes(self.app, previous))
        self.app.obs_manager.set_config.assert_not_called()
        self.app.result_database.restart_mobile_http_server.assert_not_called()
        self.app.result_database.clear_session_result_images.assert_not_called()
        self.server_factory.assert_called_once_with(8770)
