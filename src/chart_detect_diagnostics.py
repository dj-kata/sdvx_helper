"""Bounded, opt-in evidence of one chart decision, without jackets or title pixels."""
from __future__ import annotations

import json
import logging
import os
from time import time_ns
from pathlib import Path

log = logging.getLogger(__name__)
MAX_DECISIONS = 32
MAX_RESULT_FRAMES = 24
MAX_TERMINAL_FRAMES = 64
TERMINAL_INTERVAL = 0.35
TERMINAL_LATE_INTERVAL = 1.75
# At most 16 frames per departure: rolling before, initial leave, five
# intermediate transitions, eight periodic samples, and actual result.
# Keep temporal coverage while reserving space for subsequent plays/retries.
MAX_TERMINAL_PERIODIC = 8
MAX_TERMINAL_MODE_CHANGES = 5
TERMINAL_WINDOW = 15.0  # diagnostic-only; API correlation remains 10 seconds


class ChartDetectDiagnostics:
    @classmethod
    def from_environment(cls):
        path = os.environ.get("SDVX_CAPTURE_DIAGNOSTICS")
        if path:
            return cls(Path(path), extended=True)
        path = os.environ.get("SDVX_PLAY_SCORE_DIAGNOSTICS")
        return cls(Path(path)) if path else None

    def __init__(self, path: Path, *, extended=False):
        self.path = path
        self.count = 0
        self.result_count = 0
        self.terminal_count = 0
        self._terminal_at = None
        self._terminal_last_sample = None
        self._terminal_last_token = None
        self._terminal_before = None
        self._terminal_episode = 0
        self._terminal_periodic = 0
        self._terminal_mode_changes = 0
        self.failed = False
        self.extended = extended

    @staticmethod
    def capture_context(manager, reader):
        spout = manager.is_spout_capture()
        return dict(
            capture_method="spout" if spout else "direct_window" if manager.is_direct_capture() else "obs_websocket",
            frame_token=manager.capture_sample if spout else None,
            sampled_at=manager.capture_sample_at if spout else None,
            normalization=getattr(reader, "normalization_evidence", None),
        )

    @property
    def result_enabled(self) -> bool:
        return self.extended and not self.failed and self.result_count < MAX_RESULT_FRAMES

    @property
    def enabled(self) -> bool:
        return not self.failed and self.count < MAX_DECISIONS

    @property
    def terminal_enabled(self) -> bool:
        return self.extended and not self.failed and self.terminal_count < MAX_TERMINAL_FRAMES

    def observe_terminal(self, manager, reader, old_mode, new_mode, now):
        """Keep a rolling pre-departure crop, then sample the original result wait."""
        if not self.terminal_enabled:
            return
        if new_mode in ("select", "detect"):
            self._terminal_at = self._terminal_last_sample = self._terminal_last_token = None
            self._terminal_before = None
            return
        context = self.capture_context(manager, reader)
        token = context["frame_token"]
        if token is not None and token == self._terminal_last_token:
            return
        self._terminal_last_token = token
        entered = self._terminal_at is None and old_mode == "play" and new_mode != "play"
        if entered:
            self._terminal_at = now
            self._terminal_episode += 1
            self._terminal_periodic = self._terminal_mode_changes = 0
            if self._terminal_before is not None:
                before, crops = self._terminal_before
                self._write_terminal(dict(before, episode=self._terminal_episode), crops)
            self._terminal_before = None
        if self._terminal_at is not None and now - self._terminal_at > TERMINAL_WINDOW:
            self._terminal_at = None
            self._terminal_before = None
        if self._terminal_at is None and new_mode != "play":
            return
        mode_changed = old_mode != new_mode
        result = new_mode in ("result", "result_exscore")
        if not entered and not result:
            if mode_changed and self._terminal_at is not None:
                if self._terminal_mode_changes >= MAX_TERMINAL_MODE_CHANGES:
                    return
                self._terminal_mode_changes += 1
            elif not mode_changed:
                interval = TERMINAL_INTERVAL
                if self._terminal_at is not None:
                    if self._terminal_periodic >= MAX_TERMINAL_PERIODIC:
                        return
                    if self._terminal_periodic >= 2:
                        interval = TERMINAL_LATE_INTERVAL
                if self._terminal_last_sample is not None and now - self._terminal_last_sample < interval:
                    return
                if self._terminal_at is not None:
                    self._terminal_periodic += 1
        self._terminal_last_sample = now
        metrics, crops = reader.terminal_diagnostic_regions()
        evidence = dict(context, **metrics, old_mode=old_mode, new_mode=new_mode,
                        monotonic=now, recorded_at_ms=time_ns() // 1_000_000,
                        departure_elapsed_ms=(round((now - self._terminal_at) * 1000)
                                              if self._terminal_at is not None else None),
                        phase="terminal_wait" if self._terminal_at is not None else "before_departure")
        if self._terminal_at is None:
            self._terminal_before = (evidence, crops)
        else:
            self._write_terminal(dict(evidence, episode=self._terminal_episode), crops)
            if result:
                self._terminal_at = None

    def _write_terminal(self, evidence, crops):
        if self.terminal_enabled:
            self.terminal_count += 1
            self._record("terminal-detect", "frames.jsonl", self.terminal_count,
                         evidence, crops, ("play0", "play1", "lane"))

    def record(self, evidence: dict, images: dict | None) -> None:
        if not self.enabled:
            return
        self.count += 1
        self._record("chart-detect", "decisions.jsonl", self.count, evidence, images,
                     ("diff_img", "lv_img", "detect_marker") if self.extended else ("diff_img", "lv_img"))

    def record_result(self, evidence, reader) -> None:
        if not self.result_enabled:
            return
        metrics, crops = reader.capture_diagnostic_regions(result=True)
        self.result_count += 1
        self._record("result-detect", "frames.jsonl", self.result_count, dict(evidence, **metrics),
                     crops, ("val0", "val1", "score_mode", "heading", "footer"))

    def _record(self, folder, filename, count, evidence, images, fields):
        try:
            destination = self.path / folder
            if count == 1:
                # Refuse pre-existing destinations, even across app restarts.
                destination.mkdir(parents=True, exist_ok=False)
            stems = {}
            for field in fields:
                crop = (images or {}).get(field)
                if crop is not None:
                    name = f"{count:02d}-{field}.png"
                    with (destination / name).open("xb") as handle:
                        crop.save(handle, format="PNG")
                    stems[field] = name
            line = dict(evidence, images=stems)
            with (destination / filename).open("x" if count == 1 else "a",
                                               encoding="utf-8") as handle:
                handle.write(json.dumps(line, ensure_ascii=False, allow_nan=False) + "\n")
        except Exception:
            # A disk/diagnostic failure must not affect recognition.
            self.failed = True
            log.warning("Capture diagnostics unavailable", exc_info=True)
