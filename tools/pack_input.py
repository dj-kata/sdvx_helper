"""Pack-only public settings and bounded, local input diagnostics."""
from dataclasses import dataclass
import re
import stat

from tools import select_collection_capture as cap

NAME = "PackCollector.ini"
TEMPLATE = """; PackCollector 動作設定（ミリ秒）。通常は変更不要です。
; 保存後は再起動してください。長押しによる二重移動に注意。
[Input]
; 押下時間 10～80。反映しない場合だけ 70、80 の順に試す
KeyHoldMs = 50
; 送信前待機 0～500。必要なら 50、100 の順に試す
PreInputDelayMs = 0

[Capture]
; 遷移待ち 1000～5000。タイムアウトしても再送しません
TransitionTimeoutMs = 1500
""".encode("utf-8-sig")
RULES = {("Input", "KeyHoldMs"): (10, 80),
         ("Input", "PreInputDelayMs"): (0, 500),
         ("Capture", "TransitionTimeoutMs"): (1000, 5000)}


@dataclass(frozen=True)
class Settings:
    key_hold_ms: int = 50
    pre_input_delay_ms: int = 0
    transition_timeout_ms: int = 1500
    config_source: str = "default"


def load(home):
    path = home / NAME
    try:
        info = path.lstat()
    except FileNotFoundError:
        return Settings()
    if (not stat.S_ISREG(info.st_mode) or info.st_size > 16384
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError
    values = {}
    sections = set()
    section = None
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line in ("[Input]", "[Capture]") and line not in sections:
            sections.add(line)
            section = line[1:-1]
            continue
        name, _, value = line.partition("=")
        pair = section, name.strip()
        value = value.strip()
        if (pair not in RULES or pair in values or not re.fullmatch("[0-9]{1,4}", value)
                or not RULES[pair][0] <= int(value) <= RULES[pair][1]):
            raise ValueError(number)
        values[pair] = int(value)
    return Settings(*(values.get(pair, default) for pair, default in
                      zip(RULES, (50, 0, 1500))), config_source="ini")


def slot(index):
    return cap.SLOTS[index].upper() if index is not None else "unknown"


class Trace:
    def __init__(self):
        self.fields = {}
        self.history = []
        self.before = self.latest = None

    def start(self, key, before, target):
        if self.fields:
            self.history = (self.history + [self.fields])[-3:]
        self.before, self.latest = before, None
        self.fields = dict(last_key=key, before_slot=slot(before.slot),
                           expected_slot=slot(target) if target is not None else "any",
                           last_observed_slot=None, first_change_field=None, first_change_ms=None,
                           fresh_frames=0, same_slot_frames=0, expected_slot_frames=0,
                           unexpected_slot_frames=0, unknown_slot_frames=0,
                           classification_failures=0, quality_rejected_frames=0)

    def receipt(self, receipt):
        if receipt:
            releases = receipt["release_attempts"]
            self.fields.update(press_status=receipt["press"]["status"],
                               release_status=releases[-1]["status"] if releases else "not_attempted",
                               requested_hold_ms=receipt["requested_hold_ms"],
                               actual_hold_ms=receipt["hold_ms"])

    def frame(self, view, target, observed_at):
        self.observed_at = observed_at
        self.latest = view
        f = self.fields
        f["fresh_frames"] += 1
        f["last_observed_slot"] = slot(view.slot)
        if view.slot is None:
            f["unknown_slot_frames"] += 1
        elif view.slot == self.before.slot:
            f["same_slot_frames"] += 1
        elif view.slot == target:
            f["expected_slot_frames"] += 1
        elif target is not None:
            f["unexpected_slot_frames"] += 1

    def timeout(self, folder, win, detector, now):
        # Still armed; require both independent selection checks on both frames.
        self.fields["panels"] = "omitted"
        try:
            if folder is None or self.latest is None or not 0 <= now - self.observed_at < .35:
                return
            for view in (self.before, self.latest):
                if (not cap._ui_gate(view.image) or not cap._song_visible(view.image)
                        or cap.classify(view.image, detector.calibration, detector.geometry,
                                        automatic=True).kind != "song"):
                    return
            for name, view in (("before", self.before), ("timeout", self.latest)):
                win.check()
                with (folder / ("levels_" + name + ".png")).open("xb") as out:
                    view.image.crop(cap.BOXES["levels"]).save(out, format="PNG")
            self.fields["panels"] = "saved"
        except Exception:
            self.fields["panels"] = "unavailable"
