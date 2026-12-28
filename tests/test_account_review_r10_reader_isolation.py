"""Saved-image OCR must not modify the live acquisition reader.

Deterministically interrupt either side between capture/update and OCR instead
of relying on OS thread scheduling. Recognition of the distinct generated
result/play markers is stubbed, but frame storage/normalization, import scope,
SQLite registration, main-loop dispatch and calibrated live OCR/API are real.
"""
import ast
from contextlib import chdir
from pathlib import Path
import tempfile
from time import monotonic, time_ns
import traceback
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from misc.test_bundled_calibration import frame
from misc.test_sdvx_live_api import DemandSink
from src.accounts import Accounts
from src.classes import clear_lamp, detect_mode, difficulty, screen_orientation
from src.config_dialog import ConfigDialog, ImageImportWorker
from src.developer_api_state import DeveloperApiState
from src.play_calibration_resource import SOURCE_PROFILE_PATH
from src.play_score_reader import PlayScoreCalibration, PlayScoreReader
from src.screen_reader import ScreenReader
from src.result import OneResult
from src.result_image import expand_result_info_area
from src.result_database import ResultDatabase

ROOT = Path(__file__).resolve().parents[1]


def app_hooks(**scope):
    tree = ast.parse((ROOT / "sdvx_helper.pyw").read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    names = {"main_loop", "_read_developer_play", "_load_recent_result_images_for_summary"}
    nodes = [node for node in cls.body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(nodes, type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
    return scope


class ReaderIsolationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        accounts = Accounts(self.root / "accounts.json")
        accounts.save()
        self.accounts = accounts
        self.folder = self.root / "result images"
        self.folder.mkdir()
        self.image_path = self.folder / "saved A.png"
        Image.new("RGB", (1080, 1920), (207, 19, 21)).save(self.image_path)
        songs = Mock(_songs={})
        songs.get_song_info.return_value = None
        with patch("src.result_database.SongDatabase", return_value=songs):
            self.db = ResultDatabase(account_paths=accounts.paths(), start_services=False)
        self.addCleanup(self.db.shutdown)
        # Same-store linked image exercises automatic import approval, no
        # UI override or dependence on the filename.
        self.assertTrue(self.db.add(OneResult(
            title="linked", difficulty=difficulty.exhaust,
            lamp=clear_lamp.clear, score=1, timestamp=1,
            detect_mode=detect_mode.result, image_path=str(self.image_path))))
        self.live = ScreenReader(self.db.song_database, screen_orientation.top_up)
        self.calibration = PlayScoreCalibration.from_json(SOURCE_PROFILE_PATH)
        self.play_image = frame(self.calibration, "score").convert("RGB")
        self.live.update_screen(self.play_image, diagnostics=True)
        self.live_score = PlayScoreReader(self.calibration)
        self.assertEqual(self.live_score.read(self.live.corrected_screen).score, 1234567)
        self.sink = DemandSink()
        self.sink.generation = 1
        self.state = DeveloperApiState(self.sink)
        self.logger = Mock()
        self.hooks = app_hooks(
            monotonic=monotonic, time_ns=time_ns, detect_mode=detect_mode,
            traceback=traceback, logger=self.logger, ScreenReader=ScreenReader,
        )
        window = self.window = Mock(
            _account_closing=False, result_database=self.db,
            config=NS(capture_method="obs_websocket", monitor_source_name="Live B",
                      direct_capture_title="", screen_orientation_override=None),
            screen_reader=self.live, current_mode=detect_mode.play,
            _developer_api_state=self.state, _result_registered=False,
            _developer_play_reader=self.live_score,
        )
        window._rival_storage_blocks_results.return_value = False
        window.obs_manager.is_capture_ready.return_value = True
        window.obs_manager.is_spout_capture.return_value = False
        window.obs_manager.screenshot.side_effect = self.deliver_live_image
        window._read_developer_play.side_effect = lambda *args: self.hooks[
            "_read_developer_play"](window, *args)
        self.enterContext(patch.object(ScreenReader, "_auto_detect_orientation",
                                       return_value=screen_orientation.top_up))

    def deliver_live_image(self):
        self.window.obs_manager.screen = self.play_image

    @staticmethod
    def is_import_image(reader):
        return reader.current_image.getpixel((540, 900))[0] == 207

    def result_data(self, reader):
        is_a = self.is_import_image(reader)
        return dict(title="Import A" if is_a else "Live B",
                    difficulty=difficulty.exhaust, score=9123456 if is_a else 1234567,
                    exscore=123 if is_a else 0, lamp=clear_lamp.clear,
                    detect_mode=detect_mode.result)

    def create_worker(self):
        dialog = Mock(_img_worker=None, result_database=self.db, screen_reader=self.live)
        dialog._can_start_data_job.return_value = True
        dialog.result_image_path_edit.text.return_value = str(self.folder)
        # Actual dialog entry point; control the worker scheduler to produce
        # the exact interleaving below rather than a flaky timing race.
        with patch.object(ImageImportWorker, "start"):
            ConfigDialog._on_result_images_import(dialog)
        worker = dialog._img_worker
        self.assertIsInstance(worker, ImageImportWorker)
        finished, errors = [], []
        worker.finished.connect(lambda *args: finished.append(args))
        worker.error.connect(errors.append)
        return worker, finished, errors

    def tick_live(self):
        self.hooks["main_loop"](self.window)
        self.logger.error.assert_not_called()

    def assert_live_play(self):
        self.assertEqual(self.window.current_mode, detect_mode.play)
        self.window._process_result.assert_not_called()
        self.assertEqual(self.sink.last("screen")["data"]["mode"], "play")
        data = self.sink.last("play")["data"]
        self.assertEqual((data["score"], data["ex_score"], data["valid"]),
                         (1234567, 0, True))
        self.assertEqual(self.sink.confirms(), [])
        self.assertEqual(self.live.corrected_screen.tobytes(), self.play_image.tobytes())

    def assert_import(self, finished, errors):
        self.assertEqual(errors, [])
        self.assertEqual(finished, [(1, 1)])
        self.assertEqual(len(self.db.results), 2)
        row = self.db.results[-1]
        self.assertEqual((row.title, row.score, row.exscore), ("Import A", 9123456, 123))
        self.assertEqual(Path(row.image_path), self.image_path)
        self.assertEqual(self.db.db.execute(
            "SELECT title, score, exscore FROM personal_results WHERE id > 1").fetchone()[:],
            ("Import A", 9123456, 123))

    def test_live_obs_capture_interrupts_import_result_ocr(self):
        worker, finished, errors = self.create_worker()
        def classify(reader):
            return detect_mode.result if self.is_import_image(reader) else detect_mode.play
        def read_result(reader):
            self.tick_live()
            return self.result_data(reader)
        with patch.object(ScreenReader, "detect_screen", classify), patch.object(
                ScreenReader, "read_from_result", read_result):
            worker.run()
        # The live frame is read correctly, and the imported result must
        # still be A even though the live capture B interrupted its OCR.
        self.assert_live_play()
        self.assert_import(finished, errors)

    def test_import_interrupts_live_frame_before_classification(self):
        worker, finished, errors = self.create_worker()
        imported = False
        def classify(reader):
            nonlocal imported
            if reader is self.live and not imported:
                imported = True
                worker.run()
            return detect_mode.result if self.is_import_image(reader) else detect_mode.play
        with patch.object(ScreenReader, "detect_screen", classify), patch.object(
                ScreenReader, "read_from_result", lambda r: self.result_data(r)):
            self.tick_live()
        self.assertTrue(imported)
        self.assert_import(finished, errors)
        self.assert_live_play()

    def test_import_interrupts_live_score_handoff_after_classification(self):
        worker, finished, errors = self.create_worker()
        def classify(reader):
            return detect_mode.result if self.is_import_image(reader) else detect_mode.play
        def handoff(*args):
            # Live mode was already classified as play but its image has not
            # yet been read by the bundled calibrated PlayScoreReader.
            worker.run()
            self.hooks["_read_developer_play"](self.window, *args)
        self.window._read_developer_play.side_effect = handoff
        with patch.object(ScreenReader, "detect_screen", classify), patch.object(
                ScreenReader, "read_from_result", lambda r: self.result_data(r)):
            self.tick_live()
        self.assert_import(finished, errors)
        self.assert_live_play()

    def test_image_import_does_not_reset_live_reader_state_or_orientation(self):
        worker, finished, errors = self.create_worker()
        # Simulate live rotation override and accumulated state. Saved
        # result images are already corrected or must auto-detect their
        # own orientation, not inherit the capture override.
        self.live.set_orientation(screen_orientation.top_right)
        self.live._fail_count = 7
        self.live._select_margin = 45
        self.live.select_held = True
        self.live.select_edit_token = b"live"
        self.live.normalization_evidence = {"live": True}
        original = self.live.current_image
        with patch.object(ScreenReader, "detect_screen", return_value=detect_mode.result), patch.object(
                ScreenReader, "read_from_result", lambda r: self.result_data(r)):
            worker.run()
        self.assert_import(finished, errors)
        self.assertIs(self.live.current_image, original)
        self.assertEqual(self.live.get_orientation(), screen_orientation.top_right)
        self.assertEqual(self.live._fail_count, 7)
        self.assertEqual(self.live._select_margin, 45)
        self.assertTrue(self.live.select_held)
        self.assertEqual(self.live.select_edit_token, b"live")
        self.assertEqual(self.live.normalization_evidence, {"live": True})
        self.assertIsNot(worker.screen_reader, self.live)
        self.assertIs(worker.screen_reader._song_db, self.db.song_database)


    def test_saved_summary_ocr_does_not_change_live_reader(self):
        self.window.accounts = self.accounts
        self.window.config.autosave_image = True
        self.window.config.image_save_path = str(self.folder)
        self.window.start_time_with_offset = 0
        self.window.song_database = self.db.song_database
        self.window._should_include_saved_summary_image.return_value = True
        item = NS(timestamp=1)
        make_summary = Mock()
        self.hooks.update(
            Path=Path, account_summary_images=Mock(return_value=[self.image_path]),
            expand_result_info_area=expand_result_info_area,
            capture_summary_item_from_screen=Mock(return_value=item),
            generate_summary_from_items=make_summary,
        )
        original = self.live.current_image
        with patch.object(ScreenReader, "detect_screen", return_value=detect_mode.result), patch.object(
                ScreenReader, "read_from_result", lambda r: self.result_data(r)):
            self.hooks["_load_recent_result_images_for_summary"](self.window)
        self.logger.error.assert_not_called()
        self.hooks["capture_summary_item_from_screen"].assert_called_once()
        make_summary.assert_called_once()
        self.assertIs(self.live.current_image, original)
        self.assertEqual(self.live_score.read(self.live.current_image).score, 1234567)

if __name__ == "__main__":
    unittest.main()
