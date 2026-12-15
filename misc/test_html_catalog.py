"""Exercise catalog selection and packaged previews without opening the app or OBS."""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.html_catalog import HtmlCatalog, _TEMPLATES

ROOT = Path(__file__).resolve().parents[1]


class HtmlCatalogPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(ROOT)

    def test_every_catalog_item_loads_packaged_preview(self):
        for japanese in (True, False):
            with self.subTest(japanese=japanese):
                dialog = HtmlCatalog(japanese=japanese)
                self.assertEqual(dialog.templates.topLevelItemCount(), len(_TEMPLATES))
                self.assertFalse(dialog.preview.pixmap().isNull())
                self.assertIn(_TEMPLATES[0][1 if japanese else 2], dialog.preview.accessibleName())
                keys = set()
                for index, (filename, _, _, width, height) in enumerate(_TEMPLATES):
                    dialog.templates.setCurrentItem(dialog.templates.topLevelItem(index))
                    self.assertEqual(Path(dialog.templates.selected_path()).name, filename)
                    self.assertEqual(dialog.templates.currentItem().text(2), f"{width} × {height}")
                    pixmap = dialog.preview.pixmap()
                    self.assertFalse(pixmap.isNull(), filename)
                    self.assertLessEqual(pixmap.width(), dialog.preview.width())
                    self.assertLessEqual(pixmap.height(), dialog.preview.height())
                    self.assertIn(dialog.templates.currentItem().text(0), dialog.preview.accessibleName())
                    keys.add(pixmap.cacheKey())
                self.assertEqual(len(keys), len(_TEMPLATES))
                dialog.close()

    def test_missing_image_clears_old_preview_and_leaves_path_available(self):
        dialog = HtmlCatalog(japanese=False)
        with patch("src.html_catalog.Path.is_file", return_value=False):
            dialog.templates.setCurrentItem(dialog.templates.topLevelItem(1))
        self.assertTrue(dialog.preview.pixmap().isNull())
        self.assertEqual(dialog.preview.text(), "No preview image available")
        dialog.copy_path()
        self.assertEqual(self.app.clipboard().text(), dialog.templates.selected_path())
        with patch("src.html_catalog.QDesktopServices.openUrl") as open_url:
            dialog.open_template()
            self.assertEqual(open_url.call_args.args[0].toLocalFile(), dialog.templates.selected_path())

    def test_empty_catalog_has_placeholder(self):
        with patch("src.html_catalog.Path.is_file", return_value=False):
            dialog = HtmlCatalog()
        self.assertEqual(dialog.templates.topLevelItemCount(), 0)
        self.assertEqual(dialog.preview.text(), "プレビュー画像はありません")
