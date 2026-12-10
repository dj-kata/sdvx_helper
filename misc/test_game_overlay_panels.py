"""ゲーム内オーバーレイの領域と画面向きの回帰テスト。"""

from types import SimpleNamespace
import unittest

from PIL import Image

from src.classes import detect_mode, screen_orientation
from src.game_overlay_panels import overlay_panels, overlay_viewport
from src.screen_reader import ScreenReader


class GameOverlayPanelsTests(unittest.TestCase):
    def test_panel_visibility_and_areas(self):
        config = SimpleNamespace(
            game_overlay_rivals=True, game_overlay_song_history=True,
            game_overlay_today_results=True,
        )
        song = {"title": "Test chart", "rival_items": [{"player": "Rival"}]}
        today = [{"title": "Played today"}]
        select = overlay_panels(detect_mode.select, config, song, today)
        self.assertEqual([kind for kind, _, _ in select], ["rivals", "history", "today"])
        self.assertLess(select[0][1][1], 757)  # ジャケット下
        self.assertGreaterEqual(select[2][1][1], 1615)  # ゲージ下

        for mode in (detect_mode.result, detect_mode.result_exscore):
            result = overlay_panels(mode, config, song, today)
            self.assertEqual([kind for kind, _, _ in result], ["rivals", "history"])
            self.assertGreater(result[0][1][0], 613)
            self.assertGreater(result[1][1][1], 1524)

        self.assertEqual(overlay_panels(detect_mode.play, config, song, today), ())
        config.game_overlay_rivals = False
        config.game_overlay_song_history = False
        self.assertEqual([panel[0] for panel in overlay_panels(detect_mode.select, config, song, today)], ["today"])
        self.assertEqual(overlay_panels(detect_mode.result, config, song, today), ())

    def test_viewport_follows_both_rotations_and_black_bars(self):
        region = (0.125, 0.125, 0.875, 0.875)
        for orientation, angle in ((screen_orientation.top_right, 90), (screen_orientation.top_left, -90)):
            self.assertEqual(
                overlay_viewport(1920, 1080, (1920, 1080), orientation, region),
                (angle, (135., 240., 810., 1440.)),
            )
        self.assertEqual(
            overlay_viewport(1080, 1920, (1080, 1920), screen_orientation.top_up, region),
            (0, (135., 240., 810., 1440.)),
        )
        self.assertEqual(
            overlay_viewport(1080, 1920, (1920, 1080), screen_orientation.top_right, region),
            (0, (0., 0., 1080., 1920.)),
        )

    def test_reader_reports_the_same_crop_used_for_recognition(self):
        image = Image.new("RGB", (192, 108))
        image.paste("white", (24, 12, 168, 96))
        reader = ScreenReader(None, orientation=screen_orientation.top_right)
        reader.update_screen(image)
        x1, y1, x2, y2 = reader.portrait_content_region
        self.assertEqual((round(x1 * 108), round(y1 * 192), round(x2 * 108), round(y2 * 192)),
                         (12, 24, 96, 168))
        self.assertEqual(reader.current_image.size, (1080, 1920))
