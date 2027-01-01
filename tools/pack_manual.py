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


# Existing implicit boundary rule is frozen for legacy manual-v1 archives.
ACCEPTED_BOUNDARIES = frozenset(("first", "title_pair", "title_and_corroboration",
                                 "scroll_and_levels", "scroll_and_artist"))


def explicit_boundary(previous_groups, sig, levels):
    """Conservative F8 boundary; also used by the receiver on original crops.

    Caller supplies explicit start evidence separately. A boundary marker is
    not proof of real key events. A positive identity match wins over all
    other evidence (including a difficulty-specific jacket change).
    """
    if not previous_groups:
        return "first"
    levels = tuple(levels)
    prior_levels, previous = previous_groups[-1]
    if any(old.same_song(sig) for old in previous):
        return "same"
    if any(old.same_song(sig) for _, group in previous_groups[:-1] for old in group):
        return "return"
    evidence = []
    for old in previous:
        # A stable overlap may belong to one scrolling title. Do not treat
        # a changed viewport as a changed title.
        matches = [cap.text_matches(old.titles[i], sig.titles[i]) for i in (0, 2)]
        if all(matches):
            return "ambiguous"
        strict = [cap._different_text(old.titles[i], sig.titles[i]) for i in (0, 2)]
        if all(strict):
            evidence.append("title_pair")
            continue
        # The adjacent-title predicate checks broad shifted overlaps, not
        # merely a different pixel arrangement or a fixed right-edge mask.
        contrasts = [strong or cap._adjacent_title_differs(old.titles[i], sig.titles[i])
                     for i, strong in zip((0, 2), strict)]
        if all(contrasts) and any(strict):
            evidence.append("title_and_corroboration")
        elif any(contrasts) and tuple(prior_levels) != levels:
            evidence.append("scroll_and_levels")
        elif any(contrasts) and cap._different_text(old.titles[1], sig.titles[1]):
            evidence.append("scroll_and_artist")
        else:
            return "ambiguous"
    return evidence[0] if evidence else "ambiguous"


class Session:
    def __init__(self, enabled):
        self.sound = Sound(enabled)
        self.stable = cap.Stable(.6)
        self.anchors = []
        self.groups = []
        self.seen = {}
        self.levels = ()
        self.saved = self.duplicates = self.waits = self.retries = self.uncertain = 0
        self.requests = self.accepted = self.same_rejected = 0
        self.state = "WAIT_FIRST"
        self.f9_state = None
        self.fresh_after = None
        self.pending = True
        self.boundary = "initial"
        self.last = None
        self.low = 0
        self.last_warning_at = float("-inf")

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
                    manual_state=self.state, manual_f8_requests=self.requests,
                    manual_f8_accepted=self.accepted, manual_f8_same_rejected=self.same_rejected,
                    manual_f9_state=self.f9_state,
                    sound_failures=self.sound.failures, sound_dropped=self.sound.dropped)

    def warning_sound(self):
        now = time.monotonic()
        if now-self.last_warning_at >= 1.0:
            self.last_warning_at = now
            self.sound.play("warning")

    def warn(self, code):
        self.boundary = code
        if code == "ambiguous":
            self.uncertain += 1
        print("注意：曲の境界または未撮影の譜面を確認してください。未撮影：",
              "、".join(self.missing) or "不明", flush=True)
        self.warning_sound()

    def begin(self, release_at=None):
        """Accepted new press; the caller supplies the subsequently observed release."""
        self.requests += 1
        if self.state not in ("WAIT_FIRST", "WAIT_NEXT"):
            print("収集中です。未撮影：", "、".join(self.missing) or "未確定", flush=True)
            self.warning_sound()
            return False
        self.state = "STARTING"
        self.pending = True
        self.fresh_after = release_at
        self.stable.reset()
        return True

    def release(self, at):
        self.fresh_after = at
        self.stable.reset()

    def group(self, ob):
        if self.state == "STARTING":
            guard(not self.missing, "manual boundary")
            code = explicit_boundary(self.groups, ob.sig, ob.levels)
            self.boundary = code
            if code == "same":
                self.same_rejected += 1
                self.state = "WAIT_NEXT"
                self.pending = False
                self.stable.reset()
                print("直前と同じ楽曲です。次の曲へ移動してF8を押してください。", flush=True)
                self.warning_sound()
                return False
            if code not in ACCEPTED_BOUNDARIES:
                self.warn(code)
                raise Halt("manual boundary")
            guard(len(self.anchors) < LIMIT, "manual limit")
            self.anchors.append(ob.sig)
            self.accepted += 1
            self.seen = {}
            self.levels = ob.levels
            self.groups.append((tuple(ob.levels), []))
            self.state = "COLLECTING"
            return True
        if self.state != "COLLECTING":
            return False
        if (ob.levels != self.levels
                or not self.anchors[-1].same_song(ob.sig)
                or not all(sig.same_song(ob.sig) for sig in self.seen.values())):
            self.warn("incomplete" if different(self.anchors[-1], ob.sig) else "ambiguous")
            raise Halt("manual boundary")
        return True

    def accept(self, ob, sample, recorder, win, clock):
        if self.state == "STARTING" and (self.fresh_after is None or sample.at <= self.fresh_after):
            return
        stable = self.stable
        ready = stable.push(ob, generation=sample.generation, sequence=sample.sequence, at=sample.at)
        if self.state == "WAIT_NEXT":
            return
        if not self.state in ("STARTING", "COLLECTING") or stable.emitted:
            return
        self.pending = True
        if not ready:
            self.waits += 1
            return
        elapsed = int((sample.at-stable.start)*1000)
        quality = cap.JacketQuality(*cap.quality_scores(ob.parts["jacket"]), 0)
        if quality.low and elapsed < collection.QUALITY_LIMIT_MS:
            self.retries += 1
            return
        if not self.group(ob):
            return
        if ob.slot in self.seen:
            if not self.seen[ob.slot].same(ob.sig, settling=True):
                self.warn("ambiguous")
                raise Halt("manual boundary")
            self.duplicates += 1
            stable.emitted = True
            self.pending = False
            print("撮影済みの枠です。未撮影：", "、".join(self.missing) or "なし", flush=True)
            return
        win.check()
        guard(collection._fresh(sample, clock()), "no fresh manual frame")
        number = len(self.anchors)
        info = dict(method="spout", collection_mode="manual", manual_song=number,
                    manual_start="continuation" if self.seen else "F8",
                    stable_ms=elapsed, stable_frames=stable.count)
        path = recorder.catalog.save(ob.parts, ob.sig, info, force=True,
                                     slot=cap.SLOTS[ob.slot], levels=ob.levels)
        recorder.songs.append(number)
        recorder.song_number = number
        recorder.last = ob, path
        recorder.saved += 1
        self.saved += 1
        self.seen[ob.slot] = ob.sig
        self.groups[-1][1].append(ob.sig)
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
            self.state = "WAIT_NEXT"
            print(f"{number}曲目の全{len(self.seen)}譜面を撮影しました。"
                  "次の曲へ移動してF8。最後の曲ならF9で終了。", flush=True)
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
        session.begin(start)
        held = False
        geometry = detector.geometry
        monitor.trace.frames.start = start
        monitor.stage = "manual"
        order = monitor.order
        while True:
            sleep(.045)
            win.check()
            pressed = win.pressed(win.F8)
            if pressed and not held:
                session.begin()
            elif not pressed and held and session.state == "STARTING" and session.fresh_after is None:
                session.release(clock())
            held = pressed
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
                session.stable.reset()
                guard(sample.at-monitor.loss < 1, "manual screen lost")
                continue
            before = session.state
            session.accept(ob, sample, recorder, win, clock)
            if before != "WAIT_NEXT" and session.state == "WAIT_NEXT":
                # A key already down when the final disk write completes
                # never becomes a new request at the next polling tick.
                held = win.pressed(win.F8)
    except Halt as exc:
        if str(exc) != "F9 stop" or not session.saved:
            raise
        session.f9_state = session.state
        # F9 is not evidence of a folder boundary.
        if (session.state == "WAIT_NEXT" and not win.pressed(win.F8)
                and session.stable.previous is not None
                and session.stable.count >= session.stable.min_frames
                and session.stable.last-session.stable.start >= session.stable.seconds
                and not session.pending and not session.missing
                and 0 <= clock()-monitor.last_at <= .35):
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
            if (not session.stable.previous.stable_with(ob)
                    or ob.levels != session.levels or not all(sig.same_song(ob.sig) for sig in session.seen.values())):
                return "manual_partial"
            win.verify_manual_target()
            guard(collection._fresh(sample, clock()), "no fresh manual frame")
            session.state = "FINISHED"
            return "manual_observed"
        return "manual_partial"
    finally:
        if session.state != "FINISHED":
            session.state = "STOPPED"
        win.disarm()
        if session.boundary not in ("ambiguous", "incomplete", "return"):
            session.sound.play("end")
