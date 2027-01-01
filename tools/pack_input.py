"""Pack-only public settings and bounded, local input diagnostics."""
from collections import deque
from dataclasses import dataclass
import re
import stat

from tools import select_collection_capture as cap

NAME = "PackCollector.ini"
TEMPLATE = """; PackCollector 動作設定（ミリ秒）。通常は変更不要です。
; 保存後は再起動してください。長押しによる二重移動に注意。
; Horizontal は難易度（左右）、Vertical は楽曲（下）です。
[Collection]
; auto = 自動操作・自動撮影 / manual = 手動操作・自動撮影
Mode = auto
; 手動収集の通知音 true / false
SoundEnabled = true

[Input]
; 押下時間 10～80。反映しない場合だけ 70、80 の順に試す
HorizontalKeyHoldMs = 50
VerticalKeyHoldMs = 50
; 送信前待機 0～500。必要なら 50、100 の順に試す
HorizontalPreInputDelayMs = 0
VerticalPreInputDelayMs = 0

[Capture]
; 遷移待ち 1000～5000。タイムアウトしても再送しません
HorizontalTransitionTimeoutMs = 1500
VerticalTransitionTimeoutMs = 1500
""".encode("utf-8-sig")
RULES = {("Input", "KeyHoldMs"): (10, 80),
         ("Input", "PreInputDelayMs"): (0, 500),
         ("Capture", "TransitionTimeoutMs"): (1000, 5000)}


COMMON = tuple(RULES)
for section, name in COMMON:
    for prefix in ("Horizontal", "Vertical"):
        RULES[section, prefix + name] = RULES[section, name]


@dataclass(frozen=True)
class Settings:
    key_hold_ms: int = 50
    pre_input_delay_ms: int = 0
    transition_timeout_ms: int = 1500
    config_source: str = "default"
    vertical: tuple | None = None

    mode: str = "auto"
    sound_enabled: bool = True

    def direction(self, key):
        if key == "DOWN" and self.vertical is not None:
            return self.vertical
        return self.key_hold_ms, self.pre_input_delay_ms, self.transition_timeout_ms

    def show(self):
        if self.mode == "manual":
            print("動作モード：手動収集。ゲームへのキー送信なし。通知音：", "あり" if self.sound_enabled else "なし")
            print("先頭曲の任意の難易度を選択し、READY後にF8を押して離す。撮影後に自分で難易度を切替。"
                  "全枠が揃ったら次の曲へ移動して再度F8を押して離す。1曲につき1回。最後はF9。")
            print("通知音：1回＝1譜面、2回＝曲の全枠、低い3音＝要確認、下降2音＝終了")
            return
        print("動作モード：自動収集")
        for label, key in (("難易度変更（左右）", "RIGHT"), ("楽曲変更（下）", "DOWN")):
            hold, delay, limit = self.direction(key)
            print(f"【{label}】キー押下時間 {hold} ms / 送信前待機時間 {delay} ms / "
                  f"画面遷移タイムアウト {limit} ms")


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
        if line in ("[Input]", "[Capture]", "[Collection]") and line not in sections:
            sections.add(line)
            section = line[1:-1]
            continue
        name, _, value = line.partition("=")
        pair = section, name.strip()
        value = value.strip()
        if section == "Collection":
            choices = {"Mode": ("auto", "manual"), "SoundEnabled": ("true", "false")}
            if pair in values or value not in choices.get(pair[1], ()):
                raise ValueError(number)
            values[pair] = value
            continue
        if (pair not in RULES or pair in values or not re.fullmatch("[0-9]{1,4}", value)
                or not RULES[pair][0] <= int(value) <= RULES[pair][1]):
            raise ValueError(number)
        values[pair] = int(value)
    def resolve(prefix):
        return tuple(values.get((section, prefix + name), values.get((section, name), default))
                     for (section, name), default in zip(COMMON, (50, 0, 1500)))

    horizontal, vertical = resolve("Horizontal"), resolve("Vertical")
    return Settings(*horizontal, "ini", vertical if vertical != horizontal else None,
                    values.get(("Collection", "Mode"), "auto"),
                    values.get(("Collection", "SoundEnabled"), "true") == "true")


class Times:
    """Whole-session moments, nearest-rank percentiles over a bounded tail."""
    def __init__(self):
        self.samples = deque(maxlen=2048)
        self.n = self.total = 0
        self.high = self.low = None

    def add(self, ms):
        self.samples.append(ms)
        self.high = max(self.high, ms) if self.n else ms
        self.low = min(self.low, ms) if self.n else ms
        self.n += 1
        self.total += ms

    def report(self):
        if not self.n:
            return None
        data = sorted(self.samples)
        n = len(data)
        return dict(n=self.n, mean=round(self.total/self.n, 3), min=round(self.low, 3),
                    max=round(self.high, 3), tail=n,
                    median=round((data[(n-1)//2]+data[n//2])/2, 3) if n >= 2 else None,
                    p95=round(data[(95*n-1)//100], 3) if n >= 20 else None)


class Frames:
    def __init__(self):
        self.start = self.last = None
        self.gaps = Times()
        self.max_wait = self.count = self.evaluated = 0

    def fresh(self, now):
        if self.start is None:
            return
        self.count += 1
        if self.last is not None:
            self.gaps.add((now-self.last)*1000)
        self.max_wait = max(self.max_wait, now-(self.start if self.last is None else self.last))
        self.last = now

    def report(self, end):
        if self.start is None or end is None:
            return {}
        duration = end - self.start
        return dict(observation_s=round(duration, 3), observed_new=self.count,
                    evaluated_ui=self.evaluated, observed_fps=round(self.count/duration, 2)
                    if self.count >= 2 and duration > 0 else None, interval_ms=self.gaps.report(),
                    max_no_new_ms=round(1000*max(self.max_wait, end-(
                        self.start if self.last is None else self.last)), 3))


def slot(index):
    return cap.SLOTS[index].upper() if index is not None else "unknown"


class Trace:
    def __init__(self):
        self.fields = {}
        self.history = []
        self.frames = Frames()
        self.counts = {key: dict(requests=0, accepted=0, released=0, saved=0, timeout=0, unexpected=0,
                                 expected_with_skips=0)
                       for key in ("LEFT", "RIGHT", "DOWN")}
        self.times = {key: {field: Times() for field in (
            "requested_hold_ms", "actual_hold_ms", "first_change_ms", "expected_ms", "capture_ms")}
                      for key in self.counts}
        self.serial = 0
        self.before = self.latest = None

    def close(self, result):
        f = self.fields
        if not f or "result" in f:
            return
        f["result"] = result
        key = f["last_key"]
        counters = self.counts[key]
        counters["requests"] += 1
        counters["accepted"] += int(f.get("press_status") == "accepted")
        counters["released"] += int(f.get("release_status") == "accepted")
        counters["saved"] += int(result == "saved")
        counters["timeout"] += int(bool(f.get("deadline_expired")))
        counters["unexpected"] += int(f["unexpected_slot_frames"] > 0)
        counters["expected_with_skips"] += int(
            f.get("expected_ms") is not None and f.get("expected_observation_skipped", False))
        for name, timer in self.times[key].items():
            if f.get(name) is not None:
                timer.add(f[name])

    def report(self, end):
        rows = self.frames.report(end)
        for key, stats in self.counts.items():
            rows[key] = {**stats, **{k: v.report() for k, v in self.times[key].items()}}
        return rows

    def start(self, key, before, target):
        self.serial += 1
        if self.fields:
            self.history = (self.history + [self.fields])[-19:]
        self.before, self.latest = before, None
        self.fields = dict(number=self.serial, last_key=key, before_slot=slot(before.slot),
                           expected_observation_skipped=False, expected_observation_gap_ms=None,
                           expected_slot=slot(target) if target is not None else "any",
                           last_observed_slot=None, first_change_field=None, first_change_ms=None,
                           fresh_frames=0, same_slot_frames=0, expected_slot_frames=0,
                           unexpected_slot_frames=0, unknown_slot_frames=0,
                           classification_failures=0, quality_rejected_frames=0)

    def skipped_decode(self):
        f = self.fields
        if f and f["last_key"] in ("LEFT", "RIGHT") and "expected_ms" not in f:
            f["expected_observation_skipped"] = True

    def horizontal_observation(self, elapsed_ms):
        f = self.fields
        if "expected_ms" not in f:
            f["expected_ms"] = elapsed_ms
            if f["first_change_ms"] is not None:
                f["expected_observation_gap_ms"] = round(elapsed_ms - f["first_change_ms"], 6)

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
