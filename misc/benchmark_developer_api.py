"""Linux/Windows synthetic loopback benchmark; not game or OBS measurements."""
import argparse
import ast
import asyncio
from contextlib import AsyncExitStack, chdir
import json
import logging
import shutil
from math import ceil
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, time_ns
import traceback
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BASE = "ac55999f91e4934e12b5257507058334694dbcaf"
logger = logging.getLogger(__name__)


def metrics(values):
    if not values:
        return None
    seq = sorted(values)
    return dict(median=round(median(seq), 4), p95=round(seq[ceil(len(seq)*.95)-1], 4),
                p99=round(seq[ceil(len(seq)*.99)-1], 4), max=round(seq[-1], 4))


def methods(source, mode):
    tree = ast.parse(source)
    names = {"main_loop", "_read_developer_play"}
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    scope = dict(globals(), detect_mode=mode)
    mod = ast.Module([node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names], [])
    exec(compile(mod, "sdvx_helper.pyw", "exec"), scope)
    return scope


async def run(label, n, hooks, mode, reader, frames, subscribers, enabled, capture, display):
    from websockets.asyncio.client import connect
    from src.developer_api_state import DeveloperApiState
    from src import developer_api_transport as transport

    class MeasuredReader:
        calls = 0

        def read(self, frame):
            self.calls += 1
            return reader.read(frame)

    measured = MeasuredReader()
    encodes, sent, durations, latency = [], {}, [], []
    actual_encode = transport._encode

    def encode(envelope):
        if envelope["type"] == "play":
            encodes.append(envelope["sequence"])
        return actual_encode(envelope)

    def timer(t1):
        return (perf_counter_ns() - t1) / 1e6

    from src.obs_websocket_manager import OBSWebSocketManager
    from src.spout_capture import SpoutCapture

    manager = NS(is_capture_ready=lambda: True, is_spout_capture=lambda: capture == "spout",
                 is_direct_capture=lambda: capture == "direct", screen=None,
                 direct_capture=NS(read_frame=lambda: manager.input_image),
                 config=NS(monitor_source_name="synthetic", screenshot_width=None, screenshot_height=None),
                 save_screenshot_dst=lambda source, dst: bool(shutil.copyfile("sample.png", dst)))
    if capture == "spout":
        import numpy as np
        manager.spout_capture = SpoutCapture()
    manager.screenshot = lambda **kwargs: OBSWebSocketManager.screenshot(manager, **kwargs)
    win = NS(current_mode=mode.play, _result_registered=False, obs_manager=manager)
    win.screen_reader = NS(update_screen=lambda image: setattr(win.screen_reader, "corrected_screen", image),
                           get_orientation=lambda: 0, detect_screen=lambda: mode.play)
    win._developer_play_reader = measured
    if "_read_developer_play" in hooks:
        win._read_developer_play = lambda *args: hooks["_read_developer_play"](win, *args)
    producer = hooks["main_loop"]
    server = transport.DeveloperApiServer(0) if enabled else None
    tasks = []
    if server:
        win._developer_api_state = state = DeveloperApiState(server)
        server.start(state.initial())

    async def consume(peer):
        count = 0
        while count < n:
            msg = json.loads(await peer.recv())
            d = msg["data"]
            if not d["valid"]:
                continue
            expected = 6100000 + count
            if d["score"] != expected or d["ex_score"] != 3000 + count:
                raise AssertionError((label, expected, d))
            latency.append(timer(sent[d["score"]]))
            count += 1
        return count

    try:
        with patch.object(transport, "_encode", encode):
            async with AsyncExitStack() as stack, asyncio.timeout(n*.1 + 15):
                if server:
                    while not server.bound_port:
                        if server.start_error:
                            raise RuntimeError(server.start_error)
                        await asyncio.sleep(.01)
                    url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics="
                    if label == "result-only":
                        peer = await stack.enter_async_context(connect(url+"result", proxy=None))
                        await peer.recv()
                    for _ in range(subscribers):
                        peer = await stack.enter_async_context(connect(url+"play", proxy=None))
                        await peer.recv()
                        tasks.append(asyncio.create_task(consume(peer)))
                next_tick = asyncio.get_running_loop().time()
                for i, frame in enumerate(frames):
                    await asyncio.sleep(max(0, next_tick - asyncio.get_running_loop().time()))
                    next_tick += .1
                    if capture == "spout":
                        spout = manager.spout_capture
                        array = np.asarray(frame)
                        with spout._lock:
                            spout._generation = 1
                            spout._sequence += 1
                            spout._latest_frame = array
                            spout._sample_at = monotonic()
                    elif capture == "obs":
                        frame.save("sample.png")
                    else:
                        manager.input_image = frame
                    start = sent[6100000+i] = perf_counter_ns()
                    producer(win)
                    durations.append(timer(start))
                    await asyncio.sleep(0)
                counts = await asyncio.gather(*tasks)
                assert measured.calls == n * bool(subscribers)
                assert len(set(encodes)) == len(encodes), "a frame was encoded more than once"
                return dict(condition=label, capture=capture, display=display, frames=n, main_ms=metrics(durations),
                            above_100ms=sum(duration>100 for duration in durations),
                            score_reader_calls=measured.calls, play_json=len(encodes),
                            delivered=sum(counts), receive_ms=metrics(latency))
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if server:
            assert await asyncio.to_thread(server.stop, 3)


async def main(n, capture, display):
    from misc.test_play_score_reader import synthetic_calibration, synthetic_frame
    from src.classes import detect_mode
    from src.play_score_reader import PlayScoreReader
    old = subprocess.check_output(["git", "-C", str(ROOT), "show", f"{BASE}:sdvx_helper.pyw"], text=True)
    baseline = methods(old, detect_mode)
    actual = methods((ROOT/"sdvx_helper.pyw").read_text(), detect_mode)
    calibration = synthetic_calibration()
    frames = [synthetic_frame(calibration, display, str(6100000+i), str(3000+i)) for i in range(n)]
    reader = PlayScoreReader(calibration)
    for label, subs, enabled in (("baseline",0,False), ("off",0,False), ("on-0",0,True),
                                 ("result-only",0,True), ("play-1",1,True), ("play-5",5,True)):
        print(json.dumps(await run(label, n, baseline if label=="baseline" else actual,
                                   detect_mode, reader, frames, subs, enabled, capture, display)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=30, choices=range(2, 121), metavar="2..120")
    parser.add_argument("--capture", choices=("direct", "obs", "spout"), default="direct",
                        help="production screenshot path with simulated source")
    parser.add_argument("--display", choices=("score", "ex_score"), default="score")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    with TemporaryDirectory(prefix="sdvx-api-bench-") as folder, chdir(folder):
        asyncio.run(main(args.samples, args.capture, args.display))
