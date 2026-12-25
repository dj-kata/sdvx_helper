"""Synthetic tests for a short-title source and a clipped-title destination."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.test_select_collection_integration import FakeClock, Keys
from tests.test_select_collection_r34 import add_adjacent, scene
from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt, Route, Walk


class IncomingClipped(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.cal = cap.load_calibration(root / "calibration.json")

    def observe(self, image):
        ob = cap.Detector(self.cal).observe(image)
        self.assertEqual(ob.kind, "song", ob.reason)
        return ob

    def scenes(self, *, clipped=True):
        # Independently seeded synthetic glyph and jacket images. Only the
        # destination's left title overflows; the right-list title is complete.
        first = scene(0, 59)
        second = scene(1, 137, long=clipped)
        self.assertFalse(cap._may_scroll(self.observe(first).sig.titles[0]))
        self.assertEqual(cap._may_scroll(self.observe(second).sig.titles[0]), clipped)
        return first, second

    def route(self, before, after, *, pending=None):
        now = 0.
        keys = []
        walk = Walk(Route("down", 2), now, clock=lambda: now)
        for sequence in range(1, 100):
            now = sequence * .16
            source = after if keys else before
            ob = source[(sequence-1) % len(source)]
            if not keys and walk.pending is not None and pending is not None:
                ob = pending
            try:
                walk.frame(ob, generation=1, sequence=sequence, timestamp=now,
                           save=lambda ob: "saved", tap=keys.append)
            except Halt:
                break
            if walk.done:
                break
        self.assertTrue(walk.done)
        return keys, walk.saved, walk.duplicates, walk.reason

    def test_short_to_long_retained_witness(self):
        first, second = self.scenes()
        a, b = map(self.observe, (add_adjacent(first, second), second))
        self.assertEqual(self.route([a], [b]), (["DOWN"], 2, 0, "count_limit"))

    def test_wrong_next_row_cannot_establish_long_title(self):
        first, second = self.scenes()
        a = self.observe(add_adjacent(first, scene(1, 28)))
        b = self.observe(second)
        result = self.route([a], [b])
        self.assertEqual(result[:3], (["DOWN"], 1, 0))
        self.assertIn("next song does not match", result[3])

    def test_missing_or_intermittent_neighbor_cannot_be_reacquired_late(self):
        first, second = self.scenes()
        a = self.observe(add_adjacent(first, second))
        missing = self.observe(first)
        b = self.observe(second)
        for name, frames, pending in (
                ("intermittent", [a, missing], a),
                ("late", [missing], a),
                ("lost", [a], missing)):
            with self.subTest(name=name):
                result = self.route(frames, [b], pending=pending)
                self.assertEqual(result[:3], (["DOWN"], 1, 0))
                self.assertIn("adjacent row unverified", result[3])

    def test_ordinary_short_transitions_do_not_need_candidate(self):
        first, second = self.scenes(clipped=False)
        b = self.observe(second)
        # R40: missing or lost row evidence is not a contradiction.
        wrong = self.observe(add_adjacent(first, scene(1, 28)))
        missing = self.observe(first)
        for a, pending in ((missing, None), (wrong, missing)):
            self.assertEqual(self.route([a], [b], pending=pending),
                             (["DOWN"], 2, 0, "count_limit"))

    def test_ordinary_short_transitions_reject_observed_contradiction(self):
        first, second = self.scenes(clipped=False)
        # R40 explicitly supersedes the old allowance: a stable observed
        # neighboring row that contradicts the new complete title blocks.
        wrong = self.observe(add_adjacent(first, scene(1, 28)))
        b = self.observe(second)
        result = self.route([wrong], [b])
        self.assertEqual(result[:3], (["DOWN"], 1, 0))
        self.assertIn("observed row contradiction", result[3])

    def test_no_effect_never_sends_another_down(self):
        first, second = self.scenes()
        a = self.observe(add_adjacent(first, second))
        result = self.route([a], [a])
        self.assertEqual(result[:3], (["DOWN"], 1, 0))
        self.assertIn("timeout", result[3])

    def test_matching_neighbor_does_not_supersede_independent_evidence(self):
        first, second = self.scenes()
        common_art = second.copy()
        common_art.paste(first.crop(cap.BOXES["jacket"]), cap.BOXES["jacket"][:2])
        common_art.paste(first.crop((578, 884, 724, 972)), (578, 884))
        prefix = second.copy()
        prefix.paste(first.crop((150, 915, 246, 943)), (150, 915))
        for destination, refusal in ((common_art, "thumbnails not independently distinct"),
                                      (prefix, "overlap/prefix")):
            with self.subTest(refusal=refusal):
                a = self.observe(add_adjacent(first, destination))
                b = self.observe(destination)
                result = self.route([a], [b])
                self.assertEqual(result[:3], (["DOWN"], 1, 0))
                self.assertIn(refusal, result[3])

    def test_same_source_witness_lost_after_tap_is_not_reused(self):
        first, second = self.scenes()
        a, missing, b = map(self.observe, (add_adjacent(first, second), first, second))
        now = 0.
        keys = []
        walk = Walk(Route("down", 2), now, clock=lambda: now)
        after = 0
        for sequence in range(1, 100):
            now = sequence*.16
            if keys:
                after += 1
            # Only one same-source frame loses its witness after the key;
            # the source and its witness then briefly reappear, before the
            # new selection is stable. Do not resurrect the lost proof.
            ob = a if after in (0, 2) else missing if after == 1 else b
            try:
                walk.frame(ob, generation=1, sequence=sequence, timestamp=now,
                           save=lambda ob: "saved", tap=keys.append)
            except Halt:
                break
            if walk.done:
                break
        self.assertTrue(walk.done)
        self.assertEqual((keys, walk.saved, walk.duplicates), (["DOWN"], 1, 0))
        self.assertIn("adjacent row unverified", walk.reason)

    def test_fresh_gate_witness_loss_cannot_be_replaced_by_later_agreement(self):
        first, second = self.scenes()
        with_neighbor, without = add_adjacent(first, second), first
        for changed_poll in (2, 3):
            with self.subTest(changed_poll=changed_poll), TemporaryDirectory() as tmp:
                clock = FakeClock()
                detector = cap.Detector(self.cal)
                with cap.Catalog(Path(tmp) / "capture") as catalog:
                    recorder = app.Recorder(catalog, "down", "mock", log=lambda _: None)

                    class Source:
                        generation = 1
                        folder = False
                        slot = song = sequence = polls_since_save = 0

                        def poll(self):
                            # Distinct, monotonic identity and acquisition time
                            # even for the tap closure's two fresh polls.
                            clock.sleep(.001)
                            self.sequence += 1
                            if self.song:
                                image = second
                            elif recorder.saved:
                                self.polls_since_save += 1
                                image = (without if self.polls_since_save == changed_poll
                                         else with_neighbor)
                            else:
                                image = with_neighbor
                            return app.Sample(image, 1, self.sequence, clock.now,
                                              sender_new=True)

                    source = Source()
                    keys = Keys(source, clock)
                    with self.assertRaisesRegex(Halt, "adjacent row unverified"):
                        app.run_auto(source, detector, recorder, keys, mode="down", count=2,
                                     clock=clock, sleep=clock.sleep, log=lambda _: None)
                    self.assertEqual((keys.taps, recorder.saved, recorder.duplicates),
                                     (["DOWN"], 1, 0))
                    self.assertGreaterEqual(source.polls_since_save, changed_poll)
                    self.assertIn("adjacent row unverified", catalog.progress["stop_reason"])


if __name__ == "__main__":
    unittest.main()
