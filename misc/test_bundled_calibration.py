"""Exercise the real loader and loopback wire using synthetic profile-shaped pixels."""
import asyncio
from contextlib import chdir
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from websockets.asyncio.client import connect

from misc.test_play_score_reader import _bits_tile
from src import play_calibration_resource as resource
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer
from src.play_score_reader import FRAME_SIZE

ROOT = Path(__file__).resolve().parents[1]
KEY = "SDVX_PLAY_SCORE_CALIBRATION"


def frame(calibration, mode):
    image = Image.new("L", FRAME_SIZE)
    layout = getattr(calibration, mode)
    rect = layout.marker.rect
    marker = _bits_tile(layout.marker.reference).point(lambda p: 255 if p else 190)
    image.paste(marker.resize((rect.w, rect.h), Image.Resampling.NEAREST), (rect.x, rect.y))
    for field, values in ((layout.score, "01234567"), (layout.ex_score, "00000")):
        if field is not None:
            digits = iter(values)
            for group in field.groups:
                for rect in group.rects:
                    bits = group.references[int(next(digits))]
                    image.paste(_bits_tile(bits).resize((rect.w, rect.h), Image.Resampling.NEAREST),
                                (rect.x, rect.y))
    return image


class BundledLoaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.window = runpy.run_path(str(ROOT / "sdvx_helper.pyw"), run_name="bundled_test")["MainWindow"]

    def test_source_default_unset_empty_whitespace_and_unrelated_cwd(self):
        with TemporaryDirectory() as folder, chdir(folder), patch.dict(os.environ):
            for override in (None, "", " \t "):
                with self.subTest(override=override):
                    if override is None:
                        os.environ.pop(KEY, None)
                    else:
                        os.environ[KEY] = override
                    reader = self.window._configured_play_reader()
                    self.assertEqual(reader.calibration.sha256, resource.BUNDLED_PROFILE_SHA256)

    def test_frozen_resolves_only_exe_directory(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {KEY: ""}):
            root = Path(folder)
            installed = root / "配布 版"
            installed.mkdir()
            directory = root / "work dir"
            directory.mkdir()
            exe = installed / "sdvx_helper.exe"
            exact = installed / resource.BUNDLED_PROFILE_NAME
            shutil.copyfile(resource.SOURCE_PROFILE_PATH, exact)
            # The CWD profile must never be considered.
            (directory / resource.BUNDLED_PROFILE_NAME).write_text("{}")
            with chdir(directory), patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(exe)):
                self.assertEqual(self.window._configured_play_reader().calibration.sha256,
                                 resource.BUNDLED_PROFILE_SHA256)
                exact.unlink()
                self.assertIsNone(self.window._configured_play_reader())
                exact.write_text("{}")
                self.assertIsNone(self.window._configured_play_reader())
                # Valid JSON with different bytes is not the evaluated standard.
                exact.write_bytes(resource.SOURCE_PROFILE_PATH.read_bytes() + b"\n")
                self.assertIsNone(self.window._configured_play_reader())

    def test_explicit_override_precedence_and_no_fallback(self):
        r9 = resource.SOURCE_PROFILE_PATH.with_name("s2b-r9.json")
        with patch.dict(os.environ, {KEY: str(r9)}):
            reader = self.window._configured_play_reader()
            self.assertNotEqual(reader.calibration.sha256, resource.BUNDLED_PROFILE_SHA256)
            self.assertFalse(reader.calibration.score.score.groups[1].alternate_eights)
        with TemporaryDirectory() as folder, patch.dict(os.environ):
            path = Path(folder) / "explicit profile.json"
            os.environ[KEY] = str(path)
            self.assertIsNone(self.window._configured_play_reader())
            path.write_text("{}")
            self.assertIsNone(self.window._configured_play_reader())
            shutil.copyfile(resource.SOURCE_PROFILE_PATH, path)
            self.assertEqual(self.window._configured_play_reader().calibration.sha256,
                             resource.BUNDLED_PROFILE_SHA256)
            with patch("src.play_score_reader.PlayScoreCalibration.from_json",
                       side_effect=PermissionError("fixture")) as load:
                self.assertIsNone(self.window._configured_play_reader())
                load.assert_called_once()

    def test_missing_bundled_source_has_no_implicit_external_fallback(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {KEY: ""}), patch.object(
            resource, "SOURCE_PROFILE_PATH", Path(folder) / "missing.json"
        ):
            self.assertIsNone(self.window._configured_play_reader())


class BundledWireTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.window = runpy.run_path(str(ROOT / "sdvx_helper.pyw"), run_name="bundled_wire_test")["MainWindow"]

    async def test_same_input_standard_and_override_wire_and_gating(self):
        def values(event):
            data = event["data"]
            return tuple(data[k] for k in ("score_display", "score", "ex_score", "score_valid", "ex_score_valid"))
        async def read(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 3))
        runs = []
        for override in ("", str(resource.SOURCE_PROFILE_PATH)):
            with patch.dict(os.environ, {KEY: override}):
                reader = self.window._configured_play_reader()
            self.assertEqual(reader.calibration.sha256, resource.BUNDLED_PROFILE_SHA256)
            raw_and_wire = []
            for mode, expected in (("score", ("score", 1234567, 0, True, True)),
                                   ("ex_score", ("ex_score", None, 0, False, True))):
                image = frame(reader.calibration, mode)
                raw = reader.read(image)
                server = DeveloperApiServer(0)
                state = DeveloperApiState(server)
                server.start(state.initial())
                tracked = Mock(wraps=reader)
                window = NS(_developer_play_reader=tracked, screen_reader=NS(
                    corrected_screen=image, get_orientation=lambda: True
                ))
                hook = self.window._read_developer_play
                try:
                    async with asyncio.timeout(5):
                        while server.bound_port is None:
                            await asyncio.sleep(.01)
                    url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics="
                    def tick():
                        now = monotonic()
                        state.frame(True, now=now, sampled_at=now)
                        state.transition("play", now=now)
                        return now
                    # No subscribers and result-only are not score OCR demand.
                    hook(window, state, True, tick())
                    async with connect(url+"result", proxy=None) as result_only:
                        await read(result_only)
                        hook(window, state, True, tick())
                        tracked.read.assert_not_called()
                        async with connect(url+"play", proxy=None) as first, connect(url+"play", proxy=None) as second:
                            await read(first)
                            await read(second)
                            hook(window, state, False, tick())
                            tracked.read.assert_not_called()
                            hook(window, state, True, tick())
                            tracked.read.assert_called_once_with(image)
                            got = values(await read(first))
                            self.assertEqual(got, expected)
                            self.assertEqual(values(await read(second)), got)
                            # Dark frame invalidates both values; no old score survives.
                            window.screen_reader.corrected_screen = Image.new("L", FRAME_SIZE)
                            hook(window, state, True, tick())
                            dark = values(await read(first))
                            self.assertEqual(dark, (None, None, None, False, False))
                            self.assertEqual(values(await read(second)), dark)
                            raw_and_wire.append((raw, got, dark))
                finally:
                    self.assertTrue(await asyncio.to_thread(server.stop, 3))
            runs.append(raw_and_wire)
        self.assertEqual(runs[0], runs[1])
