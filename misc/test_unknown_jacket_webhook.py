"""未認識ジャケット通知の経路とビルド用設定を検証する。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from src import unknown_jacket_webhook as webhook
from src.classes import clear_lamp, difficulty, result_score_display_mode
from src.jacket_webhook_config import SIDECAR_NAME, read_webhook_settings, stage_webhook_settings
from src.score_viewer import ScoreViewer
from src.screen_reader import ScreenReader


class UnknownJacketWebhookTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new('RGB', (64, 64), 'blue')

    def test_build_stages_only_webhook_keys_and_clears_removed_routes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / '.env'
            key = webhook.RESULT_UNKNOWN_NOV_URL_ENV
            source.write_text(f'export {key}="https://example.invalid/nov"\nother=ignore\n', encoding='utf-8-sig')
            stage_webhook_settings(source, root / 'build')
            staged = root / 'build' / SIDECAR_NAME
            self.assertEqual(read_webhook_settings(staged), {key: 'https://example.invalid/nov'})
            self.assertNotIn('other', staged.read_text())
            source.unlink()
            stage_webhook_settings(source, root / 'build')
            self.assertEqual(read_webhook_settings(staged), {})

    def test_frozen_app_reads_beside_executable_with_env_override(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = webhook.EDIT_MISSING_HASH_URL_ENV
            (root / SIDECAR_NAME).write_text(f'{key}=https://example.invalid/staged\n')
            with patch.object(webhook.sys, 'frozen', True, create=True), patch.object(
                webhook.sys, 'executable', str(root / 'sdvx_helper.exe'),
            ):
                self.assertEqual(webhook._webhook_url(key), 'https://example.invalid/staged')
                (root / '.env').write_text(f'{key}=https://example.invalid/local\n')
                self.assertEqual(webhook._webhook_url(key), 'https://example.invalid/local')
                (root / '.env').write_text(f'{key}=\n')
                self.assertEqual(webhook._webhook_url(key), '')

    def test_result_and_edit_use_separate_routes(self):
        with patch.object(webhook, '_sent_keys', set()), patch.object(
            webhook, '_webhook_url', return_value='https://example.invalid/hook',
        ) as lookup, patch.object(webhook.threading, 'Thread'):
            for diff, route in webhook.RESULT_UNKNOWN_ROUTE_BY_DIFF.items():
                with self.subTest(diff=diff):
                    self.assertTrue(webhook.post_unknown_result_jacket(diff, self.image, None, 'test'))
                    lookup.assert_called_with(route)
                    self.assertFalse(webhook.post_unknown_result_jacket(diff, self.image, None, 'test'))
            self.assertTrue(webhook.post_missing_hash_from_edit(difficulty.exhaust, self.image, 'test'))
            lookup.assert_called_with(webhook.EDIT_MISSING_HASH_URL_ENV)

    def test_discord_payload_uses_multipart_with_image_and_json_without(self):
        with patch.object(webhook.requests, 'post', return_value=SimpleNamespace(status_code=204)) as post:
            for image in (self.image, None):
                self.assertTrue(webhook._post_unknown_jacket(
                    'https://example.invalid/hook', 'test', difficulty.novice, 'abc', 'test', image,
                ))
                kwargs = post.call_args.kwargs
                payload = json.loads(kwargs['data']['payload_json']) if image else kwargs['json']
                self.assertIn('abc', payload['content'])
                if image:
                    self.assertTrue(kwargs['files']['files[0]'][1].startswith(b'\x89PNG'))

    def test_result_jacket_survives_score_reading_exception(self):
        reader = SimpleNamespace(
            _img=self.image,
            _detect_result_score_display_mode=Mock(return_value=result_score_display_mode.score),
            _read_difficulty_from_result=Mock(return_value=difficulty.exhaust),
            _song_db=Mock(),
            _read_lamp_from_result=Mock(side_effect=ValueError('test OCR error')),
        )
        reader._song_db.identify_jacket.return_value = None
        result = ScreenReader.read_from_result(reader)
        self.assertIsNone(result['title'])
        self.assertIsNone(result['score'])
        self.assertIsNotNone(result['jacket_img'])
        self.assertEqual(result['difficulty'], difficulty.exhaust)

    def test_edit_submission_reports_even_if_score_does_not_improve(self):
        viewer = Mock()
        viewer.result_database.song_database.get_song_info.return_value = None
        viewer.result_database.add.return_value = False
        viewer._edit_data = {'title': None, 'jacket_img': self.image}
        viewer._edit_mode_cb.isChecked.return_value = True
        with patch('src.score_viewer.post_missing_hash_from_edit') as send:
            added = ScoreViewer._do_register(viewer, 'Selected title', difficulty.exhaust, 1, None, clear_lamp.clear)
        self.assertFalse(added)
        send.assert_called_once_with(difficulty.exhaust, self.image, version=viewer.app_version)
