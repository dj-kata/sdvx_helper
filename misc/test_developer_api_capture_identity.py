"""R16/R17 regression tests that also run without the S2b score reader."""
import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from src.developer_api_state import DeveloperApiState


class Sink:
    def __init__(self):
        self.events = []

    def play_generation(self):
        return None

    def submit(self, topic, event, **kwargs):
        self.events.append((topic, event))
        return True

    def last(self, topic):
        return next(event for key, event in reversed(self.events) if key == topic)


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.sink = Sink()
        self.api = DeveloperApiState(self.sink)
        self.api.initial()

    def decide(self, source="detect"):
        self.tick(0, source)
        self.api.selection("A", NS(name="maximum"), 18, source)

    def tick(self, ms, mode, *, generation=1):
        at = ms / 1000
        self.api.frame(True, (generation, ms), sampled_at=at, now=at)
        self.api.transition(mode, now=at)

    def load(self, duration, source="detect", *, capture_outage=False, miss=False):
        self.setUp()
        self.decide(source)
        if miss:
            self.api.selection(source=source)
        self.tick(100, "init")
        if not capture_outage:
            for ms in range(200, 100 + duration, 100):
                self.tick(ms, "init")
        self.tick(100 + duration, "play")
        return self.sink.last("play")["data"]["music"]

    def test_detect_last_observed_load_times_and_exact_limit(self):
        for duration in (4748, 4744, 4736, 7999):
            with self.subTest(duration=duration):
                self.assertEqual(self.load(duration)["title"], "A")
        self.assertIsNone(self.load(8000))
        self.assertIsNone(self.load(8001))

    def test_plain_select_capture_loss_and_explicit_miss_keep_existing_limits(self):
        self.assertEqual(self.load(1999, source="select")["title"], "A")
        self.assertIsNone(self.load(2000, source="select"))
        self.assertIsNone(self.load(2000, capture_outage=True))
        self.assertIsNone(self.load(4748, miss=True))

    def test_input_change_in_load_retires_old_selection(self):
        a = dict(capture_method="obs_websocket", monitor_source_name="A")
        b = dict(capture_method="obs_websocket", monitor_source_name="B")
        self.api.sync_capture_input(a, now=0)
        self.decide()
        self.tick(100, "init")
        self.api.sync_capture_input(b, now=.15)
        self.tick(200, "play")
        self.assertIsNone(self.sink.last("play")["data"]["music"])

    def test_input_change_mid_play_retires_id_and_result_association(self):
        a = NS(capture_method="direct_window", direct_capture_title="A")
        b = NS(capture_method="obs_websocket", monitor_source_name="B")
        self.api.sync_capture_input(a, now=0)
        self.decide()
        self.tick(100, "play")
        prior = self.sink.last("play")["play_id"]
        self.api.sync_capture_input(b, now=.15)
        self.assertFalse(self.sink.last("play")["data"]["active"])
        self.assertIsNone(self.sink.last("play")["play_id"])
        self.tick(200, "play")
        current = self.sink.last("play")["play_id"]
        self.assertIsNotNone(current)
        self.assertNotEqual(prior, current)
        self.assertIsNone(self.sink.last("play")["data"]["music"])
        self.tick(300, "result")
        self.assertEqual(self.sink.last("result")["play_id"], current)

    def test_result_snapshot_is_invalidated_if_input_changes_on_result(self):
        self.api.sync_capture_input(dict(capture_method="direct_window"), now=0)
        self.decide()
        self.tick(100, "play")
        self.tick(200, "result")
        self.assertIsNotNone(self.sink.last("result")["play_id"])
        self.api.sync_capture_input(dict(capture_method="obs_websocket"), now=.25)
        self.assertIsNone(self.sink.last("play")["play_id"])
        self.assertIsNone(self.sink.last("result")["play_id"])
        self.assertEqual(self.sink.last("result")["data"]["status"], "unavailable")

    def test_display_changes_preserve_spout_id_but_worker_generation_does_not(self):
        config = dict(capture_method="spout", spout_sender_name="Player")
        self.api.sync_capture_input(config, now=0)
        self.decide()
        self.tick(100, "play")
        first = self.sink.last("play")["play_id"]
        self.api.sync_capture_input(dict(config, keep_on_top=True, monitor_source_name="unused"), now=.15)
        self.tick(200, "play")
        self.assertEqual(first, self.sink.last("play")["play_id"])
        self.tick(300, "play", generation=2)
        self.assertNotEqual(first, self.sink.last("play")["play_id"])

    def test_obs_endpoint_and_exact_source_names_participate_in_identity(self):
        config = dict(capture_method="obs_websocket", monitor_source_name="A", websocket_host="server")
        for replacement in (dict(config, websocket_host="other"),
                            dict(config, obs_scene_collection="new"),
                            dict(config, monitor_source_name="A ")):
            with self.subTest(replacement=replacement):
                self.setUp()
                self.api.sync_capture_input(config, now=0)
                self.decide()
                self.tick(100, "init")
                self.api.sync_capture_input(replacement, now=.15)
                self.tick(200, "play")
                self.assertIsNone(self.sink.last("play")["data"]["music"])


class ObsDialogTests(unittest.TestCase):
    def test_obs_dialog_applies_with_a_snapshot_taken_before_modal_edit(self):
        source = Path(__file__).resolve().parents[1] / "sdvx_helper.pyw"
        node = next(n for n in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                    if isinstance(n, ast.FunctionDef) and n.name == "open_obs_dialog")
        cfg = NS(capture_method="obs_websocket", monitor_source_name="A")
        app = Mock(config=cfg)

        def accept():
            cfg.monitor_source_name = "B"
            return True

        modal = Mock()
        modal.exec.side_effect = accept
        scope = dict(OBSControlDialog=Mock(return_value=modal), deepcopy=deepcopy)
        exec(compile(ast.Module([node], type_ignores=[]), str(source), "exec"), scope)
        scope[node.name](app)
        app._apply_config_changes.assert_called_once_with(
            dict(capture_method="obs_websocket", monitor_source_name="A"))
