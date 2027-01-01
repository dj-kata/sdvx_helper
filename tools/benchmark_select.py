"""Compare complete read_from_select calls on synthetic frames, without UI or writes to the master."""

import bz2
import json
import os
import pickle
from hashlib import sha256
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from PIL import Image

from src.define import RECT_SELECT_EXH
from src.screen_reader import ScreenReader
from src.select_addon import catalog
from src.select_ahash16 import ALGORITHM
from src.songinfo import SongDatabase


def benchmark():
    payload = (Path(__file__).resolve().parents[1] / "resources/musiclistv3.sdvxh").read_bytes()
    charts = catalog(pickle.loads(bz2.decompress(payload))["titles"])
    normal = {
        key: sha256(key.encode()).hexdigest()
        for key in charts
        if charts[key]["slot"] == "exh"
    }
    data = {
        "master": sha256(payload).hexdigest(),
        "version": "1",
        "algorithm": ALGORITHM,
        "screen": "select",
        "normal": normal,
        "exceptions": {},
    }
    frames = []
    for i in range(10):
        frame = Image.new("RGB", (1080, 1920))
        frame.paste("white", RECT_SELECT_EXH)
        frame.paste("white", (137, 261, 210 + i * 18, 401))
        frames.append(frame)
    with TemporaryDirectory() as folder, patch.dict(os.environ, SDVXH_SELECT_LOG="0"):
        path = Path(folder) / "synthetic.json"
        path.write_text(json.dumps(data))
        os.environ["SDVXH_SELECT_ADDON"] = str(path)
        readers = {}
        for mode in ("legacy", "shadow"):
            os.environ["SDVXH_SELECT_MODE"] = mode
            readers[mode] = ScreenReader(SongDatabase())
        samples = {mode: [] for mode in readers}
        for i in range(110):
            results = []
            for mode in list(readers) if i % 2 else list(reversed(readers)):
                reader = readers[mode]
                reader._img = frames[i % len(frames)]
                start = perf_counter_ns()
                result = reader.read_from_select()
                elapsed = perf_counter_ns() - start
                if i >= 10:
                    samples[mode].append(elapsed / 1e6)
                results.append(result)
            if not results[0] or results[0] != results[1]:
                raise RuntimeError("external result mismatch")
            index = readers["shadow"]._song_db._snapshot.shadow
            if (
                not index
                or index.last_error
                or index.last["shadow"]["count"] != len(normal)
            ):
                raise RuntimeError("comparison unavailable")
        print("EXH", len(normal))
        for mode, values in samples.items():
            print(
                mode,
                len(values),
                "median ms",
                median(values),
                "p95 ms",
                quantiles(values, n=100, method="inclusive")[94],
            )


if __name__ == "__main__":
    benchmark()
