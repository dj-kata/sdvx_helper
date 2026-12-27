"""Explicit local diagnostic crop archive; no real game or key input."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from io import BytesIO
import json
import unittest

from PIL import Image

from tests import test_select_collection_live_transition as live
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_field_archive import FieldArchive, FieldPollingTrace, STAGES
from tools.select_collection_route import Halt


def observation(shade):
    parts = {k: Image.new("RGB", (b[2]-b[0], b[3]-b[1]), (shade, 0, 0))
             for k, b in cap.BOXES.items()}
    return SimpleNamespace(parts=parts)


class FieldArchiveTests(unittest.TestCase):
    def test_first_only_last_bounded_and_no_io_until_finish(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"local.zip"
            arc = FieldArchive(path)
            src = observation(22)
            one = observation(48)
            two = observation(69)
            arc.note("source", SimpleNamespace(sequence=1, at=1.), src)
            arc.note("first_difference", SimpleNamespace(sequence=2, at=1.1), one)
            arc.note("first_difference", SimpleNamespace(sequence=3, at=1.2), two)
            arc.note("first_rejected", SimpleNamespace(sequence=4, at=1.3),
                     SimpleNamespace(parts=None))
            arc.note("last", SimpleNamespace(sequence=2, at=1.1), one)
            arc.note("last", SimpleNamespace(sequence=3, at=1.2), two)
            arc.note("unexpected", SimpleNamespace(sequence=2, at=1.1), one)
            self.assertFalse(path.exists())
            self.assertTrue(arc.finish())
            with ZipFile(path) as z:
                data = json.loads(z.read("manifest.json"))
                frames = {f["stage"]: f for f in data["frames"]}
                self.assertEqual(set(frames), {"source", "first_difference", "first_rejected", "last"})
                self.assertEqual(frames["first_difference"]["sequence"], 2)
                self.assertEqual(frames["first_difference"]["ms"], 100)
                self.assertEqual(frames["last"]["sequence"], 3)
                self.assertFalse(frames["first_rejected"]["crops"])
                for stage, ref in (("source", src), ("first_difference", one), ("last", two)):
                    for name, expected in ref.parts.items():
                        with Image.open(BytesIO(z.read(f"{stage}/{name}.png"))) as actual:
                            self.assertEqual(actual.tobytes(), expected.tobytes())
                self.assertEqual(len(z.namelist()), 3*len(cap.BOXES)+1)
            old = path.read_bytes()
            with self.assertRaises((OSError, ValueError)):
                arc.finish()
            self.assertEqual(path.read_bytes(), old)

    def test_only_valid_raw_crops_and_no_private_identifiers(self):
        with TemporaryDirectory() as tmp:
            arc = FieldArchive(Path(tmp)/"local.zip")
            ob = observation(30)
            ob.parts["other"] = Image.new("RGB", (10, 10))
            bad = observation(40)
            bad.parts["title"] = Image.new("RGB", (1, 1))
            sample = SimpleNamespace(sequence=8, at=2., generation="private-sender-name")
            arc.note("source", sample, ob)
            arc.note("last", SimpleNamespace(sequence=9, at=2.1), bad)
            arc.finish()
            with ZipFile(arc.path) as z:
                self.assertNotIn("private-sender-name", z.read("manifest.json").decode())
                self.assertNotIn("source/other.png", z.namelist())
                self.assertFalse(any(n.startswith("last/") for n in z.namelist()))
                self.assertEqual(len(z.namelist()), len(cap.BOXES)+1)

    def test_poll_trace_bounded_and_distinguishes_work_and_sleep(self):
        trace = FieldPollingTrace()
        sample = SimpleNamespace(sequence=10, at=1.2, generation="private-sender")
        for _ in range(trace.LIMIT+3):
            trace.note(operation=1, sample=sample, pre_send_at=1.,
                       status="new", poll_start=1.15, poll_end=1.20,
                       wait_start=1.31, requested=-.06, wait_end=1.31,
                       switching=True)
        rows = []
        trace.finish(rows.append)
        result = json.loads(rows[0][12:])
        self.assertEqual(result["after_pre_send_ms"], 200)
        self.assertEqual(result["poll_ms"], 50)
        self.assertEqual(result["before_wait_ms"], 110)
        self.assertEqual(result["requested_wait_ms"], 0)
        self.assertEqual(result["actual_wait_ms"], 0)
        self.assertEqual(json.loads(rows[-1][12:]), {"omitted": 3})
        self.assertNotIn("private-sender", "".join(rows))

    def test_terminal_processing_without_wait_and_bounded_tail(self):
        trace = FieldPollingTrace()
        for seq in range(trace.LIMIT + 2):
            trace.note(operation=7, sample=SimpleNamespace(sequence=seq, at=2.),
                       pre_send_at=1., status="new", poll_start=2., poll_end=2.01,
                       wait_start=2.02, requested=0., wait_end=2.02, switching=True)
        trace.note(operation=7, sample=SimpleNamespace(sequence=1001, at=3.),
                   pre_send_at=1., status="new", poll_start=3., poll_end=3.01,
                   wait_start=None, requested=None, wait_end=None, switching=False,
                   processing_end=3.08, terminal=True)
        rows = []
        trace.finish(rows.append)
        values = [json.loads(row[12:]) for row in rows]
        self.assertEqual(len(values), trace.LIMIT+1)
        self.assertEqual(values[-1], {"omitted": 3})
        terminal = values[-2]
        self.assertEqual((terminal["operation_id"], terminal["sequence"]), (7, 1001))
        self.assertTrue(terminal["terminal"])
        self.assertEqual(terminal["processing_ms"], 70)
        for key in ("before_wait_ms", "requested_wait_ms", "actual_wait_ms"):
            self.assertIsNone(terminal[key])
        self.assertEqual(values[0]["actual_wait_ms"], 0)
        self.assertFalse(values[0]["terminal"])
        self.assertEqual(values[0]["processing_ms"], 10)

    def test_terminal_poll_matches_horizontal_decision_and_normal_completion(self):
        live.Movements.setUpClass()
        original = app.run_auto
        for change, saved in ((None, 2), ("jacket", 1), ("difficulty", 1)):
            with self.subTest(change=change):
                run = live.Movements()
                self.addCleanup(run.doCleanups)
                polls = []
                def wrapper(*args, **kwargs):
                    original_log = kwargs["log"]
                    def log(line):
                        original_log(line)
                        if line.startswith("[MOVE_POLL] "):
                            polls.append(json.loads(line[12:]))
                    kwargs["log"] = log
                    detector = args[1]
                    observe = detector.observe
                    def measured(image):
                        result = observe(image)
                        if args[3].taps:
                            kwargs["sleep"](.003)
                        return result
                    with patch.object(detector, "observe", measured):
                        return original(*args, **kwargs)
                with patch.object(app, "run_auto", wrapper):
                    self.assertEqual(run.drive(change=change)[0], saved)
                terminal = polls[-1]
                self.assertTrue(terminal["terminal"])
                self.assertEqual(terminal["operation_id"], run.end["id"])
                self.assertEqual(terminal["sequence"], run.end["decision_frame"]["sequence"])
                self.assertEqual(terminal["after_pre_send_ms"], run.end["decision_frame"]["ms"])
                self.assertEqual(sum(row["terminal"] for row in polls), 1)
                self.assertIsNone(terminal["actual_wait_ms"])
                self.assertIsNone(terminal["requested_wait_ms"])
                self.assertGreaterEqual(terminal["processing_ms"], 3.)
                self.assertNotIn("mock", json.dumps(polls))

    def test_archive_requires_limited_diagnostic(self):
        with self.assertRaisesRegex(Halt, "single-operation"):
            app.run_auto(None, None, None, None, mode="down", count=2,
                         movement_archive=Path("not-created.zip"))
        with self.assertRaises(SystemExit):
            app.main(["--capture-movement-frames", "--mode", "down", "--simulate"])

    def test_actual_entrypoint_one_operation_and_raw_source(self):
        live.Movements.setUpClass()
        run = live.Movements()
        self.addCleanup(run.doCleanups)
        original = app.run_auto
        path = None
        polls = []

        def wrapper(*args, **kwargs):
            nonlocal path
            path = args[2].catalog.root/"movement-frames.zip"
            kwargs["movement_archive"] = path
            original_log = kwargs["log"]
            def log(line):
                original_log(line)
                if line.startswith("[MOVE_POLL] "):
                    polls.append(json.loads(line[12:]))
            kwargs["log"] = log
            return original(*args, **kwargs)

        with patch.object(app, "run_auto", wrapper):
            self.assertEqual(run.drive([0, 1])[0], 2)
        self.assertIsNotNone(path)
        self.assertTrue(polls)
        self.assertTrue(any(row["switching"] for row in polls))
        waits = [row for row in polls if not row["terminal"]]
        self.assertTrue(waits)
        self.assertTrue(all(row["poll_ms"] >= 0 and row["actual_wait_ms"] >= 0
                            for row in waits))
        self.assertTrue(polls[-1]["terminal"])
        self.assertIsNone(polls[-1]["actual_wait_ms"])
        self.assertEqual(polls[-1]["sequence"], run.end["decision_frame"]["sequence"])
        with ZipFile(path) as z:
            data = json.loads(z.read("manifest.json"))
            frames = data["frames"]
            self.assertLessEqual(len(frames), len(STAGES))
            self.assertIn("source", {f["stage"] for f in frames})
            self.assertIn("first_valid", {f["stage"] for f in frames})
            self.assertIn("last", {f["stage"] for f in frames})
            for name, expected in cap.crops(run.images[0]).items():
                with Image.open(BytesIO(z.read(f"source/{name}.png"))) as actual:
                    self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertTrue(all(n == "manifest.json" or
                                n.split("/")[0] in STAGES
                                and n.split("/")[1].removesuffix(".png") in cap.BOXES
                                for n in z.namelist()))


if __name__ == "__main__":
    unittest.main()
