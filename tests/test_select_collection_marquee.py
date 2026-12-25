"""Independent generated title masks. No real game assets or input."""
import unittest

import numpy as np

from tools.select_collection_marquee import (
    MarqueeTracker, internal_gaps, loop_pair, loop_witness, translation,
    pane_candidates, head_candidate,
)


def text(seed, width=479, gap=43):
    """Artificial variable-width, connected strokes, not real title pixels."""
    rng=np.random.default_rng(seed)
    row=np.zeros((14,width+gap),dtype=np.int16)
    x=3
    while x<width-7:
        w=int(rng.integers(3,7))
        height=int(rng.integers(8,13))
        top=int(rng.integers(0,3))
        y=top+height
        row[top:y,x:x+w]=rng.integers(95,140,(height,w))
        row[top+1:y-1,x+1:x+w-1]=140
        x+=w+int(rng.integers(2,7))
    return row


def window(period,width,phase,light=0):
    return np.clip(np.take(period,np.arange(phase,phase+width),axis=1,mode="wrap")+light,0,140)


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.left=text(92)
        self.right=text(830)
        self.artist=text(51,120,70)[:,:160]
        self.ref=self.frame(0)

    def frame(self,phase,right_phase=None,light=0):
        return (window(self.left,378,phase,light),self.artist,
                window(self.right,402,phase if right_phase is None else right_phase,light))

    def test_variable_gap_period_phase_and_width(self):
        other=self.frame(240,246)
        pair=loop_pair(self.ref,other)
        self.assertIsNotNone(pair)
        self.assertEqual((pair.left.period,pair.right.period),(522,522))
        self.assertEqual((pair.left.phase,pair.right.phase),(240,246))
        self.assertGreaterEqual(pair.left.gap_end-pair.left.gap_start,43)
        self.assertEqual(len(internal_gaps(other[0]))>0,True)

    def test_period_is_not_a_fixed_fixture_constant(self):
        for width,gap,phase in ((453,31,227),(510,58,285)):
            left,right=text(842,width,gap),text(290,width,gap)
            a=(window(left,378,0),self.artist,window(right,402,0))
            b=(window(left,378,phase),self.artist,window(right,402,phase+3))
            pair=loop_pair(a,b)
            self.assertIsNotNone(pair)
            self.assertEqual(pair.period,width+gap)

    def test_static_title_with_word_spacing_is_not_wrap(self):
        a=np.zeros((14,378),dtype=np.int16)
        a[:,:140]=self.left[:,:140]
        a[:,205:]=self.left[:,205:378]
        self.assertIn((int(np.flatnonzero((a[:,:140]>20).any(axis=0))[-1])+1,
                       205+int(np.flatnonzero((a[:,205:]>20).any(axis=0))[0])),
                      internal_gaps(a))
        self.assertIsNone(loop_witness(a,a.copy()))

    def test_both_fragments_required_even_common_prefix(self):
        other=list(self.frame(240))
        # A different text with the same head after gap (e.g. remix).
        # Current trailing fragment changed independently.
        other[0]=other[0].copy()
        other[0][:,:150]=window(text(666),378,220)[:,:150]
        self.assertIsNone(loop_pair(self.ref,other))

    def test_one_pane_not_enough(self):
        other=self.frame(240)
        self.assertIsNotNone(loop_witness(self.ref[0],other[0]))
        self.assertIsNone(loop_pair(self.ref,(other[0],self.artist,self.ref[2])))

    def test_period_mismatch(self):
        other=list(self.frame(240))
        long=text(830,width=500,gap=43)
        # Use independently consistent right evidence with incompatible period.
        reference=(self.ref[0],self.artist,window(long,402,0))
        other[2]=window(long,402,260)
        self.assertIsNotNone(loop_witness(reference[2],other[2]))
        self.assertIsNone(loop_pair(reference,other))

    def test_repeat_ambiguity_and_no_ink(self):
        repeat=np.tile(text(8,80,0),(1,7))
        repeat=np.pad(repeat,((0,0),(0,42)))
        a,b=window(repeat,378,0),window(repeat,378,300)
        self.assertIsNone(loop_witness(a,b))
        self.assertIsNone(loop_witness(self.ref[0],np.zeros_like(a)))

    def test_short_or_single_fragment(self):
        # gap very near the right boundary gives an insufficient head.
        self.assertIsNone(loop_witness(self.ref[0],self.frame(160)[0]))

    def test_relative_move_not_stationary_even_with_light_change(self):
        for dx in (1,7,20):
            for light in (0,4,6):
                with self.subTest(dx=dx,light=light):
                    for i in (0,2):
                        self.assertEqual(translation(self.ref[i],self.frame(dx,light=light)[i]),dx)
                        self.assertEqual(translation(self.frame(dx)[i],self.ref[i]),-dx)
        self.assertEqual(translation(self.ref[0],self.ref[0].copy()),0)
        noisy=self.ref[0].copy(); noisy[3,50]+=37
        self.assertIsNone(translation(self.ref[0],noisy))
        # A stationary but changed illumination is not a motion witness.
        self.assertIsNone(translation(self.ref[0],self.frame(0,light=6)[0]))

    def test_temporal_progression_period_and_original_position_return(self):
        tracker=MarqueeTracker()
        phases=list(range(0,522,10))+[522,522,522,522]
        results=[tracker.observe(self.frame(p),generation=1,sequence=i,at=i*.2)
                 for i,p in enumerate(phases)]
        self.assertTrue(any(result.period==522 for result in results))
        self.assertTrue(results[-1].recurred)
        self.assertGreaterEqual(results[-1].stable_seconds,.6-1e-8)
        self.assertTrue(results[-1].progressed)

    def test_no_recurrence_on_static_or_cached_frame(self):
        tracker=MarqueeTracker()
        for i in range(5):
            result=tracker.observe(self.ref,generation=1,sequence=i,at=i*.2)
        self.assertFalse(result.recurred)
        result=tracker.observe(self.ref,generation=1,sequence=4,at=.8)
        self.assertEqual(result.status,"cached")
        self.assertFalse(result.recurred)
        self.assertEqual(tracker.observe(self.ref,generation=2,sequence=5,at=1).status,
                         "acquisition changed")

    def test_direction_change_and_distinct_song_break_trace(self):
        tracker=MarqueeTracker()
        tracker.observe(self.ref,generation=1,sequence=1,at=0)
        tracker.observe(self.frame(5),generation=1,sequence=2,at=.1)
        result=tracker.observe(self.frame(3),generation=1,sequence=3,at=.2)
        self.assertEqual(result.status,"direction ambiguous")
        self.assertEqual(tracker.observe(self.ref,generation=1,sequence=4,at=.3).status,
                         "continuity unavailable")

    def test_continuous_move_does_not_establish_stability(self):
        tracker=MarqueeTracker()
        for i in range(7):
            result=tracker.observe(self.frame(i*3),generation=1,sequence=i,at=i*.15)
        self.assertTrue(result.progressed)
        self.assertEqual(result.stable_seconds,0)
        self.assertFalse(result.recurred)


class IndependentPanes(unittest.TestCase):
    def setUp(self):
        self.texts=(text(31,479,43),text(119,433,36),text(827,524,53))
        self.periods=tuple(x.shape[1] for x in self.texts)
        self.widths=(378,378,402)

    def frame(self,phases):
        return tuple(window(t,w,p) for t,w,p in zip(self.texts,self.widths,phases))

    def test_different_periods_and_independent_gap_timing(self):
        a=self.frame((0,0,0))
        # Different left/artist/right phase and period, with usable gap
        # observations in all three; never impose a common period.
        b=self.frame((262,206,295))
        candidates=pane_candidates(a,b)
        self.assertEqual(tuple(c.loop.period for c in candidates),self.periods)
        self.assertIsNone(loop_pair(a,b))  # legacy diagnostic, not production gate

    def test_artist_only_loop_and_static_titles(self):
        a=self.frame((0,0,0))
        b=self.frame((0,206,0))
        candidates=pane_candidates(a,b)
        self.assertIsNone(candidates[0].loop)
        self.assertEqual(candidates[1].loop.period,self.periods[1])
        self.assertIsNone(candidates[2].loop)

    def test_midword_head_partial_is_not_a_period_witness(self):
        # The supposed head reference begins after its actual head.
        # The suffix has earlier glyphs, which must not simply be ignored
        # as a complete two-fragment loop proof.
        a=self.frame((17,0,0))[0]
        b=self.frame((254,0,0))[0]
        clue=head_candidate(a,b)
        self.assertIsNotNone(clue)
        self.assertGreater(clue.suffix_start,0)
        self.assertIsNone(loop_witness(a,b))

    def test_staggered_return_short_right_and_no_common_until_artist_returns(self):
        tracker=MarqueeTracker()
        # Both moving panes have different speed and return times. The right
        # remains static. A local still interval cannot become common until
        # the slow artist pane is back at the exact original pixels.
        left,artist,_=self.periods
        phases=[(min(i*16,left),min(i*8,artist),0) for i in range(60)]
        phases.extend([phases[-1]]*4)
        results=[tracker.observe(self.frame(p),generation=1,sequence=i,at=i*.15)
                 for i,p in enumerate(phases)]
        left_back=next(i for i,p in enumerate(phases) if p[0]==left)
        self.assertTrue(results[left_back+5].panes[0].at_origin)
        self.assertFalse(results[left_back+5].panes[1].at_origin)
        self.assertEqual(results[left_back+5].stable_frames,0)
        self.assertEqual(results[-1].panes[2].period,None)
        self.assertEqual(results[-1].panes[0].period,left)
        self.assertEqual(results[-1].panes[1].period,artist)
        self.assertTrue(results[-1].recurred)
        self.assertGreaterEqual(results[-1].stable_seconds,.6-1e-8)
        # An otherwise still window resets immediately if one pane moves.
        n=len(phases)
        moved=tracker.observe(self.frame((left,artist+3,0)),generation=1,sequence=n,at=n*.15)
        self.assertEqual(moved.stable_frames,0)
        self.assertEqual(moved.motion,(0,3,0))
        self.assertFalse(moved.recurred)

    def test_three_panes_move_independently_no_common_position(self):
        tracker=MarqueeTracker()
        for i in range(12):
            phases=(i*3,-i*2,i*5)
            result=tracker.observe(self.frame(phases),generation=1,sequence=i,at=i*.1)
        self.assertEqual(result.motion,(3,-2,5))
        self.assertEqual(result.stable_frames,0)
        self.assertFalse(result.recurred)
        self.assertTrue(all(p.progressed for p in result.panes))

    def test_artist_change_breaks_common_not_other_measurements(self):
        tracker=MarqueeTracker()
        a=self.frame((0,0,0))
        tracker.observe(a,generation=1,sequence=1,at=0)
        b=list(self.frame((3,3,3)))
        b[1]=window(text(934,433,36),378,3)
        result=tracker.observe(b,generation=1,sequence=2,at=.1)
        self.assertTrue(result.status.startswith("motion unverified"))
        self.assertEqual(result.motion,(3,None,3))
        result=tracker.observe(b,generation=1,sequence=3,at=.2)
        self.assertEqual(result.status,"continuity unavailable")
        self.assertEqual(result.stable_frames,0)
        self.assertEqual(len(result.panes),3)


class LiveTextContinuity(unittest.TestCase):
    def setUp(self):
        self.texts=(text(31,479,43),text(119,433,36),text(827,524,53))
        self.widths=(378,378,402)

    def frame(self,phases,light=(0,0,0)):
        return tuple(window(t,w,p,l) for t,w,p,l in zip(self.texts,self.widths,phases,light))

    def test_20fps_independent_stop_windows_no_common_static(self):
        tracker=MarqueeTracker(measure_candidates=False)
        schedules=((0,60),(20,80),(40,60))
        self.assertFalse(any(all((n-o)%p<16 for o,p in schedules) for n in range(240)))
        ready=[]
        phases=[0,0,0]
        positions=[]
        for n in range(101):
            moving=[(n-o)%p>=16 for o,p in schedules]
            for i,m in enumerate(moving):
                if n and m:
                    phases[i]+=(12,10,14)[i]
            result=tracker.observe(self.frame(phases),generation=1,sequence=n,at=n/20)
            positions.append(tuple(phases))
            self.assertNotIn(result.status,("motion unverified","direction ambiguous",
                                             "continuity unavailable"),(n,result))
            if result.ready:
                ready.append(n)
                self.assertTrue(all(p.latest_positive and p.qualified for p in result.panes))
                self.assertFalse(all(m is False for m in moving))
                self.assertLessEqual(result.stable_frames,1)
        self.assertTrue(ready)
        self.assertLessEqual(ready[0],20)
        self.assertTrue(any(phase>t.shape[1] for phase,t in zip(positions[-1],self.texts)),
                        "the sequence must really cross a wrap boundary")

    def test_static_positions_and_current_tracked_phase(self):
        tracker=MarqueeTracker(measure_candidates=False)
        for n in range(20):
            phases=(min(n,8)*2,0,0)
            result=tracker.observe(self.frame(phases),generation=1,sequence=n,at=n/20)
        self.assertTrue(result.ready)
        self.assertEqual(result.motion,(0,0,0))
        self.assertFalse(result.panes[0].at_origin)
        self.assertTrue(result.panes[0].qualified)
        self.assertGreaterEqual(result.panes[0].movement_steps,3)

    def test_single_shift_with_brightness_and_long_pause_never_qualifies(self):
        tracker=MarqueeTracker(measure_candidates=False)
        tracker.observe(self.frame((0,0,0)),generation=1,sequence=0,at=0)
        for n in range(1,25):
            result=tracker.observe(self.frame((1,0,0),(4,0,0)),generation=1,
                                   sequence=n,at=n/20)
            self.assertFalse(result.ready)
        self.assertEqual(result.panes[0].movement_steps,1)
        self.assertFalse(result.panes[0].qualified)

    def test_oscillation_and_old_flags_not_positive(self):
        tracker=MarqueeTracker(measure_candidates=False)
        for n in range(17):
            result=tracker.observe(self.frame((n*2,n*2,n*2)),generation=1,sequence=n,at=n/20)
        self.assertTrue(result.ready)
        # A cached sample cannot accrue observations or re-authorize.
        self.assertFalse(tracker.observe(self.frame((32,32,32)),generation=1,
                                         sequence=16,at=.8).ready)
        # Reverse only artist after it had previously qualified.
        result=tracker.observe(self.frame((34,31,34)),generation=1,sequence=17,at=.85)
        self.assertFalse(result.ready)
        self.assertFalse(result.panes[1].latest_positive)
        self.assertFalse(result.panes[1].qualified)
        self.assertEqual(result.status,"direction ambiguous")
        # Later match cannot restore stale approval.
        result=tracker.observe(self.frame((36,34,36)),generation=1,sequence=18,at=.90)
        self.assertFalse(result.ready)
        self.assertEqual(result.status,"continuity unavailable")

    def test_lost_artist_identity_after_qualified(self):
        tracker=MarqueeTracker(measure_candidates=False)
        for n in range(17):
            result=tracker.observe(self.frame((n*3,n*2,n*4)),generation=1,sequence=n,at=n/20)
        self.assertTrue(result.ready)
        b=list(self.frame((51,34,68)))
        b[1]=window(text(928,433,36),378,34)
        result=tracker.observe(b,generation=1,sequence=17,at=.85)
        self.assertFalse(result.ready)
        self.assertFalse(result.panes[1].latest_positive)
        self.assertEqual(result.status,"motion unverified")

    def test_stationary_anchor_then_first_move_not_previous_permission(self):
        tracker=MarqueeTracker(measure_candidates=False)
        for n in range(14):
            result=tracker.observe(self.frame((0,0,0)),generation=1,sequence=n,at=n/20)
        self.assertTrue(result.ready)
        result=tracker.observe(self.frame((0,1,0)),generation=1,sequence=14,at=.7)
        self.assertFalse(result.ready)
        self.assertEqual(result.panes[1].movement_steps,1)
        self.assertFalse(result.panes[1].qualified)

    def test_freshness_generation_and_gap_break_ready(self):
        for generation,seq,at in ((2,14,.7),(1,14,1.2),(1,13,.7)):
            with self.subTest(generation=generation,seq=seq,at=at):
                tracker=MarqueeTracker(measure_candidates=False)
                for n in range(14):
                    result=tracker.observe(self.frame((0,0,0)),generation=1,sequence=n,at=n/20)
                self.assertTrue(result.ready)
                self.assertFalse(tracker.observe(self.frame((0,0,0)),generation=generation,
                                                  sequence=seq,at=at).ready)


if __name__=="__main__":
    unittest.main()
