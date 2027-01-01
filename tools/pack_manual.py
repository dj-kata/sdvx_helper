"""Passive F8/F9 collection. No automated route, sender calls or automatic restart."""
import threading
import time

from tools import select_collection as collection
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, StartReleased, guard

LIMIT = 256
NOTES = {"chart": (1100,), "song": (1100, 1100), "warning": (350, 250, 350), "end": (750, 500)}


class Sound:
    """At most one short notification in flight; never queue late successes."""
    def __init__(self, enabled):
        self.enabled = enabled
        self.failures = self.dropped = 0
        self.serial = 0
        self.worker = None
        self.busy = threading.Lock()

    def play(self, event):
        if not self.enabled:
            return
        self.serial += 1
        try:
            self.worker = threading.Thread(target=self._play, daemon=True,
                                           args=(event, self.serial, time.monotonic()))
            self.worker.start()
        except Exception:
            self.failures += 1

    def _play(self, event, serial, start):
        if not self.busy.acquire(blocking=False):
            self.dropped += 1
            return
        try:
            import winsound
            for n, hz in enumerate(NOTES[event]):
                if serial != self.serial or time.monotonic()-start > .12 + n*.12:
                    self.dropped += 1
                    return
                winsound.Beep(hz, 65)
                if n+1 < len(NOTES[event]):
                    time.sleep(.045)
        except Exception:
            self.failures += 1
        finally:
            self.busy.release()


def different(a, b):
    # Neither jackets nor equal levels certify identity. Require positive
    # evidence in both title panes for a new song; the artist can repeat.
    return all(cap._different_text(a.titles[i], b.titles[i]) for i in (0, 2))


class Session:
    def __init__(self, enabled):
        self.sound = Sound(enabled)
        self.stable = cap.Stable(.6)
        self.anchors = []
        self.seen = {}
        self.levels = ()
        self.saved = self.duplicates = self.waits = self.retries = self.uncertain = 0
        self.pending = True
        self.boundary = "initial"
        self.last = None
        self.low = 0

    @property
    def missing(self):
        return [cap.SLOTS[i].upper() for i, level in enumerate(self.levels)
                if level is not None and i not in self.seen]

    def summary(self):
        return dict(manual_songs=len(self.anchors), manual_charts=self.saved,
                    manual_missing=self.missing, manual_duplicates=self.duplicates,
                    manual_waits=self.waits, manual_retries=self.retries, manual_low=self.low,
                    manual_boundary=self.boundary, manual_uncertain=self.uncertain,
                    manual_pending=self.pending, manual_last_slot=self.last,
                    sound_failures=self.sound.failures, sound_dropped=self.sound.dropped)

    def warn(self, code):
        self.boundary = code
        if code == "ambiguous":
            self.uncertain += 1
        print("注意：曲の境界または未撮影の譜面を確認してください。未撮影：",
              "、".join(self.missing) or "不明", flush=True)
        self.sound.play("warning")
        raise Halt("manual boundary")

    def group(self, ob):
        if self.anchors:
            anchor = self.anchors[-1]
            if anchor.same_song(ob.sig):
                if ob.levels != self.levels or not all(sig.same_song(ob.sig) for sig in self.seen.values()):
                    self.warn("ambiguous")
                return
            if not different(anchor, ob.sig):
                self.warn("ambiguous")
            if self.missing:
                self.warn("incomplete")
            # Never join a return to an earlier song, even non-consecutive.
            if any(prev.same_song(ob.sig) for prev in self.anchors[:-1]):
                self.warn("return")
        guard(len(self.anchors) < LIMIT, "manual limit")
        self.anchors.append(ob.sig)
        self.boundary = "new_song" if len(self.anchors) > 1 else "first"
        self.seen = {}
        self.levels = ob.levels

    def accept(self, ob, sample, recorder, win, clock):
        stable = self.stable
        ready = stable.push(ob, generation=sample.generation, sequence=sample.sequence, at=sample.at)
        if stable.emitted:
            return
        self.pending = True
        if not ready:
            self.waits += 1
            return
        self.group(ob)
        if ob.slot in self.seen:
            if not self.seen[ob.slot].same(ob.sig, settling=True):
                self.warn("ambiguous")
            self.duplicates += 1
            stable.emitted = True
            self.pending = False
            print("撮影済みの枠です。未撮影：", "、".join(self.missing) or "なし", flush=True)
            return
        elapsed = int((sample.at-stable.start)*1000)
        quality = cap.JacketQuality(*cap.quality_scores(ob.parts["jacket"]), 0)
        if quality.low and elapsed < collection.QUALITY_LIMIT_MS:
            self.retries += 1
            return
        win.check()
        guard(collection._fresh(sample, clock()), "no fresh manual frame")
        number = len(self.anchors)
        info = dict(method="spout", collection_mode="manual", manual_song=number,
                    stable_ms=elapsed, stable_frames=stable.count)
        path = recorder.catalog.save(ob.parts, ob.sig, info, force=True,
                                     slot=cap.SLOTS[ob.slot], levels=ob.levels)
        recorder.songs.append(number)
        recorder.song_number = number
        recorder.last = ob, path
        recorder.saved += 1
        self.saved += 1
        self.seen[ob.slot] = ob.sig
        self.last = cap.SLOTS[ob.slot].upper()
        self.low += int(quality.low)
        stable.emitted = True
        self.pending = False
        self.sound.play("chart" if self.missing else "song")
        print(f"手動収集 {number}曲目／累計{self.saved}譜面 要確認{self.low}件")
        for i, level in enumerate(self.levels):
            if level is not None:
                label = cap.SLOTS[i].upper()
                print(f"{label} Lv{level:02d} " + ("撮影済み" if i in self.seen else "未撮影"))
        if not self.missing:
            print(f"全{len(self.seen)}譜面を撮影しました。次の曲へ。最後ならF9で終了。", flush=True)
        else:
            print("次の未撮影譜面を選択してください。", flush=True)


def _start(source, detector, win, monitor, clock, sleep):
    held, ready = win.pressed(win.F8), False
    while True:
        guard(not win.pressed(win.F9), "F9 stop")
        sample = source.poll()
        valid = (collection._sender_fresh(sample, clock()) and sample.generation is not None
                 and detector.observe(sample.image).kind == "song")
        pressed = win.pressed(win.F8)
        if valid and ready and pressed and not held:
            try:
                win.arm()
            except StartReleased:
                pass
            else:
                monitor.order = collection.AcquisitionOrder(sample)
                while win.pressed(win.F8):
                    win.check()
                    sleep(.01)
                return clock()
        if valid and not ready:
            monitor.log("[READY] F8")
        held, ready = pressed, valid
        sleep(.02)


def run(source, detector, recorder, win, monitor, *, clock=time.monotonic, sleep=time.sleep):
    session = monitor.manual
    try:
        start = _start(source, detector, win, monitor, clock, sleep)
        geometry = detector.geometry
        monitor.trace.frames.start = start
        monitor.stage = "manual"
        order = monitor.order
        while True:
            sleep(.045)
            win.check()
            sample = source.poll()
            now = clock()
            win.check()
            if sample is None:
                if getattr(source, "poll_reason", None) != "sender_new_unconfirmed":
                    order.reject("spout_disconnected", "Spout disconnected or unavailable")
                guard(source.poll_generation == order.generation, "sender changed")
                guard(now-order.at <= .35, "no fresh manual frame")
                continue
            guard(sample.image.size == geometry[0], "capture geometry changed")
            if not order.advance(sample, now) or sample.at <= start:
                continue
            monitor.trace.frames.fresh(now)
            ob = detector.observe(sample.image)
            guard(detector.last == geometry[3] and ob.geometry in (None, geometry),
                  "capture geometry changed")
            valid = ob.kind == "song"
            monitor.observe(sample.at, valid)
            if not valid:
                session.pending = True
                session.stable.reset()
                guard(sample.at-monitor.loss < 1, "manual screen lost")
                continue
            session.accept(ob, sample, recorder, win, clock)
    except Halt as exc:
        if str(exc) != "F9 stop" or not session.saved:
            raise
        # F9 is not evidence of a folder boundary.
        if not session.pending and not session.missing and 0 <= clock()-monitor.last_at <= .35:
            # The F9 latch precedes the normal focus check. Certify the
            # target and current picture independently before submission.
            deadline = monitor.last_at + .35
            while True:
                win.verify_manual_target()
                sample = source.poll()
                guard(sample is not None, "Spout disconnected or unavailable")
                guard(sample.image.size == geometry[0], "capture geometry changed")
                now = clock()
                guard(now <= deadline, "no fresh manual frame")
                if order.advance(sample, now):
                    monitor.trace.frames.fresh(now)
                    break
                sleep(.01)
            ob = detector.observe(sample.image)
            if not session.stable.previous.stable_with(ob):
                return "manual_partial"
            win.verify_manual_target()
            guard(collection._fresh(sample, clock()), "no fresh manual frame")
            return "manual_observed"
        return "manual_partial"
    finally:
        win.disarm()
        if session.boundary not in ("ambiguous", "incomplete", "return"):
            session.sound.play("end")
