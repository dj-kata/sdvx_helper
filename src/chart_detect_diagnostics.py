"""Bounded, opt-in evidence of one chart decision, without jackets or title pixels."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)
MAX_DECISIONS = 16


class ChartDetectDiagnostics:
    @classmethod
    def from_environment(cls):
        path = os.environ.get("SDVX_PLAY_SCORE_DIAGNOSTICS")
        return cls(Path(path)) if path else None

    def __init__(self, path: Path):
        self.path = path
        self.count = 0
        self.failed = False

    @property
    def enabled(self) -> bool:
        return not self.failed and self.count < MAX_DECISIONS

    def record(self, evidence: dict, images: dict | None) -> None:
        if not self.enabled:
            return
        try:
            destination = self.path / "chart-detect"
            if self.count == 0:
                # Refuse pre-existing destinations, even across app restarts.
                destination.mkdir(parents=True, exist_ok=False)
            self.count += 1
            stems = {}
            for field in ("diff_img", "lv_img"):
                crop = (images or {}).get(field)
                if crop is not None:
                    name = f"{self.count:02d}-{field}.png"
                    with (destination / name).open("xb") as handle:
                        crop.save(handle, format="PNG")
                    stems[field] = name
            line = dict(evidence, images=stems)
            with (destination / "decisions.jsonl").open("x" if self.count == 1 else "a",
                                                          encoding="utf-8") as handle:
                handle.write(json.dumps(line, ensure_ascii=False, allow_nan=False) + "\n")
        except Exception:
            # A disk/diagnostic failure must not affect recognition.
            self.failed = True
            log.warning("Chart decision diagnostics unavailable", exc_info=True)
