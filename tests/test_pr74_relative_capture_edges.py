"""R17 path representation parity and fail-closed normalization."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_select_register import quadrant
from tools.select_register import scan


class ScanRootTests(unittest.TestCase):
    def test_scan_preserves_source_digest_and_error(self):
        with TemporaryDirectory(dir=Path.cwd().parent) as tmp:
            root = Path(tmp) / "captures"
            valid = root / "chart_valid"
            invalid = root / "chart_missing"
            valid.mkdir(parents=True)
            invalid.mkdir()
            quadrant().save(valid / "jacket.png")
            relative = Path(os.path.relpath(root))
            expected = scan(root, None)
            self.assertEqual(scan(relative, None), expected)
            self.assertEqual([r["source"] for r in expected],
                             ["chart_missing", "chart_valid"])
            self.assertIn("error", expected[0])
            self.assertIn("hash", expected[1])

    def test_normalization_must_not_change_physical_root(self):
        relative = Path("link") / ".." / "captures"
        # Portable guard test; no Windows symlink creation permission needed.
        with patch.object(Path, "samefile", return_value=False), \
                patch.object(Path, "rglob") as traversal:
            with self.assertRaisesRegex(ValueError, "capture root changes"):
                scan(relative, None)
            traversal.assert_not_called()
