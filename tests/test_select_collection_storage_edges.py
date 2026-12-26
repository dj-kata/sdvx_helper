"""R18/R22: generated local fixtures; never use real input or private captures."""
import contextlib
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools import select_collection_review as review
from tools.select_collection_simulate import frame, traversal


def quiet(_):
    pass


def inventory(root):
    return {p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest()
            if p.is_file() else None) for p in root.rglob("*")}


class StorageEdges(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        demo.calibration(self.base)
        self.cal = self.base / "calibration.json"
        self.root = self.base / "collection"
        self.det = cap.Detector(cap.load_calibration(self.cal))

    def test_spout_manual_to_down_all_after_failed_initialization(self):
        # Real main/constructor; only receiver, keyboard and acquisition loops
        # simulated. The failed first start must leave a reopenable directory.
        def once(source, detector, recorder, **kw):
            recorder.record(detector.observe(frame()), stable_frames=4, stable_ms=900)
            recorder.finish("fixture")
            return 0

        def automatic(source, detector, recorder, win, **kw):
            return once(source, detector, recorder)

        fake_os = MagicMock(wraps=os)
        fake_os.name = "nt"
        module = MagicMock()
        receiver = module.SpoutCapture.return_value
        receiver.start.side_effect = [False, True, True, True]
        args = ["--calibration", str(self.cal), "--out", str(self.root)]
        with (patch.object(app, "os", fake_os),
              patch.dict(sys.modules, {"PySide6.QtGui": MagicMock(), "src.spout_capture": module}),
              patch.object(app, "run_manual", once),
              patch.object(app, "run_auto", automatic),
              patch("tools.select_collection_route.Win"),
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(app.main(["--mode", "manual", "--once", *args]), 1)
            logs = self.root / "receiver-logs" / "log"
            logs.mkdir()
            (logs / "spout_capture.log").write_text("existing log", encoding="utf8")
            (logs / "spout_capture.log.1").write_text("rotated log", encoding="utf8")
            old = inventory(logs)
            self.assertEqual(app.main(["--mode", "manual", "--once", *args]), 0)
            self.assertEqual(app.main(["--mode", "down", *args]), 0)
            self.assertEqual(app.main(["--mode", "all", *args]), 0)
            self.assertEqual(inventory(logs), old)
        with cap.Catalog(self.root) as catalog:
            self.assertEqual(len(catalog.paths), 1)
            self.assertEqual(catalog.progress["duplicates_this_run"], 1)

    def test_reject_abnormal_log_layout_before_lock(self):
        cases = ("file", "nested", "foreign", "hardlink")
        for name in cases:
            with self.subTest(name=name):
                root = self.base / name
                root.mkdir()
                logs = root / "receiver-logs"
                if name == "file":
                    logs.write_text("not a directory")
                else:
                    (logs / "log").mkdir(parents=True)
                    if name == "nested":
                        (logs / "log" / "another-work").mkdir()
                    elif name == "foreign":
                        (logs / "log" / "decisions.json").write_text("{}")
                    else:
                        target = self.base / "unrelated.log"
                        target.write_text("keep")
                        try:
                            os.link(target, logs / "log" / "spout_capture.log")
                        except OSError:
                            # Portable hardlink support is optional; other
                            # cases still run, and no permission is weakened.
                            continue
                before = inventory(root)
                with self.assertRaises(ValueError):
                    cap.Catalog(root)
                self.assertEqual(inventory(root), before)
                self.assertFalse((root / cap.LOCK).exists())

    def test_existing_log_path_cannot_be_collection_or_link(self):
        logs = self.root / "receiver-logs" / "log"
        logs.mkdir(parents=True)
        for folder in (logs.parent, logs, logs / "new"):
            with self.assertRaises(ValueError):
                cap.Catalog(folder)
        link = self.root / "receiver-logs" / "log" / "spout_capture.log"
        external = self.base / "external.log"
        external.write_text("keep")
        try:
            link.symlink_to(external)
        except OSError:
            return  # Windows may not permit creating symbolic links.
        with self.assertRaises(ValueError):
            cap.Catalog(self.root)
        self.assertEqual(external.read_text(), "keep")
        self.assertFalse((self.root / cap.LOCK).exists())

    def test_frozen_round_overlap_before_any_write_and_resume(self):
        with cap.Catalog(self.root) as cat:
            traversal(self.det, cat, "down", 1, log=quiet)
        rounds = self.base / "reviews"
        session, where, _ = review.review_round(self.root, rounds, self.cal, status=quiet)
        before = inventory(rounds)
        for target in (rounds, where, where / "captures", where / "captures" / "new",
                       where / "work" / ".." / "captures"):
            with self.subTest(target=target):
                with self.assertRaises((ValueError, OSError)):
                    cap.Catalog(target)
                self.assertEqual(inventory(rounds), before)
        session.inputs.revalidate()
        _, same, resumed = review.review_round(self.root, rounds, self.cal, status=quiet)
        self.assertTrue(resumed)
        self.assertEqual(same, where)
        self.assertEqual(inventory(rounds), before)

    def test_interrupted_preparation_reserves_round_before_snapshot(self):
        with cap.Catalog(self.root) as cat:
            traversal(self.det, cat, "down", 1, log=quiet)
        rounds = self.base / "reviews"
        real_copy = review._copy
        def interrupted(root, snapshot, manifest):
            self.assertTrue((snapshot.parent / cap.REVIEW_PREPARING).is_file())
            before = inventory(rounds)
            for target in (rounds, snapshot.parent, snapshot):
                with self.assertRaises(ValueError):
                    cap.Catalog(target)
                self.assertEqual(inventory(rounds), before)
            real_copy(root, snapshot, manifest)
            raise RuntimeError("simulated interruption")
        with patch.object(review, "_copy", interrupted):
            with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
                review.review_round(self.root, rounds, self.cal, status=quiet)
        partial, = rounds.iterdir()
        before = inventory(partial)
        with self.assertRaises(ValueError):
            cap.Catalog(partial / "captures")
        self.assertEqual(inventory(partial), before)
        _, completed, resumed = review.review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        self.assertNotEqual(completed, partial)
        self.assertEqual(inventory(partial), before)

    def test_legacy_round_marker_protects_renamed_root(self):
        old = self.base / "old-review"
        (old / "captures").mkdir(parents=True)
        (old / cap.REVIEW_MARKER).write_text("{}")
        before = inventory(old)
        for target in (old, old / "captures", old / "captures" / "new"):
            with self.assertRaises(ValueError):
                cap.Catalog(target)
        self.assertEqual(inventory(old), before)

    def test_frozen_snapshot_alias_and_reparse_log_are_rejected(self):
        from types import SimpleNamespace
        import stat
        with cap.Catalog(self.root) as cat:
            traversal(self.det, cat, "down", 1, log=quiet)
        _, where, _ = review.review_round(self.root, self.base / "reviews", self.cal, status=quiet)
        snapshot = where / "captures"
        before = inventory(where)
        alias = self.base / "alias"
        try:
            alias.symlink_to(snapshot, target_is_directory=True)
        except OSError:
            pass
        else:
            with self.assertRaises(ValueError):
                cap.Catalog(alias)
            self.assertEqual(inventory(where), before)
        # Exercise Windows' junction/reparse attribute through the real
        # ordinary-tree validator without needing permission to create a
        # directory junction on the test host.
        logs = self.root / "receiver-logs"
        logs.mkdir()
        original_lstat = Path.lstat
        def reparse(path):
            info = original_lstat(path)
            if path == logs:
                return SimpleNamespace(st_mode=info.st_mode,
                    st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info
        prior = inventory(self.root)
        with patch.object(Path, "lstat", reparse):
            with self.assertRaises(ValueError):
                cap.Catalog(self.root)
        self.assertEqual(inventory(self.root), prior)
