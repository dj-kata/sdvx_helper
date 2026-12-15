"""Test VOICEVOX settings and events without OBS, Windows, or an audio device."""

import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PIL import Image
from PySide6.QtWidgets import QApplication, QTabWidget

from src.classes import clear_lamp, detect_mode, difficulty
from src.config import Config
from src.config_dialog import ConfigDialog
from src.voice_guidance import (
    OBS_CONTROL_WARNING, RESULT_SAVED_MESSAGE, SHUTDOWN_MESSAGE, SPOUT_WARNING,
    STARTUP_MESSAGE, VoiceGuidance, personal_best_announcements, synthesize,
)

ROOT = Path(__file__).resolve().parents[1]


class VoiceSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_old_config_stays_off_and_both_language_tabs_save(self):
        for language, label in (('ja', '音声案内'), ('en', 'Voice Guidance')):
            with self.subTest(language=language), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'config.json'
                path.write_text(json.dumps({'language': language, 'keep_on_top': True}), encoding='utf-8')
                config = Config(path)
                self.assertFalse(config.enable_voice_guidance)
                with patch('src.config_dialog.audio_output_devices', return_value=[('device', 'Example')]):
                    dialog = ConfigDialog(config)
                tabs = dialog.findChild(QTabWidget)
                self.assertIn(label, [tabs.tabText(i) for i in range(tabs.count())])
                self.assertFalse(dialog.voice_options.isEnabled())
                dialog.enable_voice_guidance_check.setChecked(True)
                self.assertTrue(dialog.voice_options.isEnabled())
                dialog.voice_item_checks['errors'].setChecked(False)
                dialog.voicevox_url_edit.setText('http://127.0.0.1:50022/')
                dialog.voicevox_speaker_spin.setValue(3)
                dialog.voice_output_combo.setCurrentIndex(1)
                dialog.voice_volume_spin.setValue(44)
                dialog.voice_pan_spin.setValue(-30)
                dialog.accept()
                reloaded = Config(path)
                self.assertTrue(reloaded.enable_voice_guidance)
                self.assertTrue(reloaded.keep_on_top)
                self.assertFalse(reloaded.voice_errors)
                self.assertEqual(reloaded.voicevox_url, 'http://127.0.0.1:50022')
                self.assertEqual(reloaded.voicevox_speaker_id, 3)
                self.assertEqual(reloaded.voice_output_device, 'device')
                self.assertEqual(reloaded.voice_volume, 44)
                self.assertEqual(reloaded.voice_pan, -30)

    def test_preview_uses_unsaved_controls_and_reports_failure(self):
        with tempfile.TemporaryDirectory() as folder, patch(
            'src.config_dialog.audio_output_devices', return_value=[]
        ):
            path = Path(folder) / 'config.json'
            config = Config(path)
            config.voice_output_device = 'disconnected-device'
            dialog = ConfigDialog(config)
            self.assertEqual(dialog.voice_output_combo.currentData(), 'disconnected-device')
            dialog.voicevox_url_edit.setText('http://127.0.0.1:50029')
            worker = Mock(failed=True)
            worker.is_alive.return_value = False
            with patch('src.config_dialog.start_voice_preview', return_value=worker) as preview:
                dialog.voice_test_button.click()
                preview.assert_called_once_with('http://127.0.0.1:50029', 1, 'disconnected-device', 100, 0)
                self.assertFalse(dialog.voice_test_button.isEnabled())
                dialog._poll_voice_test()
            self.assertTrue(dialog.voice_test_button.isEnabled())
            self.assertEqual(dialog.voice_test_status.text(), dialog.ui.voice.test_failed)
            self.assertFalse(path.exists())


class VoiceEngineTests(unittest.TestCase):
    def test_engine_api_uses_correct_requests_and_configured_style(self):
        with patch('src.voice_guidance.urlopen', side_effect=[io.BytesIO(b'{"speedScale":1}'),
                                                              io.BytesIO(b'wav')]) as open_url:
            self.assertEqual(synthesize('スコア更新', 'http://localhost:50021', 9), b'wav')
        query, wav = (call.args[0] for call in open_url.call_args_list)
        self.assertEqual(query.get_method(), 'POST')
        self.assertEqual(wav.get_method(), 'POST')
        self.assertEqual(urlsplit(query.full_url).path, '/audio_query')
        self.assertEqual(parse_qs(urlsplit(query.full_url).query), {'text': ['スコア更新'], 'speaker': ['9']})
        self.assertEqual(urlsplit(wav.full_url).path, '/synthesis')
        self.assertEqual(parse_qs(urlsplit(wav.full_url).query), {'speaker': ['9']})
        self.assertEqual(json.loads(wav.data), {'speedScale': 1})

    def test_first_failed_and_same_bests_do_not_announce(self):
        result = SimpleNamespace(lamp=clear_lamp.played, score=9800000, exscore=5231)
        self.assertEqual(personal_best_announcements(result, None, None, clear_lamp.noplay), [])
        self.assertEqual(personal_best_announcements(result, 9800000, 5231, clear_lamp.played), [])
        result.lamp = clear_lamp.uc
        self.assertEqual(personal_best_announcements(result, 9700000, 5200, clear_lamp.exc),
                         ['初アルティメットチェーン', 'スコア更新', 'EXスコア更新'])

    def test_queue_events_and_deduplicate_configured_input_warnings(self):
        config = SimpleNamespace(enable_voice_guidance=True, voice_volume=35)
        calls = []
        with patch('src.voice_guidance.synthesize', side_effect=lambda text, *_: text) as engine, patch(
            'src.voice_guidance.play_wav', side_effect=lambda text, *_args, **_kwargs: calls.append(text)
        ) as audio:
            voice = VoiceGuidance(config)
            self.addCleanup(voice.shutdown)
            voice.announce('startup', STARTUP_MESSAGE)
            voice.obs_status(obs_required=False, obs_connected=False, spout_enabled=False, spout_connected=False)
            voice.announce('result_saved', RESULT_SAVED_MESSAGE)
            for connected in (False, False, True, False):
                voice.obs_status(obs_required=True, obs_connected=connected,
                                 spout_enabled=True, spout_connected=connected)
            voice._queue.join()
            voice.shutdown()
            voice._worker.join(2)
            self.assertTrue(voice.is_finished())
            self.assertEqual(calls, [STARTUP_MESSAGE, RESULT_SAVED_MESSAGE,
                                     OBS_CONTROL_WARNING, SPOUT_WARNING,
                                     OBS_CONTROL_WARNING, SPOUT_WARNING, SHUTDOWN_MESSAGE])
            self.assertEqual(engine.call_count, 5)  # repeated errors reuse cached WAVs
            self.assertEqual(audio.call_args_list[0].args[1:4], ('', 35, 0))

    def test_disable_invalidates_queued_messages_and_cancel_drops_late_audio(self):
        started, release = threading.Event(), threading.Event()
        def slow(*_args):
            started.set()
            release.wait(2)
            return b'wav'
        with patch('src.voice_guidance.synthesize', side_effect=slow), patch(
            'src.voice_guidance.play_wav'
        ) as audio:
            voice = VoiceGuidance(SimpleNamespace(enable_voice_guidance=True))
            self.addCleanup(voice.shutdown)
            self.addCleanup(release.set)
            voice.announce('startup', STARTUP_MESSAGE)
            self.assertTrue(started.wait(2))
            voice.announce('result_saved', RESULT_SAVED_MESSAGE)
            voice.set_config(SimpleNamespace(enable_voice_guidance=False))
            voice.shutdown()
            self.assertTrue(voice.cancel_shutdown())
            release.set()
            voice._worker.join(2)
            self.assertTrue(voice.is_finished())
            audio.assert_not_called()

    def test_engine_probe_recovers_without_blocking_caller(self):
        voice = VoiceGuidance(SimpleNamespace(enable_voice_guidance=True, voice_shutdown=False))
        self.addCleanup(voice.shutdown)
        with patch('src.voice_guidance.urlopen', side_effect=[OSError('offline'), io.BytesIO(b'"0.25.0"')]):
            self.assertIsNone(voice.poll_connection())
            voice._connection_thread.join(2)
            self.assertFalse(voice.poll_connection())
            voice._next_connection_check = 0
            voice.poll_connection()
            voice._connection_thread.join(2)
            self.assertTrue(voice.poll_connection())


class ResultHookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader('sdvx_voice_test_main', str(ROOT / 'sdvx_helper.pyw'))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.main = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.main)

    def test_recognized_result_announces_best_only_for_new_registration(self):
        for added in (True, False):
            with self.subTest(added=added):
                data = {'title': 'Example', 'difficulty': difficulty.exhaust, 'lamp': clear_lamp.uc,
                        'score': 9900000, 'exscore': 3210}
                target = Mock()
                target.config = SimpleNamespace(autosave_image=True, result_image_cache_enabled=False)
                target._result_registered = False
                target.song_database.get_song_info.return_value.get_level.return_value = 18
                target.result_timestamp = 1
                target._session_result_image_id = None
                target.screen_reader.read_from_result.return_value = data
                target.result_data_pre = 'stable'
                target._result_data_key.return_value = 'stable'
                target.result_database.get_best.return_value = (9800000, 3100, clear_lamp.exc)
                target.result_database.add.return_value = added
                target._portal_pending_results = []
                target.score_viewer = None
                target.play_count = 0
                target._result_image_path = 'already saved'
                self.main.MainWindow._process_result(target)
                self.main.MainWindow._process_result(target)
                self.assertEqual(target.result_database.add.call_count, 1)
                if added:
                    result, score, exscore, lamp = target.voice_guidance.personal_best.call_args.args
                    self.assertEqual((result.title, score, exscore, lamp), ('Example', 9800000, 3100, clear_lamp.exc))
                    target.voice_guidance.personal_best.assert_called_once()
                else:
                    target.voice_guidance.personal_best.assert_not_called()

    def test_result_saved_only_after_successful_result_image_write(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Mock()
            target.config = SimpleNamespace(
                image_save_path=folder, image_save_format='png',
                autosave_result_info_area_only=False, save_result_rivals=False,
            )
            target.current_title = None
            target.screen_reader.is_onresult.return_value = True
            target._result_rival_rows.return_value = []
            image = Image.new('RGB', (16, 16))
            full_path = self.main.MainWindow.save_image(target, screen=image)
            self.assertTrue(full_path.is_file())
            target.voice_guidance.announce.assert_called_once_with('result_saved', RESULT_SAVED_MESSAGE)
            target.voice_guidance.reset_mock()
            with patch.object(Image.Image, 'save', side_effect=OSError('disk full')):
                self.assertFalse(self.main.MainWindow.save_image(target, screen=image))
            target.voice_guidance.announce.assert_not_called()
            target.screen_reader.is_onresult.return_value = False
            self.assertTrue(self.main.MainWindow.save_image(target, screen=image).is_file())
            target.voice_guidance.announce.assert_not_called()
