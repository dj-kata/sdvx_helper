"""Synthetic end-to-end checks for the opt-in variant gates; never OS input."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Point, Route, Walk
from tools.select_collection_simulate import frame
from tools.select_collection_variants import VariantPolicy, _Reference


class Driver:
    """Fresh acquisition IDs, virtual time, and independently injectable frames."""
    F8, F9 = 8, 9

    def __init__(self, observations, policy, inject=lambda driver, ob: ob):
        self.observations, self.policy, self.inject = observations, policy, inject
        self.now = 0.
        self.sequence = 0
        self.keys, self.saved = [], []
        self.poll_after_save = 0
        self.reason = None
        self.armed = False

    def pressed(self, key):
        return key == self.F8 and .95 <= self.now < 1.20

    def arm(self):
        self.armed = True

    def disarm(self):
        self.armed = False

    def check(self):
        assert self.armed

    def poll(self):
        self.sequence += 1
        self.poll_after_save += 1
        ob = self.inject(self, self.observations[len(self.keys)])
        return app.Sample(SimpleNamespace(size=ob.geometry[0], ob=ob),
                          1, self.sequence, self.now, sender_new=True)

    def observe(self, image):
        return image.ob

    def record(self, ob, **kwargs):
        self.saved.append(ob.slot)
        self.poll_after_save = 0
        return "saved"

    def finish(self, reason, **kwargs):
        self.reason = reason

    def tap(self, key):
        self.keys.append(key)

    def time(self):
        return self.now

    def sleep(self, dt):
        self.now += dt
        assert self.now < 30.

    def run(self, *, count=2, reverse=False):
        try:
            app.run_auto(self, self, self, self, mode="all", count=count,
                         reverse=reverse, variant_policy=self.policy,
                         clock=self.time, sleep=self.sleep, log=lambda _: None)
        except Halt:
            pass
        return self


class ApprovedGates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            detector = cap.Detector(cap.load_calibration(root / "calibration.json"))
            cls.lower = [detector.observe(frame(0, i)) for i in range(4)]
            alternate = detector.observe(frame(1, 0))
            original = cls.lower[3]
            parts = {**original.parts, "title": alternate.parts["title"],
                     "title_right": alternate.parts["title_right"]}
            cls.lower[3] = replace(original, parts=parts, sig=cap.Signature.make(parts))
            cls.folder = detector.observe(frame(1, 0, folder=True))
        assert all(ob.kind == "song" for ob in cls.lower)
        assert cls.folder.kind == "folder"
        assert not cls.lower[2].sig.same_song(cls.lower[3].sig)
        cls.policy = VariantPolicy(Path("/synthetic"), tuple(
            _Reference(ob.sig.exact_key, ob.geometry, ob.levels, ob.parts)
            for ob in (cls.lower[0], cls.lower[2], cls.lower[3])))

    def changed(self, ob):
        # Reference evidence lost while the ordinary settling signature can
        # still regard the selection as identical.
        old = ob.parts["jacket"]
        jacket = old.copy()
        jacket.paste((11, 91, 181), (215, 324, 236, 337))
        parts = {**ob.parts, "jacket": jacket}
        candidate = replace(ob, parts=parts, sig=cap.Signature.make(parts))
        self.assertFalse(self.policy.establishes(candidate))
        self.assertTrue(ob.stable_with(candidate))
        return candidate

    def sequence(self):
        return self.lower + self.lower[2::-1] + [self.folder]

    def test_positive_return_both_directions(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                d = Driver(self.sequence(), self.policy).run(reverse=reverse)
                up, back = ("LEFT", "RIGHT") if reverse else ("RIGHT", "LEFT")
                self.assertEqual(d.saved, list(range(4)))
                self.assertEqual(d.keys, [up]*3 + [back]*3 + ["DOWN"])
                self.assertEqual(d.reason, "folder_boundary")

    def test_forward_and_return_postsave_each_fresh_gate(self):
        for slot in (0, 2, 3):
            for gate in (1, 2, 3):
                with self.subTest(slot=slot, gate=gate):
                    changed = self.changed(self.lower[slot])
                    def inject(d, ob):
                        if len(d.keys) == slot and len(d.saved) == slot+1 and d.poll_after_save >= gate:
                            return changed
                        return ob
                    d = Driver(self.sequence(), self.policy, inject).run()
                    self.assertEqual(d.saved, list(range(slot+1)))
                    self.assertEqual(d.keys, ["RIGHT"]*slot)
                    self.assertIn("selection", d.reason)

    def test_nonconsecutive_approval_cannot_complete_window(self):
        altered = self.changed(self.lower[3])
        def inject(d, ob):
            if len(d.keys) == len(d.saved) == 3 and d.sequence % 2:
                return altered
            return ob
        d = Driver(self.sequence(), self.policy, inject).run()
        self.assertEqual(d.saved, [0, 1, 2])
        self.assertEqual(d.keys, ["RIGHT"]*3)
        self.assertIn("timeout", d.reason)

    def test_rechecking_previously_approved_return_slot_is_mandatory(self):
        sequence = self.sequence()
        sequence[4] = self.changed(sequence[4])
        d = Driver(sequence, self.policy).run()
        self.assertEqual(d.saved, list(range(4)))
        self.assertEqual(d.keys, ["RIGHT"]*3+["LEFT"])
        self.assertIn("difficulty movement", d.reason)

    def test_loss_after_forward_key_cannot_reuse_anchor(self):
        altered = self.changed(self.lower[2])
        def inject(d, ob):
            if len(d.keys) == 3 and len(d.saved) == 3 and d.poll_after_save <= 5:
                return altered
            return ob
        d = Driver(self.sequence(), self.policy, inject).run()
        self.assertEqual(d.saved, [0, 1, 2])
        self.assertEqual(d.keys, ["RIGHT"]*3)
        self.assertIn("approved variant evidence lost", d.reason)

    def test_motion_veto_even_if_policy_matches_every_sample(self):
        # Isolate the motion contract: two approved positions can look
        # settle-compatible, but motion still invalidates the window.
        class MotionSignature:
            def __init__(self, position):
                self.position = position
            def same(self, other, settling=False):
                return isinstance(other, MotionSignature)
            def text_motion(self, other):
                return ("right title",) if self.position != other.position else ()
        a, b = (replace(self.lower[0], sig=MotionSignature(pos)) for pos in (0, 1))
        policy = SimpleNamespace(establishes=lambda ob: True)
        self.assertFalse(Point.from_observation(a, True).unchanged(b, policy))
        walk = Walk(Route("all", 1, variant_policy=policy), 0., clock=lambda: now)
        keys, saves = [], []
        for seq in range(1, 31):
            now = seq*.1
            walk.frame(a if seq%2 else b, generation=1, sequence=seq, timestamp=now,
                       tap=keys.append, save=lambda ob: saves.append(ob) or "saved")
        self.assertEqual((saves, keys), ([], []))


if __name__ == "__main__":
    unittest.main()
