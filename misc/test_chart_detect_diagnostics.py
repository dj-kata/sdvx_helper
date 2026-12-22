"""Check R27 with the committed badge template and anonymized synthetic pixels."""
import ast
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from src.chart_detect_diagnostics import ChartDetectDiagnostics, MAX_DECISIONS
from src.classes import difficulty
from src.define import RECT_INFO_DIFF, RECT_INFO_LV
from src.screen_reader import ScreenReader

ROOT = Path(__file__).resolve().parents[1]


def app_detect():
    source = ROOT / "sdvx_helper.pyw"
    method = next(n for n in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                  if isinstance(n, ast.FunctionDef) and n.name == "_process_detect")
    scope = dict(DETECT_CAPTURE_DELAY=0.2, logger=Mock(), get_title_with_chart=Mock(),
                 time_ns=time_ns)
    exec(compile(ast.Module([method], type_ignores=[]), str(source), "exec"), scope)
    return scope[method.name]


class ChartDetectDiagnosticsTests(unittest.TestCase):
    def fixture(self, *, matched=False, mxm=True):
        info = NS(get_level=lambda diff: {difficulty.maximum: 17 if mxm else None,
                                          difficulty.exhaust: 15}.get(diff))
        db = Mock()
        db.get_song_info.return_value = info
        db.identify_jacket.return_value = "Synthetic"
        reader = ScreenReader(db)
        reader._img = Image.new("RGB", (1080, 1920), "black")
        if matched:
            with Image.open(ROOT / "resources/difficulty_exh.png") as badge:
                badge = badge.resize((73, 12))
                reader._img.paste(badge, RECT_INFO_DIFF[:2])
        api = Mock(sequences={"select": 5})
        obs = Mock(capture_sample=(3, 29), capture_sample_at=23.5)
        obs.is_spout_capture.return_value = True
        app = Mock(detect_read_done=False, detect_enter_time=0, obs_manager=obs,
                   _developer_api_state=api, screen_reader=reader, song_database=db)
        return app, api, reader

    def test_unmatched_badge_does_not_publish_mxm_or_use_select_fallback(self):
        for mxm in (True, False):
            with self.subTest(mxm=mxm):
                app, api, reader = self.fixture(mxm=mxm)
                # The legacy recognition path still performs its existing lookup.
                self.assertEqual(reader._read_difficulty_from_detect(reader._img), difficulty.maximum)
                app_detect()(app)
                api.selection.assert_called_once_with(source="detect")
                self.assertEqual(app.current_title, "Synthetic")
                self.assertEqual(app.current_diff, difficulty.maximum if mxm else difficulty.exhaust)

    def test_matching_badge_still_publishes_recognized_chart(self):
        app, api, _ = self.fixture(matched=True)
        app_detect()(app)
        api.selection.assert_called_once_with("Synthetic", difficulty.exhaust, 15, source="detect")

    def test_same_frame_badge_level_and_negative_evidence_written_locally(self):
        with TemporaryDirectory() as tmp:
            with patch.dict(os.environ, SDVX_PLAY_SCORE_DIAGNOSTICS=tmp):
                diagnostics = ChartDetectDiagnostics.from_environment()
            app, api, reader = self.fixture()
            app._chart_detect_diagnostics = diagnostics
            reader._img.paste((12, 34, 56), RECT_INFO_LV)
            reader._img.paste((0, 0, 0), RECT_INFO_DIFF)
            hook = app_detect()
            hook(app)
            hook(app)
            output = Path(tmp) / "chart-detect"
            [line] = (output / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
            record = json.loads(line)
            self.assertNotIn("Synthetic", line)
            self.assertEqual(record["frame_token"], [3, 29])
            self.assertEqual(record["sampled_at"], 23.5)
            self.assertEqual(record["api_select_sequence"], 5)
            self.assertFalse(record["api_allowed"])
            self.assertIsNone(record["hash_match"])
            self.assertTrue(all(distance >= 10 for distance in record["hash_distances"].values()))
            self.assertEqual(record["legacy_db_level"], 17)
            self.assertEqual(record["jacket_lookup_difficulty"], "maximum")
            self.assertEqual(set(record["images"]), {"diff_img", "lv_img"})
            for key, box in (("diff_img", RECT_INFO_DIFF), ("lv_img", RECT_INFO_LV)):
                with Image.open(output / record["images"][key]) as crop:
                    self.assertEqual(crop.tobytes(), reader._img.crop(box).tobytes())
            self.assertEqual(len(list(output.iterdir())), 3)
            api.selection.assert_called_once_with(source="detect")

    def test_bounds_and_relaunch_preserve_existing_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            diag = ChartDetectDiagnostics(root)
            image = Image.new("RGB", (3, 2))
            for i in range(MAX_DECISIONS + 3):
                diag.record({"i": i}, {"diff_img": image, "whole_img": image})
            file = root / "chart-detect/decisions.jsonl"
            before = file.read_bytes()
            self.assertEqual(len(before.splitlines()), MAX_DECISIONS)
            self.assertEqual(len(list(file.parent.glob("*.png"))), MAX_DECISIONS)
            self.assertFalse(diag.enabled)
            second = ChartDetectDiagnostics(root)
            with self.assertLogs("src.chart_detect_diagnostics", level="WARNING"):
                second.record({"i": -1}, {"diff_img": image})
            self.assertFalse(second.enabled)
            self.assertEqual(file.read_bytes(), before)

    def test_disabled_unless_explicit_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ChartDetectDiagnostics.from_environment())
