"""Offline tests of the owner-facing record, including the live packaging path."""
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import pack_archive, pack_collector as pack, demo_select_propose as demo
from tools.pack_simulation import _Sender


class Diagnostics(unittest.TestCase):
    def test_fixed_fields_and_utf8_bom(self):
        for field in ("lamp", "level2"):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                monitor = pack.Monitor("a"*40)
                monitor.begin("RIGHT", 1)
                monitor.observe(1.1, False)
                monitor.observe(1.2, False)
                monitor.observe(1.3, True)
                monitor.stage = "pre_input"
                monitor.stop_at = 1.6
                monitor.reason = monitor.failure(pack.Halt("selection changed before input"))
                monitor.log(f"[DIAG] slot_base=1 before=2 after=2 field={field} jacket_distance=3")
                monitor.log("[DIAG] slot_base=1 before=1 after=2 field=PERSONAL jacket_distance=4")
                monitor.log("C:/Users/PERSONAL/anything")
                monitor.write(Path(tmp))
                raw = (Path(tmp)/"diagnostics.txt").read_bytes()
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
                data = raw.decode("utf-8-sig")
                self.assertNotIn("PERSONAL", data)
                for item in ("ui_failures: 2", "ui_max_consecutive_ms: 200", "ui_recoveries: 1",
                             "elapsed_ms: 600", "key: RIGHT", "reason: selection", "stage: pre_input",
                             f"field: {field}", "jacket_distance: 3"):
                    self.assertIn(item, data)

    def test_loss_and_stop_codes(self):
        for key, expected in (("DOWN", "down_ui"), ("LEFT", "slot_ui")):
            m = pack.Monitor()
            m.begin(key, 1)
            m.stop_at = 2
            self.assertEqual(m.failure(pack.Halt("timeout: start")), "fresh")
            m.observe(1.99, False)
            self.assertEqual(m.failure(pack.Halt("timeout: transition")), expected)
            self.assertEqual(m.failure(pack.Halt("Spout disconnected or unavailable")), "disconnect")
            self.assertEqual(m.failure(pack.Halt("F9 stop")), "f9")
            self.assertEqual(m.failure(pack.Halt("game lost focus")), "focus")
            m.boundary(1.99, 990, True)
            self.assertEqual(m.failure(pack.Halt("timeout: DOWN")), "boundary_uncertain")

    def test_live_quarantine_and_archive_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail), TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out:
                root = Path(tmp)
                demo.calibration(root)
                cal = pack.cap.load_calibration(root/"calibration.json")
                game = _Sender("mismatch")
                game.exclusive = nullcontext
                game.close = lambda: None
                m = pack.Monitor("a"*40)
                collect = pack.collect

                def virtual(*args, **kwargs):
                    return collect(*args, clock=lambda: game.now, sleep=game.sleep, **kwargs)

                with patch.object(pack, "PackWin", return_value=game), \
                        patch.object(pack.all_mode, "SpoutSource", return_value=game), \
                        patch.object(pack, "collect", virtual), \
                        (patch.object(pack_archive, "build", side_effect=OSError("PERSONAL"))
                         if fail else nullcontext()):
                    self.assertEqual(pack.live(root, cal, m.commit, m), 1)
                m.write(root)
                data = (root/"diagnostics.txt").read_text(encoding="utf-8-sig")
                self.assertNotIn("PERSONAL", data + out.getvalue())
                self.assertNotIn(str(root), data)
                for item in ("reason: mismatch", "excluded_song: 2", "excluded_charts: 2",
                             "saved_charts: 6", "key: LEFT", "keys: 6", "resolution: (1080, 1920)"):
                    self.assertIn(item, data)
                self.assertEqual(len(list((root/"originals").glob("chart_*"))), 6)
                if fail:
                    self.assertIn("zip_error: zip_failed", data)
                else:
                    self.assertIn("included_charts: 4", data)
                    self.assertIn("verification: ok", data)
                    path, = root.glob("partial-*.zip")
                    self.assertNotIn(b"diagnostics.txt", path.read_bytes())
                    self.assertEqual(pack_archive.verify(path)["songs"], 1)
