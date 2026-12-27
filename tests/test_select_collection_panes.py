"""Independent artificial glyphs; no reviewer images or game input."""
import unittest
from unittest.mock import patch

import numpy as np

from tools.select_collection_marquee import MarqueeTracker
from tools.select_collection_panes import PaneEvidence, compare_panes


def strip(seed, width=330):
    rng = np.random.default_rng(seed)
    row = np.zeros((14, width), dtype=np.int16)
    x = 5
    while x < width-10:
        w = int(rng.integers(3, 7))
        top = int(rng.integers(0, 3))
        row[top:top+9, x:x+w] = rng.integers(90, 140, (9, w))
        x += w + int(rng.integers(2, 7))
    return row


def short(seed, width=160):
    return np.pad(strip(seed, 85), ((0, 0), (0, width-85)))


def moving(seed, phase, width=160):
    return np.roll(strip(seed, 330), -phase, axis=1)[:, :width]


def track(frames, start=0, *, tracker=None, trace=True):
    tracker = tracker or PaneEvidence()
    marquee = MarqueeTracker(measure_candidates=False)
    result = None
    for i, frame in enumerate(frames):
        kw = dict(generation=1, sequence=start+i, at=(start+i)*.2)
        result = tracker.observe(frame, **kw, trace=marquee.observe(frame, **kw) if trace else None)
    return result


class PaneTests(unittest.TestCase):
    def test_independent_modes_and_both_directions(self):
        for which in range(3):
            for direction in (-1, 1):
                with self.subTest(pane=which, direction=direction):
                    frames = [tuple(moving(j+5, 30+i*4*direction) if j == which
                                    else short(j+5) for j in range(3))
                              for i in range(5)]
                    first = track(frames)
                    self.assertEqual(first.panes[which].state, "scroll_confirmed")
                    self.assertEqual(first.panes[which].motion, direction*4)
                    for j in range(3):
                        if j != which:
                            self.assertEqual(first.panes[j].state, "fixed_candidate")
                    second = track([tuple(short(j+5) for j in range(3))]*5, start=5)
                    comp = compare_panes(first, second)
                    self.assertEqual(comp.panes[which].polarity, "scroll_to_fixed")
                    self.assertTrue(comp.change_hint)
                    self.assertFalse(comp.contradiction)
                    rev = compare_panes(second, track(frames, start=10))
                    self.assertEqual(rev.panes[which].polarity, "fixed_to_scroll")

    def test_pause_resume_keeps_scroll_history(self):
        x = short(1)
        phases = (10,14,18,22,22,22,22,26)
        t = PaneEvidence()
        for i, p in enumerate(phases):
            s = t.observe((moving(2,p),x,x), generation=1, sequence=i, at=i*.2)
            if i >= 3:
                self.assertEqual(s.panes[0].state, "scroll_confirmed")
                self.assertTrue(s.panes[0].scroll_history)
            if 4 <= i <= 6:
                self.assertEqual(s.panes[0].motion, 0)

    def test_single_shift_and_clipping_are_unknown(self):
        x = short(1)
        s = track([(moving(2,p),x,x) for p in (10,14,14,14,14,14)])
        self.assertEqual(s.panes[0].state, "unknown")
        self.assertEqual(s.panes[0].movement_steps, 1)
        s = track([(moving(2,10),x,x)]*5)
        self.assertEqual(s.panes[0].state, "unknown")

    def test_stale_and_noise_never_stable(self):
        x = short(1)
        t = PaneEvidence()
        a = t.observe((x,x,x), generation=1, sequence=0, at=0.)
        for i in range(50):
            b = t.observe((x,x,x), generation=1, sequence=0, at=0.)
        self.assertEqual(b.status, "cached")
        self.assertEqual(b.panes[0].state, "unknown")
        self.assertFalse(compare_panes(a,b).change_hint)
        n = x.copy(); n[3,20] ^= 100
        s = track([(x,x,x),(n,x,x),(x,x,x),(x,x,x),(x,x,x)])
        self.assertEqual(s.panes[0].state, "unknown")
        self.assertEqual(s.panes[1].state, "fixed_candidate")
        self.assertFalse(compare_panes(s,s).change_hint)

    def test_same_artist_different_titles_and_common_prefix(self):
        a,b,c = short(11), short(12), short(13)
        old = track([(a,b,a)]*5)
        fresh = track([(c,b,c)]*5,start=5)
        comp = compare_panes(old, fresh)
        self.assertEqual(comp.panes[1].glyph_difference, "same")
        self.assertTrue(comp.contradiction)
        self.assertEqual(comp.panes[0].glyph_difference, "different")
        self.assertEqual(comp.panes[2].glyph_difference, "different")
        other = c.copy(); other[:,:42] = a[:,:42]
        fresh = track([(other,b,other)]*5,start=5)
        comp = compare_panes(old, fresh)
        self.assertFalse(comp.contradiction)
        self.assertEqual(comp.panes[0].glyph_difference, "unknown")

    def test_head_search_off_default_and_all_scrolling(self):
        frames = [tuple(moving(j+2, 35+i*(j+3)) for j in range(3)) for i in range(5)]
        with patch("tools.select_collection_marquee.head_candidate",side_effect=AssertionError):
            s = track(frames,trace=False)
        self.assertTrue(all(p.state == "scroll_confirmed" for p in s.panes))
        self.assertTrue(all(p.head_sequence is None for p in s.panes))

    def test_internal_whitespace_is_not_a_head_or_fixed_proof_of_identity(self):
        # A gap can make a moving title look complete while paused. A later
        # epoch's movement is only a cue, not a contradictory identity.
        x = short(1)
        paused = track([(x,x,x)]*5)
        self.assertEqual(paused.panes[0].state, "fixed_candidate")
        frames = [(moving(1,p),x,x) for p in (15,19,23,27,31)]
        resumed = track(frames,start=5)
        comp = compare_panes(paused,resumed)
        self.assertTrue(comp.change_hint)
        self.assertFalse(comp.contradiction)
        # A visible large internal blank alone can't assert a head.
        gap = np.concatenate((strip(2,80), np.zeros((14,48),dtype=np.int16),
                              strip(3,80)),axis=1)
        snap = track([(gap,x,x)]*5,tracker=PaneEvidence(measure_candidates=True))
        self.assertIsNone(snap.panes[0].head_sequence)

    def test_head_candidates_keep_separate_observation_numbers(self):
        t = PaneEvidence(measure_candidates=True)
        rows = [np.pad(strip(i+91,470+i*35),((0,0),(0,50+i*9))) for i in range(3)]
        seen = [set() for _ in rows]
        for i in range(37):
            masks = tuple(np.take(row,np.arange(i*10,i*10+w),axis=1,mode="wrap")
                          for row,w in zip(rows,(378,330,402)))
            snapshot = t.observe(masks,generation=1,sequence=i,at=i*.2)
            for j,pane in enumerate(snapshot.panes):
                if pane.head_sequence == i:
                    seen[j].add(i)
                    self.assertIn(pane.head_kind, ("loop_candidate","head_candidate"))
            self.assertFalse(hasattr(snapshot,"ready"))
        self.assertTrue(all(seen))
        self.assertGreater(len({min(values) for values in seen}),1)

    def test_epoch_cannot_recover_after_gap(self):
        x = short(1)
        t = PaneEvidence()
        t.observe((x,x,x),generation=1,sequence=0,at=0)
        a = t.observe((x,x,x),generation=1,sequence=1,at=.5)
        self.assertEqual(a.status, "acquisition gap")
        b = t.observe((x,x,x),generation=1,sequence=2,at=.6)
        self.assertEqual(b.status, "continuity unavailable")
        self.assertFalse(compare_panes(a,b).change_hint)


if __name__ == "__main__":
    unittest.main()
