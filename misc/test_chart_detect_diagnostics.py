"""Check R27 with the committed badge template and anonymized synthetic pixels."""
import ast
from collections import Counter, deque
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageEnhance

from src.chart_detect_diagnostics import ChartDetectDiagnostics, MAX_DECISIONS
from src.classes import clear_lamp, difficulty, screen_orientation
from src.define import HASH_DETECT_EXHAUST_FULL, HASH_DETECT_SHARP_BADGES, HASH_DIFFICULTY, RECT_INFO_DIFF, RECT_INFO_LV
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

    def test_supplemental_badge_requires_both_signatures_and_clear_contrast(self):
        _, _, reader = self.fixture()
        # Pixels generated here are arbitrary; private images are checked separately.
        badge = Image.new("RGB", (73, 12), "black")
        ImageDraw.Draw(badge).rectangle((36, 0, 72, 11), fill="white")
        for name, (label, average, edges) in HASH_DETECT_SHARP_BADGES.items():
            for control in ("positive", "wrong-edges", "dim", "blank"):
                with self.subTest(variant=name, control=control):
                    if control == "blank":
                        pixels = Image.new("RGB", badge.size, "white")
                    else:
                        pixels = ImageEnhance.Brightness(badge).enhance(.1) if control == "dim" else badge
                    reader._img.paste(pixels, RECT_INFO_DIFF[:2])
                    distances = {}
                    edge_sign = HASH_DIFFICULTY["nov"] if control == "wrong-edges" else edges
                    with patch("src.screen_reader.imagehash.average_hash", return_value=average), \
                         patch("src.screen_reader.imagehash.dhash", return_value=edge_sign):
                        found = reader._match_detect_difficulty(reader._img, distances=distances)
                    self.assertIs(found, difficulty[label] if control == "positive" else None)
                    self.assertEqual(distances[name], 0)
                    self.assertEqual(distances[f"{name}_edges"] == 0, control != "wrong-edges")

    def test_supplemental_badge_handoffs_preserve_selection_lifecycle(self):
        for name, expected_diff, label, level, with_result_flash in (
            ("exhaust_variant_a", difficulty.exhaust, "EXH", 15, False),
            ("maximum_full", difficulty.maximum, "MXM", 16, True),
        ):
            with self.subTest(badge=name):
                app, _, reader = self.fixture()
                app.song_database.get_song_info.return_value.get_level = (
                    lambda diff: level if diff is expected_diff else None
                )
                transport = Mock()
                timeline = deque()
                transport.submit.side_effect = lambda topic, event, **_: timeline.append(event)
                state = DeveloperApiState(transport)
                app._developer_api_state = state
                def frame(ms, mode, *, handled=False):
                    now = ms / 1000
                    self.assertTrue(state.frame(True, (1, ms), sampled_at=now, now=now))
                    state.transition(mode, handled=handled, now=now)
                frame(0, "select")
                state.selection("Old synthetic track", difficulty.advanced, 10, source="select")
                frame(100, "detect")
                badge = Image.new("RGB", (73, 12), "black")
                ImageDraw.Draw(badge).rectangle((37, 0, 72, 11), fill="white")
                reader._img.paste(badge, RECT_INFO_DIFF[:2])
                _, average, edges = HASH_DETECT_SHARP_BADGES[name]
                with patch("src.screen_reader.imagehash.average_hash", return_value=average), \
                     patch("src.screen_reader.imagehash.dhash", return_value=edges):
                    app_detect()(app)
                self.assertEqual(app.song_database.identify_jacket.call_args.args[1], expected_diff)
                self.assertEqual(app.current_diff, expected_diff)
                expected = dict(title="Synthetic", difficulty=label, level=level, source="detect")
                self.assertTrue(any(e["type"] == "select" and e["data"]["music"] == expected for e in timeline))
                frame(200, "init")
                if with_result_flash:
                    frame(1000, "result_exscore", handled=True)
                    frame(1225, "init")
                for ms in range(1300, 4400, 100):
                    frame(ms, "init")
                frame(4600, "play")
                play = next(e for e in reversed(timeline) if e["type"] == "play" and e["data"]["active"])
                self.assertEqual(play["data"]["music"], expected)
                self.assertIsNotNone(play["play_id"])
                if with_result_flash:
                    self.assertTrue(any(e["type"] == "result" and e["data"]["status"] == "unavailable"
                                        for e in timeline))
                frame(4800, "result")
                state.settled_result(NS(title="Synthetic", difficulty=expected_diff, level=level,
                                        score=9_876_543, exscore=1234, lamp=clear_lamp.clear,
                                        grade="AAA", detect_mode=NS(name="result")),
                                     added=True, score_display="score", full_recognition=True,
                                     previous=(None, None, None), updated=True)
                [result] = [e for e in timeline if e["type"] == "result" and e["data"]["status"] == "confirmed"]
                self.assertEqual(result["play_id"], play["play_id"])
                self.assertIs(result["data"]["chart_changed"], False)

    def test_positive_maximum_is_not_downgraded_when_catalog_level_is_missing(self):
        app, _, reader = self.fixture(mxm=False)
        pixels = Image.new("RGB", (73, 12), "black")
        ImageDraw.Draw(pixels).rectangle((37, 0, 72, 11), fill="white")
        reader._img.paste(pixels, RECT_INFO_DIFF[:2])
        _, average, edges = HASH_DETECT_SHARP_BADGES["maximum_full"]
        for api in (app._developer_api_state, None):
            with self.subTest(api_on=api is not None):
                app._developer_api_state = api
                app.detect_read_done = False
                app._detect_read_attempts = 0
                with patch("src.screen_reader.imagehash.average_hash", return_value=average), \
                     patch("src.screen_reader.imagehash.dhash", return_value=edges):
                    app_detect()(app)
                self.assertEqual(app.current_diff, difficulty.maximum)
                if api is not None:
                    api.selection.assert_called_once_with("Synthetic", difficulty.maximum, None, source="detect")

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

    def test_capture_environment_has_precedence_and_labels_all_sources(self):
        with patch.dict(os.environ, SDVX_CAPTURE_DIAGNOSTICS="new",
                        SDVX_PLAY_SCORE_DIAGNOSTICS="legacy"):
            diag = ChartDetectDiagnostics.from_environment()
        self.assertTrue(diag.extended)
        self.assertEqual(diag.path, Path("new"))
        for spout, direct, expected in ((True, False, "spout"), (False, True, "direct_window"),
                                        (False, False, "obs_websocket")):
            with self.subTest(source=expected):
                manager = NS(is_spout_capture=lambda: spout, is_direct_capture=lambda: direct,
                             capture_sample=(1, 2), capture_sample_at=10.5)
                evidence = diag.capture_context(manager, NS(normalization_evidence={"rotation_degrees": 90}))
                self.assertEqual(evidence["capture_method"], expected)
                self.assertEqual(evidence["frame_token"], (1, 2) if spout else None)
                self.assertEqual(evidence["normalization"]["rotation_degrees"], 90)

    def test_rotation_preserves_same_result_markers_and_records_actual_transforms(self):
        from src.define import RECT_ONRESULT_VAL0, RECT_ONRESULT_VAL1
        portrait = Image.new("RGB", (1080, 1920), (80, 80, 80))
        for filename, box in (("onresult.png", RECT_ONRESULT_VAL0), ("onresult2.png", RECT_ONRESULT_VAL1)):
            with Image.open(ROOT / "resources" / filename) as anchor:
                self.assertEqual(anchor.size, (box[2] - box[0], box[3] - box[1]))
                portrait.paste(anchor, box[:2])
        readers = []
        for input_image, orientation in ((portrait, screen_orientation.top_up),
                                         (portrait.rotate(270, expand=True), screen_orientation.top_right)):
            reader = ScreenReader(Mock(), orientation)
            reader.update_screen(input_image, diagnostics=True)
            self.assertTrue(reader.detect_screen().is_result_screen())
            self.assertEqual(reader.normalization_evidence["input_size"], input_image.size)
            self.assertEqual(reader.normalization_evidence["rotation_degrees"], orientation.rotate_angle())
            self.assertEqual(reader.normalization_evidence["normalized_size"], (1080, 1920))
            readers.append(reader)
        for reader in readers:
            self.assertEqual(reader.corrected_screen.tobytes(), portrait.tobytes())
        self.assertEqual(readers[0].capture_diagnostic_regions(result=True)[0],
                         readers[1].capture_diagnostic_regions(result=True)[0])
        with TemporaryDirectory() as tmp:
            diag = ChartDetectDiagnostics(Path(tmp), extended=True)
            diag.record_result({"new_mode": readers[1].detect_screen().name}, readers[1])
            result = Path(tmp) / "result-detect"
            line = json.loads((result / "frames.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(line["val0_distance"], 0)
            self.assertEqual(line["val1_distance"], 0)
            self.assertEqual(set(line["images"]), {"val0", "val1", "score_mode"})
            for name in line["images"].values():
                with Image.open(result / name) as saved:
                    self.assertLess(saved.width, 500)
                    self.assertLess(saved.height, 100)

    def test_terminal_wait_captures_before_and_after_without_renewal(self):
        from src.chart_detect_diagnostics import MAX_TERMINAL_FRAMES
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            diag = ChartDetectDiagnostics(path, extended=True)
            reader = ScreenReader(Mock(), screen_orientation.top_up)
            img = Image.new("RGB", (1080, 1920), (12, 34, 56))
            reader.update_screen(img, diagnostics=True)
            manager = NS(is_spout_capture=lambda: True, is_direct_capture=lambda: False,
                         capture_sample=None, capture_sample_at=None)
            def event(t, old, new, token=None):
                manager.capture_sample = (1, round(t*1000)) if token is None else token
                manager.capture_sample_at = t
                diag.observe_terminal(manager, reader, old, new, t)
            event(0, "detect", "play")
            event(.4, "play", "play")
            self.assertFalse((path / "terminal-detect").exists())
            event(.644, "play", "init")
            event(1.0, "init", "init")
            event(1.01, "init", "init", token=(1, 1000))
            event(3.276, "init", "play")
            event(5.0, "play", "play")
            event(9.945, "play", "result_exscore")
            rows = [json.loads(line) for line in (path / "terminal-detect/frames.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["monotonic"] for row in rows], [.4, .644, 1.0, 3.276, 5.0, 9.945])
            self.assertEqual(rows[0]["phase"], "before_departure")
            self.assertEqual(rows[-1]["phase"], "terminal_wait")
            self.assertEqual(rows[-1]["new_mode"], "result_exscore")
            for row in rows:
                self.assertEqual(set(row["images"]), {"play0", "play1", "lane"})
                with Image.open(path / "terminal-detect" / row["images"]["lane"]) as crop:
                    self.assertEqual(crop.size, (380, 530))
            self.assertLess(diag.terminal_count, MAX_TERMINAL_FRAMES)

    def test_terminal_sampling_stops_on_original_deadline_without_result(self):
        with TemporaryDirectory() as tmp:
            diag = ChartDetectDiagnostics(Path(tmp), extended=True)
            reader = Mock(normalization_evidence={})
            reader.terminal_diagnostic_regions.return_value = ({}, {})
            manager = NS(is_spout_capture=lambda: False, is_direct_capture=lambda: True)
            diag.observe_terminal(manager, reader, "play", "init", 0)
            diag.observe_terminal(manager, reader, "init", "play", 3)
            diag.observe_terminal(manager, reader, "play", "init", 8)
            diag.observe_terminal(manager, reader, "init", "init", 10.01)
            self.assertEqual(diag.terminal_count, 4)
            diag.observe_terminal(manager, reader, "init", "init", 15.01)
            self.assertEqual(diag.terminal_count, 4)
            self.assertIsNone(diag._terminal_at)

    def test_capture_diagnostic_includes_direct_result_after_api_bridge_expiry(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            diag = ChartDetectDiagnostics(path, extended=True)
            reader = Mock(normalization_evidence={})
            reader.terminal_diagnostic_regions.return_value = ({}, {})
            manager = NS(is_spout_capture=lambda: False, is_direct_capture=lambda: True)
            for t, old, new in ((0, "play", "play"), (1.078, "play", "init"),
                                (3.714, "init", "play"), (8.861, "play", "init"),
                                (11.377, "init", "result_exscore")):
                diag.observe_terminal(manager, reader, old, new, t)
            rows = [json.loads(line) for line in (path / "terminal-detect/frames.jsonl").read_text().splitlines()]
            self.assertEqual(rows[-1]["new_mode"], "result_exscore")
            self.assertEqual(rows[-1]["departure_elapsed_ms"], 10299)
            self.assertIsNone(diag._terminal_at)

    def test_terminal_sampling_keeps_result_for_two_long_runs_after_retry(self):
        from src.chart_detect_diagnostics import MAX_TERMINAL_FRAMES
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            diag = ChartDetectDiagnostics(path, extended=True)
            manager = NS(is_spout_capture=lambda: False, is_direct_capture=lambda: True)
            reader = Mock(normalization_evidence={})
            reader.terminal_diagnostic_regions.return_value = ({}, {})
            # Retry/animation mode churn must not exhaust the whole session cap.
            diag.observe_terminal(manager, reader, "detect", "play", 0.0)
            diag.observe_terminal(manager, reader, "play", "init", 1.0)
            mode = "init"
            for tick in range(11, 140):
                target = "play" if mode == "init" else "init"
                diag.observe_terminal(manager, reader, mode, target, tick / 10)
                mode = target
            for index, start in enumerate((20, 50)):
                diag.observe_terminal(manager, reader, "init", "select", start)
                diag.observe_terminal(manager, reader, "detect", "play", start + .2)
                diag.observe_terminal(manager, reader, "play", "init", start + 1)
                for tick in range(11, 145):
                    mode = "play" if 25 <= tick < 47 else "init"
                    old = ("init" if tick == 25 else "play" if tick == 47 else mode)
                    diag.observe_terminal(manager, reader, old, mode, start + tick / 10)
                result = "result" if index == 0 else "result_exscore"
                diag.observe_terminal(manager, reader, "init", result, start + 14.5)
            rows = [json.loads(line) for line in (path / "terminal-detect/frames.jsonl").read_text().splitlines()]
            self.assertLessEqual(len(rows), MAX_TERMINAL_FRAMES)
            counts = Counter(row["episode"] for row in rows)
            self.assertEqual(set(counts), {1, 2, 3})
            self.assertTrue(all(count <= 16 for count in counts.values()))
            results = [row for row in rows if row["new_mode"] in ("result", "result_exscore")]
            self.assertEqual([row["new_mode"] for row in results], ["result", "result_exscore"])
            self.assertEqual([row["departure_elapsed_ms"] for row in results], [13500, 13500])
            self.assertEqual(sum(row["phase"] == "before_departure" for row in rows), 3)
            for start in (20, 50):
                self.assertTrue(any(row["old_mode"] != row["new_mode"] and
                                    start + 2 < row["monotonic"] < start + 5 for row in rows))

    def test_disabled_unless_explicit_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ChartDetectDiagnostics.from_environment())
