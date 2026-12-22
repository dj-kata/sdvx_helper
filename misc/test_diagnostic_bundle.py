"""Exercise the Windows validation packager with synthetic evidence only."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

from misc.test_live_score_diagnostics import setup_profile
from misc.test_portrait_bounds import client, fade
from src.chart_detect_diagnostics import ChartDetectDiagnostics
from src.classes import screen_orientation
from src.live_score_diagnostics import LiveScoreDiagnostics
from src.screen_reader import ScreenReader


class BundleTests(unittest.TestCase):
    def test_private_capture(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "diagnostics"
            fixture, live = setup_profile()
            recorder = LiveScoreDiagnostics(root, fixture.calibration)
            frame = fixture.frame("ex_score", ex="001 2")
            recorder.capture(frame, live.read(frame), {"play_id": "p"}, token=None,
                             observed_ms=1, sampled_at=1, read_finished_at=1)
            recorder.close()
            reader = ScreenReader(Mock(), screen_orientation.top_up)
            reader.update_screen(fade(client(), 21), diagnostics=True)
            ChartDetectDiagnostics(root, extended=True).record_result(
                {"normalization": reader.normalization_evidence}, reader)
            files = {"diagnostics/live-hud/000001.png", "diagnostics/live-score.jsonl",
                     "diagnostics/result-detect/01-footer.png", "diagnostics/result-detect/frames.jsonl"}
            for name in files:
                self.assertTrue((Path(temp) / name).is_file())
            row = json.loads((root / "result-detect/frames.jsonl").read_text())
            self.assertEqual(row["images"]["footer"], "01-footer.png")
            self.assertEqual(row["normalization"]["content_box"][-1], 1080)
            if shutil.which("pwsh"):
                script = Path(__file__).with_name("Save-SdvxDiagnostics.ps1")
                subprocess.run(["pwsh", "-NoProfile", "-File", str(script), "-RunDir", temp],
                               check=True, timeout=45)
                with ZipFile(Path(temp) / "capture-diagnostics.zip") as bundle:
                    self.assertTrue(files.issubset(name.replace(chr(92), "/") for name in bundle.namelist()))
