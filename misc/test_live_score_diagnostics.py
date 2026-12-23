"""Diagnostic outputs are optional, private and derived from the exact OCR frame."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from PIL import Image
from websockets.asyncio.client import connect

from misc.test_sdvx_developer_api_state import tick
from misc import test_sdvx_s2b_calibration as calibration_tests
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer
from src.live_score_diagnostics import LiveScoreDiagnostics
from src.play_score_reader import HUD_ORIGIN, HUD_SIZE, PlayScoreReader
from src.screen_layout import Rect


def setup_profile():
    fixture = calibration_tests.FixedDigitTests()
    fixture.setUp()

    def shift(rect):
        return Rect(rect.x + HUD_ORIGIN[0], rect.y + HUD_ORIGIN[1], rect.w, rect.h)

    def shifted(field):
        return replace(field, groups=tuple(replace(group, rects=tuple(map(shift, group.rects)))
                                           for group in field.groups)) if field else None

    def layout(mode):
        return replace(mode, marker=replace(mode.marker, rect=shift(mode.marker.rect)),
                       score=shifted(mode.score), ex_score=shifted(mode.ex_score))

    fixture.calibration = replace(fixture.calibration, score=layout(fixture.calibration.score),
                                  ex_score=layout(fixture.calibration.ex_score), sha256="test-profile")
    return fixture, PlayScoreReader(fixture.calibration)


class LocalFilesTests(unittest.TestCase):
    def test_ex_gap_keeps_only_digits_and_links_context(self):
        fixture, reader = setup_profile()
        with TemporaryDirectory() as root:
            recorder = LiveScoreDiagnostics(root, fixture.calibration)
            for i, value in enumerate(("00000", "00179", "001 2", "00190"), 1):
                image = fixture.frame("ex_score", ex=value).convert("RGB")
                raw = reader.read(image)
                recorder.capture(image, raw, dict(after=("ex_score", (None, raw.ex_score)), play_id="p"),
                                 token=None, observed_ms=i, sampled_at=i, read_finished_at=i,
                                 normalization={"rotation_degrees": 0})
            recorder.close()
            records = list(map(json.loads, (Path(root) / "live-score.jsonl").read_text().splitlines()))
            rows = [r for r in records if r["kind"] == "frame"]
            self.assertEqual([r["raw"]["ex_score"] for r in rows], [0, 179, None, 190])
            self.assertTrue(all(r["raw"]["score"] is None for r in rows))
            images = [r for r in records if r["kind"] == "hud"]
            self.assertEqual([r["reason"] for r in images], ["control", "before", "missing", "after"])
            self.assertEqual([r["frame"] for r in images], [1, 2, 3, 4])
            for item in images:
                with Image.open(Path(root) / item["file"]) as crop:
                    self.assertLess(crop.width, HUD_SIZE[0])
                    self.assertLess(crop.height, HUD_SIZE[1])
            self.assertEqual(rows[2]["normalization"]["rotation_degrees"], 0)
            self.assertEqual([d["index"] for d in rows[2]["ex_digits"]], list(range(5)))
            self.assertEqual(len(rows[2]["ex_digits"][3]["top"]), 2)
            self.assertEqual(rows[1]["ex_digits"][3]["top"][0]["digit"], 7)

    def test_all_low_digits_distinguish_6_and_8_and_save_bounded_lossless_regions(self):
        fixture, reader = setup_profile()
        with TemporaryDirectory() as root:
            recorder = LiveScoreDiagnostics(root, fixture.calibration)
            frames = []
            for index, score in enumerate(("01236666", "01238 88", "01238888"), 1):
                frame = fixture.frame(score=score, ex="00200").convert("RGB")
                frames.append(frame)
                raw = reader.read(frame)
                recorder.capture(frame, raw, dict(after=("score", (raw.score, raw.ex_score)),
                                                  play_id="p"), token=(1, index), observed_ms=index,
                                 sampled_at=float(index), read_finished_at=float(index))
            recorder.close()
            with self.assertRaises(FileExistsError):
                LiveScoreDiagnostics(root, fixture.calibration)
            output = list(map(json.loads, (Path(root) / "live-score.jsonl").read_text().splitlines()))
            rows = [r for r in output if r["kind"] == "frame"]
            self.assertEqual(len(rows), 3)
            self.assertEqual([r["raw"]["score"] for r in rows], [1236666, None, 1238888])
            issue, = rows[1]["raw"]["digit_issues"]
            self.assertEqual((issue["index"], issue["reason"]), (5, "dim-zero-no-match"))
            for row, digit in ((rows[0], 6), (rows[2], 8)):
                self.assertEqual([r["index"] for r in row["lower_digits"]], [4, 5, 6, 7])
                self.assertTrue(all(r["top"][0] == dict(digit=digit, distance=0)
                                    and r["luminance_max"] == 255 for r in row["lower_digits"]))
            paths = [r for r in output if r["kind"] == "hud"]
            self.assertEqual([r["reason"] for r in paths], ["control", "missing", "after"])
            x, y = HUD_ORIGIN
            w, h = HUD_SIZE
            for row in paths:
                with Image.open(Path(root) / row["file"]) as image:
                    self.assertEqual(image.size, HUD_SIZE)
                    self.assertEqual(image.tobytes(), frames[row["frame"]-1].crop((x, y, x+w, y+h)).tobytes())
            self.assertEqual(output[-1]["queued_drops"], 0)


class DiagnosticWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_raw_accepted_guard_omission_and_snapshot_can_be_joined(self):
        fixture, reader = setup_profile()
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        async def received(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 2))

        with TemporaryDirectory() as root:
            recorder = LiveScoreDiagnostics(root, fixture.calibration)
            try:
                async with asyncio.timeout(5):
                    while not server.bound_port:
                        await asyncio.sleep(.01)
                    tick(state, "play", monotonic())
                    url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play"
                    async with connect(url, proxy=None) as peer:
                        await received(peer)
                        gen = server.play_generation()

                        def observe(text, n):
                            image = fixture.frame(score=text, ex="00200")
                            raw = reader.read(image)
                            opts = {}
                            t = monotonic()
                            state.observe_live(raw, 1000+n, gen, diagnostic=opts, now=t, sampled_at=t)
                            recorder.capture(image, raw, opts, token=(1, n), observed_ms=1000+n,
                                             sampled_at=t, read_finished_at=t)
                            return opts["event"]

                        first = observe("01236666", 1)
                        wire = await received(peer)
                        self.assertEqual(first["sequence"], wire["sequence"])
                        self.assertEqual(first["session_id"], wire["session_id"])
                        observe("01236666", 2)  # snapshot-only refresh
                        jump = observe("09876666", 3)
                        wire = await received(peer)
                        self.assertEqual(jump["sequence"], wire["sequence"])
                        self.assertIsNone(wire["data"]["score"])
            finally:
                recorder.close()
                self.assertTrue(await asyncio.to_thread(server.stop, 3))

            rows = [r for r in map(json.loads, (Path(root) / "live-score.jsonl").read_text().splitlines())
                    if r["kind"] == "frame"]
            self.assertEqual([r["snapshot_only"] for r in rows], [False, True, False])
            self.assertNotIn("music", rows[2]["event"]["data"])
            self.assertEqual((rows[2]["raw"]["score"], rows[2]["guard_after"][1]),
                             (9876666, [None, 200]))
            self.assertEqual(rows[2]["event"]["sequence"], wire["sequence"])
            self.assertEqual(rows[2]["calibration_sha256"], fixture.calibration.sha256)
