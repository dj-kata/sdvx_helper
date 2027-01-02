"""Native-size result badge boundaries. No full captures or private fixtures."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from src import result_badge as badge
from src.classes import difficulty, result_score_display_mode
from src.discord_dialog import _DiscordTestSendWorker
from src.screen_reader import ScreenReader


class ResultBadge(unittest.TestCase):
    def test_native_crop_with_changed_text_alpha_and_background(self):
        refs = badge.templates()
        self.assertGreater(min(np.abs(a-b).mean() for i,a in enumerate(refs) for b in refs[:i]), 24)
        for i, expected in enumerate([difficulty.novice, difficulty.advanced, difficulty.exhaust]
                                     + [difficulty.maximum]*6):
            # Perturb every channel and replace the level/frame independently.
            rgb = np.where(refs[i]<128, refs[i]+7, refs[i]-7).reshape(21,62,3).astype("uint8")
            for mode in ("RGB", "RGBA"):
                frame = Image.new(mode,(1080,1920),"yellow")
                frame.paste(Image.fromarray(rgb),(66,875))
                if mode == "RGBA":
                    frame.putalpha(0)
                self.assertEqual(ScreenReader._read_difficulty_from_result(None,frame), expected)

    def test_exact_threshold_and_one_unit_over(self):
        ref = badge.templates()[2]
        sign = np.where(ref < 128, 1, -1)
        data = ref + 12*sign
        for more, expected in ((0,difficulty.exhaust),(1,None)):
            data[0] += more*sign[0]
            self.assertEqual(badge.identify(Image.fromarray(data.reshape(21,62,3).astype("uint8"))), expected)
        for color in ("black","lime","white"):
            self.assertIsNone(badge.identify(Image.new("RGB",(62,21),color)))

    def test_frozen_loader_and_missing_or_changed_reference(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        target = root/"resources/result_badges.rgb"
        target.parent.mkdir()
        self.enterContext(patch.object(sys,"frozen",True,create=True))
        self.enterContext(patch.object(sys,"executable",str(root/"app.exe")))
        self.addCleanup(badge.templates.cache_clear)
        for raw in (None,bytes(35154),b"short"):
            if raw is not None:
                target.write_bytes(raw)
            badge.templates.cache_clear()
            self.assertIsNone(badge.identify(Image.new("RGB",(62,21))))
        target.write_bytes((Path(__file__).resolve().parents[1]/"resources/result_badges.rgb").read_bytes())
        badge.templates.cache_clear()
        self.assertIsNotNone(badge.templates())
        self.assertIs(badge.templates(),badge.templates())

    def test_no_jacket_lookup_or_discord_guess(self):
        db = Mock()
        reader = ScreenReader(db)
        reader._img = Image.new("RGB",(1080,1920))
        reader._detect_result_score_display_mode = Mock(return_value=result_score_display_mode.score)
        reader._read_scores_from_result_score_mode = Mock(return_value=(9123456,2345))
        data = reader.read_from_result()
        self.assertIsNone(data["title"])
        self.assertIsNone(data["difficulty"])
        db.identify_jacket.assert_not_called()
        worker = Mock()
        worker._make_reader.return_value.read_from_result.return_value = data
        with patch("src.discord_dialog.SongDatabase"):
            self.assertIsNone(_DiscordTestSendWorker._read_result_image(worker,reader._img))
