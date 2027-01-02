"""Synthetic/offscreen tests only. No desktop, user files or real approvals."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo, select_review_ui as ui
from tools.select_progress import atomic, Cancelled, progress
from tools.select_review import ReviewSession
from tools.select_review_inputs import generate_inputs, STATE_NAME
from tools.select_review_job import Job, Jobs


class ReviewJobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def session(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name) / "demo"
        root = demo.generate(base)
        inputs = generate_inputs(root, base / "report", base / "calibration.json",
                                 synthetic_master=base / "master.json")
        return ReviewSession(inputs, base / "draft")

    def test_progress_safety_and_atomic_commit(self):
        job = Job("開始")
        # Two consecutive Windows clock reads may be identical. Exercise
        # both the zero-duration sample and a measured interval explicitly.
        with patch("tools.select_review_job.monotonic", return_value=10.0) as clock:
            job.record("解析", 5, 100)
            self.assertNotIn("件/s", job.display()[0])
            clock.return_value = 11.0
            label, locked = job.display()
            self.assertIn("5.0件/s", label)
        self.assertFalse(locked)
        for word in ("解析", "経過", "5/100", "件/s", "残り"):
            self.assertIn(word, label)

        def before():
            job.cancel.set()
            progress("解析", 6, 100)
            self.fail("cancel ignored")

        with self.assertRaises(Cancelled):
            job.execute(before)
        job = Job("保存")

        def during():
            with atomic():
                self.assertTrue(job.display()[1])
                job.cancel.set()
                progress("書込")
            return "committed"

        self.assertEqual(job.execute(during), "committed")

    def test_worker_event_loop_cancel_busy_reset(self):
        from PySide6.QtCore import QTimer
        from time import sleep, monotonic
        main, jobs, results = get_ident(), Jobs(), []

        def cancel():
            results.append((get_ident(), jobs.running))
            try:
                jobs.run("二重起動", lambda: results.append("forbidden"))
            except ValueError:
                results.append("blocked")
            self.app.activeModalWidget().reject()

        def task():
            deadline = monotonic() + 4
            while monotonic() < deadline:
                sleep(.01)
                progress("再照合")
            self.fail("キャンセル未反映")

        QTimer.singleShot(50, cancel)
        with self.assertRaisesRegex(ValueError, "中止"):
            jobs.run("起動", task)
        self.assertEqual(results, [(main, True), "blocked"])
        self.assertFalse(jobs.running)
        self.assertNotEqual(jobs.run("再開", get_ident), main)

    def test_stale_preview_selection_and_state(self):
        s = self.session()
        selection = ["chart_A_nov"]
        p, token = ui.preview_selection(s, selection)
        self.assertEqual(p["eligible"], selection)
        with self.assertRaisesRegex(ValueError, "再確認"):
            ui.commit_selection(s, [], token)
        s.state["position"] += 1
        with self.assertRaisesRegex(ValueError, "再確認"):
            ui.commit_selection(s, selection, token)
        self.assertFalse(s.decisions)

    def test_startup_autosave_and_display_guard(self):
        from PySide6.QtWidgets import QWidget
        s = self.session()
        origin = get_ident()
        threads = []

        def load():
            threads.append(get_ident())
            return s

        def inspect(widget):
            self.assertEqual(get_ident(), origin)
            self.assertEqual(widget.autosave.interval(), 60000)
            state = s.work / STATE_NAME
            before = state.read_bytes()
            with patch.object(widget, "isVisible", return_value=True):
                widget.auto_save()
                self.assertEqual(state.read_bytes(), before)
                s.set_alias("chart_A_nov", "alias")
                widget.jobs.running = True
                widget.auto_save()
                self.assertFalse(widget.save())
                self.assertEqual(state.read_bytes(), before)
                widget.jobs.running = False
                widget.auto_save()
                self.assertFalse(s.dirty())
                saved = state.read_bytes()
                self.assertNotEqual(saved, before)
                widget.auto_save()
                self.assertEqual(state.read_bytes(), saved)
                row = s.rows["chart_A_nov"]
                path = s.inputs.root / row["source"] / "jacket.png"
                payload = path.read_bytes()
                self.assertEqual(ui.image_bytes(s.inputs, row, path.name), payload)
                path.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "jacket.png"):
                    ui.image_bytes(s.inputs, row, path.name)
                path.write_bytes(payload)
                self.assertTrue(s.unverified)
                widget.auto_save()
                self.assertIn("未検証", widget.status.text())
                self.assertTrue(s.state["unverified"])
                widget.verify()
                self.assertFalse(s.unverified)
                self.assertTrue(s.dirty())
            widget.deleteLater()

        with patch.object(QWidget, "show", inspect), patch.object(self.app, "exec", return_value=0):
            self.assertEqual(ui.run_ui(loader=load), 0)
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], origin)
