"""スマホ向けの一時リザルト画像を検証する。"""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from PIL import Image, ImageChops

from src.classes import clear_lamp, detect_mode, difficulty
from src.mobile_http_server import MobileScoreHTTPServer
from src.result import OneResult
from src.result_database import ResultDatabase
from src.result_image import prepare_result_image, RESULT_INFO_CROP_RECT


class SessionResultImageTests(unittest.TestCase):
    def test_http_images_combination_and_cleanup(self):
        with TemporaryDirectory() as tmp, patch('src.result_database._DB_PATH', str(Path(tmp) / 'test.db')), patch(
            'src.result_database._PLAYLOG_PATH', Path(tmp) / 'playlog.sdvxh',
        ):
            db = ResultDatabase()
            db.config = SimpleNamespace(result_image_cache_enabled=True, player_name='')
            server = MobileScoreHTTPServer(db, host='127.0.0.1', port=0)
            db.mobile_http_server = server
            try:
                screen = Image.new('RGB', (64, 32), 'red')
                saved = Path(tmp) / 'saved.jpg'
                screen.save(saved)
                permanent = OneResult(
                    'Saved', difficulty.exhaust, clear_lamp.clear, score=123,
                    timestamp=100, detect_mode=detect_mode.result, image_path=str(saved),
                )
                db.results.append(permanent)
                first = OneResult('Unknown result', None, None, timestamp=101, detect_mode=detect_mode.result)
                first_id = db.cache_session_result_image(first, screen)
                result = OneResult('Recognized', difficulty.exhaust, clear_lamp.clear, score=123,
                                   timestamp=101, detect_mode=detect_mode.result)
                db.update_session_result_image(first_id, result)
                db.results.append(result)
                db.mobile_receipt_start_time = 0
                second_id = db.cache_session_result_image(first, screen)
                self.assertNotEqual(first_id, second_id)
                self.assertIsNone(result.image_path)
                self.assertEqual(db.db.get_all_personal_results(), [])
                self.assertEqual(db._mobile_result_image_url(result), f'/api/result-images/{first_id}')
                paths = [db.get_mobile_result_image_path(image_id) for image_id in (first_id, second_id)]

                server.start()
                base = f'http://127.0.0.1:{server.httpd.server_port}'
                with urlopen(base + '/api/folders', timeout=5) as response:
                    folders = {folder['id']: folder for folder in json.load(response)['special']}
                self.assertNotIn('session-images', folders)
                self.assertEqual(folders['saved-images']['count'], 3)
                self.assertEqual(folders['receipt']['count'], 2)
                with urlopen(base + '/api/folders/receipt', timeout=5) as response:
                    receipt = json.load(response)
                self.assertEqual([item['id'] for item in receipt['items']], ['v2', 'v1'])
                with urlopen(base + '/api/receipt-images/v2', timeout=5) as response:
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                    self.assertEqual(response.headers['Content-Type'], 'image/png')
                    with Image.open(io.BytesIO(response.read())) as receipt_image:
                        self.assertEqual(receipt_image.width, 1200)
                        self.assertGreater(receipt_image.height, 100)
                receipt_dir = Path(tmp) / 'out'
                receipt_dir.mkdir()
                v1_body = b'unchanged-summary-full-png'
                (receipt_dir / 'summary_full.png').write_bytes(v1_body)
                real_path = Path
                with patch(
                    'src.mobile_http_server.Path',
                    side_effect=lambda value: receipt_dir if str(value) == 'out' else real_path(value),
                ):
                    with urlopen(base + '/api/receipt-images/v1', timeout=5) as response:
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
                        self.assertEqual(response.headers['Content-Type'], 'image/png')
                        self.assertEqual(response.read(), v1_body)
                with urlopen(base + '/api/folders/saved-images', timeout=5) as response:
                    items = json.load(response)['items']
                self.assertEqual([item['title'] for item in items], ['Unknown result', 'Recognized', 'Saved'])
                with urlopen(base + items[0]['image_url'], timeout=5) as response:
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                    self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
                preferred = Path(tmp) / 'preferred.jpg'
                Image.new('RGB', (32, 16), 'blue').save(preferred)
                result.image_path = str(preferred)
                with urlopen(base + items[1]['image_url'], timeout=5) as response:
                    self.assertEqual(response.read(), preferred.read_bytes())
                preferred.unlink()
                self.assertEqual(db.get_mobile_result_image_path(first_id), paths[0])
                with urlopen(base + f'/api/combined-result-image?ids={first_id},0-100', timeout=5) as response:
                    with Image.open(io.BytesIO(response.read())) as combined:
                        self.assertEqual(combined.size, (128, 32))

                db.config.result_image_cache_enabled = False
                db.clear_session_result_images()
                self.assertIsNone(db.cache_session_result_image(first, screen))
                with self.assertRaises(HTTPError) as missing:
                    urlopen(base + items[0]['image_url'], timeout=5)
                self.assertEqual(missing.exception.code, 404)
                self.assertTrue(all(not path.exists() for path in paths))
                self.assertTrue(saved.exists())

                db.config.result_image_cache_enabled = True
                last_id = db.cache_session_result_image(first, screen)
                last_path = db.get_mobile_result_image_path(last_id)
            finally:
                db.shutdown()
            self.assertFalse(last_path.exists())
            self.assertTrue(saved.exists())


    def test_rival_panel_respects_the_result_crop(self):
        source = Image.new('RGB', (1080, 1920), 'black')
        rows = [
            dict(rank=i, player='Long rival name ' * 12, score=9781598, exscore=8319, lamp=2)
            for i in range(1, 12)
        ]
        original_crop = source.crop(RESULT_INFO_CROP_RECT)
        compact = prepare_result_image(source, crop=True, rival_rows=rows)
        full = prepare_result_image(source, crop=False, rival_rows=rows)
        self.assertEqual(compact.size, (1080, 864))
        compact_bounds = ImageChops.difference(compact, original_crop).getbbox()
        full_bounds = ImageChops.difference(full, source).getbbox()
        self.assertEqual(compact_bounds[:2], (598, 742))
        self.assertLessEqual(compact_bounds[3], 864)
        self.assertGreater(full_bounds[3], RESULT_INFO_CROP_RECT[3])
        self.assertEqual(source.getbbox(), None)
        self.assertEqual(prepare_result_image(source, crop=True).tobytes(), original_crop.tobytes())
