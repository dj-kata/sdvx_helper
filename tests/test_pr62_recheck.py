"""Additional PR #62 checks for 45876d8.

Run from the sdvx_helper root with Python 3.12 and Pillow.
All files are synthetic and live in a temporary directory.
"""

import bz2
import contextlib
import io
import json
import pickle
import shutil
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path.cwd()))
from tools import select_register as reg


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class ApprovalRecheck(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        master = base / "master"
        titles = {"A": ["A", "Artist", "", 4, 10, 15, 18]}
        master.write_bytes(bz2.compress(pickle.dumps({"titles": titles})))
        self.enterContext(patch.object(reg, "MASTER", master))

        self.root, self.work = base / "input", base / "output"
        self.folder = self.root / "chart_001"
        self.folder.mkdir(parents=True)
        self.out = self.work / "addon.json"
        self.ledger = self.work / "local_approvals.json"
        self.decisions = self.work / "decisions.json"

        image = Image.new("RGB", (384, 384))
        image.paste("white", (59, 36, 199, 176))
        image.save(self.folder / "jacket.png")
        Image.new("RGB", (384, 68), "gray").save(self.folder / "title.png")
        self.scan()
        charts = read(self.work / "charts.json")
        keys = {v["slot"]: k for k, v in charts.items()}
        self.exh, self.app = keys["exh"], keys["APPEND"]

    def scan(self):
        reg.run(self.root, self.work)

    def row(self):
        return read(self.work / "review.json")["captures"][0]

    def choose(self, key):
        data = {
            self.folder.name: {
                "key": key,
                "status": "approved",
                "stable_normal": True,
                "digest": self.row()["digest"],
            }
        }
        self.decisions.write_text(json.dumps(data), encoding="utf-8")

    def snapshot(self):
        return tuple(
            p.read_bytes() if p.exists() else None for p in (self.out, self.ledger)
        )

    def approve_wrong_slot(self):
        self.choose(self.exh)
        self.scan()
        self.assertEqual(set(read(self.out)["normal"]), {self.exh})

    def add_missing_right_title(self):
        old = self.row()
        self.assertEqual(old["missing_titles"], ["title_right.png"])
        Image.new("RGB", (408, 42), "gray").save(self.folder / "title_right.png")
        # Rescan to obtain the new digest, then explicitly re-review the image.
        self.decisions.unlink()
        self.scan()
        updated = self.row()
        self.assertEqual(old["source"], updated["source"])
        self.assertEqual(old["hash"], updated["hash"])
        self.assertNotEqual(old["digest"], updated["digest"])
        self.assertEqual(updated["missing_titles"], [])

    def test_original_correction_stops_and_preserves_both_files(self):
        self.approve_wrong_slot()
        before = self.snapshot()
        self.choose(self.app)
        with self.assertRaisesRegex(ValueError, "chart_001.*新規作業先"):
            self.scan()
        self.assertEqual(self.snapshot(), before)

    def test_r1b_correction_after_title_recovery(self):
        """Same capture and same jacket must not acquire two approvals."""
        self.approve_wrong_slot()
        before = self.out.read_bytes()
        self.add_missing_right_title()
        self.choose(self.app)
        try:
            self.scan()
        except ValueError as exc:
            self.assertIn("chart_001", str(exc))
            self.assertEqual(self.out.read_bytes(), before)
            return
        self.assertEqual(
            set(read(self.out)["normal"]),
            {self.app},
            "one jacket has silently been registered in two slots",
        )

    def test_title_recovery_with_same_key_preserves_approval(self):
        self.approve_wrong_slot()
        before = self.out.read_bytes()
        self.add_missing_right_title()
        self.choose(self.exh)
        self.scan()
        self.assertEqual(self.out.read_bytes(), before)

    def test_separate_capture_same_jacket_can_have_another_slot(self):
        self.approve_wrong_slot()
        other = self.root / "chart_002"
        shutil.copytree(self.folder, other)
        choices = read(self.decisions)
        choices[other.name] = choices[self.folder.name] | {"key": self.app}
        self.decisions.write_text(json.dumps(choices), encoding="utf-8")
        self.scan()
        self.assertEqual(set(read(self.out)["normal"]), {self.exh, self.app})

    def fail_one_replace(self, target):
        original = reg.os.replace
        failures = []

        def replace(src, dst, *args, **kwargs):
            if Path(dst) == target and not failures:
                failures.append(str(dst))
                raise PermissionError("simulated sharing violation")
            return original(src, dst, *args, **kwargs)

        with (
            patch.object(reg.os, "replace", replace),
            self.assertRaises((OSError, ValueError)),
        ):
            self.scan()
        self.assertEqual(failures, [str(target)])

    def test_r4_failed_addon_replace_does_not_commit_approval(self):
        """A failed proposal must not count as a past approval on retry."""
        before = self.out.read_bytes()
        pair = self.snapshot()
        self.choose(self.exh)
        self.fail_one_replace(self.out)
        self.assertEqual(self.snapshot(), pair)
        self.assertEqual(self.out.read_bytes(), before)
        self.choose(self.app)
        try:
            self.scan()
        except ValueError as exc:
            self.fail(f"an unpublished EXH approval blocked the corrected retry: {exc}")
        self.assertEqual(set(read(self.out)["normal"]), {self.app})

    def test_ledger_write_failure_preserves_output(self):
        before = self.snapshot()
        self.choose(self.exh)
        self.fail_one_replace(self.ledger)
        self.assertEqual(self.snapshot(), before)
        self.choose(self.app)
        self.scan()
        self.assertEqual(set(read(self.out)["normal"]), {self.app})


if __name__ == "__main__":
    unittest.main(verbosity=2)
