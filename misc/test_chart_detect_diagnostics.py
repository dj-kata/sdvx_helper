"""Check R27 with the committed badge template and anonymized synthetic pixels."""
import ast
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from src.chart_detect_diagnostics import ChartDetectDiagnostics, MAX_DECISIONS
from src.classes import clear_lamp, difficulty
from src.define import HASH_DETECT_EXHAUST_FULL, HASH_DIFFICULTY, RECT_INFO_DIFF, RECT_INFO_LV
from src.developer_api_state import DeveloperApiState
from src.screen_reader import ScreenReader

ROOT = Path(__file__).resolve().parents[1]


def app_detect():
    source = ROOT / "sdvx_helper.pyw"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    method = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_process_detect")
    # Execute the production clock imports, not aliases supplied by this test.
    # #57 and #60 deliberately have different imports at module scope.
    clock_imports = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "time":
            clock_imports.append(node)
        elif isinstance(node, ast.Import):
            aliases = [alias for alias in node.names if alias.name == "time"]
            if aliases:
                clock_imports.append(ast.copy_location(ast.Import(names=aliases), node))
    scope = dict(DETECT_CAPTURE_DELAY=0.2, logger=Mock(), get_title_with_chart=Mock())
    exec(compile(ast.Module([*clock_imports, method], type_ignores=[]),
                 str(source), "exec"), scope)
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

    def test_detect_retries_after_unmatched_first_frame_without_guessing(self):
        app, api, reader = self.fixture()
        hook = app_detect()
        app._detect_frame_token = (1, 1)
        hook(app)
        api.selection.assert_called_once_with(source="detect")
        api.selection.reset_mock()
        # A repeat of the cached Spout frame is not another attempt.
        hook(app)
        api.selection.assert_not_called()
        with Image.open(ROOT / "resources/difficulty_exh.png") as badge:
            reader._img.paste(badge.resize((73, 12)), RECT_INFO_DIFF[:2])
        app._detect_frame_token = (1, 2)
        hook(app)
        api.selection.assert_called_once_with("Synthetic", difficulty.exhaust, 15, source="detect")
        self.assertTrue(app.detect_read_done)

    def test_matching_badge_still_publishes_recognized_chart(self):
        app, api, _ = self.fixture(matched=True)
        app_detect()(app)
        api.selection.assert_called_once_with("Synthetic", difficulty.exhaust, 15, source="detect")

    def test_title_and_level_lookup_use_full_exhaust_before_api_handoff(self):
        app, _, reader = self.fixture()
        transport = Mock()
        state = DeveloperApiState(transport)
        app._developer_api_state = state

        def event(topic):
            return next(call.args[1] for call in reversed(transport.submit.call_args_list)
                        if call.args[0] == topic)

        def frame(t, mode):
            self.assertTrue(state.frame(True, (1, round(t * 1000)), sampled_at=t, now=t))
            state.transition(mode, now=t)

        # Only the scalar aHash fixture is used here; no private capture is shipped.
        frame(0, "detect")
        with patch("src.screen_reader.imagehash.average_hash", return_value=HASH_DETECT_EXHAUST_FULL):
            app_detect()(app)
        self.assertEqual(app.song_database.identify_jacket.call_args.args[1], difficulty.exhaust)
        app.song_database.get_song_info.assert_called_once_with("Synthetic")
        expected = dict(title="Synthetic", difficulty="EXH", level=15, source="detect")
        self.assertEqual(event("select")["data"]["music"], expected)
        for t in range(1, 46):
            frame(t / 10, "init")
        self.assertIsNone(event("select")["data"]["music"])
        frame(4.6, "play")
        play = event("play")
        self.assertEqual(play["data"]["music"], expected)
        frame(4.7, "result")
        state.settled_result(NS(title="Synthetic", difficulty=difficulty.exhaust, level=15,
                                score=9_876_543, exscore=1234, lamp=clear_lamp.clear,
                                grade="AAA", detect_mode=NS(name="result")),
                             added=True, score_display="score", full_recognition=True,
                             previous=(None, None, None), updated=True)
        result = event("result")
        self.assertEqual(result["play_id"], play["play_id"])
        self.assertEqual(result["data"]["status"], "confirmed")
        self.assertEqual(result["data"]["music"], {**expected, "source": "result"})
        self.assertIs(result["data"]["chart_changed"], False)

    def test_older_badges_remain_and_unrelated_shapes_are_not_exhaust(self):
        _, _, reader = self.fixture()
        screen = reader._img
        for name, expected in (("nov", difficulty.novice), ("adv", difficulty.advanced),
                               ("exh", difficulty.exhaust)):
            with self.subTest(name=name):
                # Compare original legacy hashes, not 70×30 images stretched
                # into a 73×12 region (ADV was not matched by that transform).
                with patch("src.screen_reader.imagehash.average_hash", return_value=HASH_DIFFICULTY[name]):
                    self.assertIs(reader._match_detect_difficulty(screen), expected)
        for dark in (True, False):
            with self.subTest(dark=dark):
                badge = Image.new("RGB", (73, 12), "black")
                if not dark:
                    draw = ImageDraw.Draw(badge)
                    draw.polygon([(1, 1), (71, 1), (36, 10)], fill="yellow")
                screen.paste(badge, RECT_INFO_DIFF[:2])
                distances = {}
                self.assertIsNone(reader._match_detect_difficulty(screen, distances=distances))
                self.assertGreaterEqual(distances["exhaust_full"], 10)

    def test_same_frame_badge_level_and_negative_evidence_written_locally(self):
        with TemporaryDirectory() as tmp:
            with patch.dict(os.environ, SDVX_PLAY_SCORE_DIAGNOSTICS=tmp):
                diagnostics = ChartDetectDiagnostics.from_environment()
            app, api, reader = self.fixture()
            app._chart_detect_diagnostics = diagnostics
            app._detect_frame_token = (3, 29)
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

    def test_detection_diagnostic_on_and_off_preserve_api_selection(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for matched in (False, True):
                for enabled in (False, True):
                    with self.subTest(enabled=enabled, matched=matched):
                        path = root / f"{matched}-{enabled}"
                        app, api, _ = self.fixture(matched=matched)
                        env = {"SDVX_PLAY_SCORE_DIAGNOSTICS": str(path)} if enabled else {}
                        with patch.dict(os.environ, env, clear=True):
                            app._chart_detect_diagnostics = ChartDetectDiagnostics.from_environment()
                        with patch("time.time_ns", return_value=1_234_567_890):
                            app_detect()(app)
                        if matched:
                            api.selection.assert_called_once_with(
                                "Synthetic", difficulty.exhaust, 15, source="detect")
                        else:
                            api.selection.assert_called_once_with(source="detect")
                        if enabled:
                            log = path / "chart-detect" / "decisions.jsonl"
                            [row] = map(json.loads, log.read_text(encoding="utf-8").splitlines())
                            self.assertEqual(row["recorded_at_ms"], 1234)
                            self.assertIs(row["api_allowed"], matched)
                            self.assertEqual(row["hash_match"], "exhaust" if matched else None)
                        else:
                            self.assertFalse(path.exists())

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
