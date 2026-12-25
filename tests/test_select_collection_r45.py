"""An opt-in approval must not suppress independent evidence for other slots."""
from functools import partial
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageFilter

from tests import test_select_collection_continuous_driver as live
from tests import test_select_collection_r30 as variant_driver
from tests.test_select_collection_r37 import smooth_pane
from tools.select_collection_start import _position_shift
from tools import select_collection_variants as variants


class PolicyScope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()
        cls.collector = live.ContinuousCollector()
        refs = []
        for slot in (0, 2, 3):
            # A different picture's text, but the same art and semantic
            # levels. Exclusion must depend on actual reference evidence,
            # not just a different numeric level list.
            im = live.picture(0, slot, 0, different_title=True, different_artist=True)
            ob = cls.collector.detector.observe(im)
            assert ob.kind == "song"
            refs.append(variants._Reference(ob.sig.exact_key, ob.geometry, ob.levels, ob.parts))
        cls.policy = variants.VariantPolicy(Path("/synthetic"), tuple(refs))
        for slot in range(4):
            ob = cls.collector.detector.observe(live.picture(0, slot, 0))
            assert ob.levels == refs[0].levels and not cls.policy.establishes(ob)

    def execute(self, *, mode="all", count=1, configured="argument", offsets=None):
        original = live.picture
        def picture(song, slot, n, **kwargs):
            if offsets is not None:
                with patch.object(live, "phases", lambda _: offsets(song, slot, n)):
                    return original(song, slot, n, **kwargs)
            return original(song, slot, n, **kwargs)
        # None selects the controller's environment configuration path.
        # The parser is separately tested using valid real input references;
        # here only the in-memory real approval comparator and loader call
        # are used, without writing anything to private or live paths.
        argument = {"argument": self.policy, "environment": None, "none": False}[configured]
        env = "/synthetic/explicit-approval.json" if configured == "environment" else ""
        with patch.dict(os.environ, {"SDVX_COLLECTION_VARIANTS": env}), \
                patch.object(variants, "load_policy", return_value=self.policy) as load, \
                patch.object(live, "picture", picture), \
                patch.object(live.app, "run_auto", partial(live.app.run_auto, variant_policy=argument)):
            r = self.collector.execute(mode,count)
            if configured == "environment" and mode == "all":
                load.assert_called_once_with(env)
            else:
                load.assert_not_called()
        return r

    def check_stops(self, offsets, *, configured="argument"):
        r = self.execute(offsets=offsets, configured=configured)
        self.assertEqual(r[:3],(1,0,["RIGHT"]), r[:4])
        self.assertNotEqual(r[3],"count_limit")
        self.assertEqual([item[0] for item in r[4]],[0])

    def test_same_art_other_title_does_not_disable_title_motion_veto(self):
        # Alternating left-only movement; all other panes stay put.
        self.check_stops(lambda song,slot,n:(int(slot==1 and n%2),0,0))

    def test_same_art_other_title_does_not_disable_artist_motion_veto(self):
        self.check_stops(lambda song,slot,n:(0,int(slot==1 and n%2),0))

    def test_single_moved_position_does_not_become_new_stationary_anchor(self):
        self.check_stops(lambda song,slot,n:(0,0,int(slot==1 and n>25)))

    def test_environment_opt_in_does_not_disable_motion_veto(self):
        self.check_stops(lambda song,slot,n:(int(slot==1 and n%2),0,int(slot==1 and n%2)),
                         configured="environment")

    def test_after_adv_save_motion_stops_before_second_key(self):
        committed = [False]
        original = live.app.Recorder.record
        def record(recorder, ob, **kwargs):
            result = original(recorder, ob, **kwargs)
            if ob.slot == 1 and result[0] == "saved":
                committed[0] = True
            return result
        with patch.object(live.app.Recorder, "record", record):
            r = self.execute(offsets=lambda song,slot,n:(
                int(slot==1 and committed[0]), 0, int(slot==1 and committed[0])))
        self.assertTrue(committed[0])
        self.assertEqual(r[:3],(2,0,["RIGHT"]),r[:4])
        self.assertEqual([item[0] for item in r[4]],[0,1])
        self.assertNotEqual(r[3],"count_limit")

    def test_blank_margin_motion_also_requires_fresh_pinned_destination(self):
        # A shorter rendered title away from both physical edges can
        # still have a unique 1px displacement which coarse similarity
        # allows. Clipping risk is not a prerequisite for the motion veto.
        pane = smooth_pane().filter(ImageFilter.GaussianBlur(1.5)).crop((0,0,280,28))
        def picture(song,slot,n,**kwargs):
            im = live.frame(song,slot)
            if song == 0:
                canvas = Image.new("RGB",(380,28),(24,)*3)
                canvas.paste(pane,(46+(n%2 if slot==1 else 0),0))
                x,y,*_ = live.cap.BOXES["title"]
                im.paste(canvas,(x+2,y+3))
            return im
        a,b = [self.collector.detector.observe(picture(0,1,n)) for n in (0,1)]
        self.assertTrue(a.stable_with(b))
        self.assertFalse(any(live.cap._may_scroll(mask) for mask in a.sig.titles))
        self.assertFalse(any(live.cap._may_scroll(mask) for mask in b.sig.titles))
        self.assertEqual(_position_shift(a.sig.titles[0],b.sig.titles[0]),"unique")
        with patch.object(live,"picture",picture):
            for configured in ("argument","none"):
                with self.subTest(configured=configured):
                    r = self.execute(configured=configured)
                    self.assertEqual(r[:3],(1,0,["RIGHT"]),r[:4])
                    self.assertNotEqual(r[3],"count_limit")

    def test_adv_postsave_current_and_final_samples_cannot_send(self):
        pane = smooth_pane().filter(ImageFilter.GaussianBlur(1.5)).crop((0,0,280,28))
        def picture(slot,offset=0):
            im = live.frame(0,slot)
            canvas = Image.new("RGB",(380,28),(24,)*3)
            canvas.paste(pane,(46+offset,0))
            x,y,*_ = live.cap.BOXES["title"]
            im.paste(canvas,(x+2,y+3))
            return self.collector.detector.observe(im)
        sequence = [picture(slot) for slot in range(4)]
        moved = picture(1,1)
        self.assertTrue(sequence[1].stable_with(moved))
        for gate in (1,2,3):
            with self.subTest(gate=gate):
                # Existing driver emits a new acquisition at each call,
                # including both pre-send probes. The guard must protect
                # the same chart from new motion in all three phases.
                def inject(d,ob):
                    if len(d.keys)==1 and len(d.saved)==2 and d.poll_after_save>=gate:
                        return moved
                    return ob
                d = variant_driver.Driver(sequence,self.policy,inject).run(count=1)
                self.assertEqual(d.saved,[0,1])
                self.assertEqual(d.keys,["RIGHT"])
                self.assertNotEqual(d.reason,"count_limit")

    def test_normal_continuous_capture_with_unrelated_argument_or_environment(self):
        for configured in ("argument","environment","none"):
            with self.subTest(configured=configured):
                r = self.execute(configured=configured)
                self.assertEqual(r[:4], (4,0,["RIGHT"]*3,"count_limit"),r[:4])
                self.assertEqual([item[0] for item in r[4]],list(range(4)))


class RealExceptionScope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        variant_driver.ApprovedGates.setUpClass()
        cls.gates = variant_driver.ApprovedGates()
        live.ContinuousCollector.setUpClass()
        cls.detector = live.ContinuousCollector.detector

    def test_still_visible_approved_source_after_down_is_not_new_track(self):
        # Sending one DOWN does not imply instantaneous screen change.
        # Keep the source's last approved NOV visible for several captures;
        # absence of row evidence cannot turn that source into a candidate.
        old = self.gates.lower[0]
        self.assertIsNone(old.sig.row)
        sequence = self.gates.sequence()[:-1] + [
            self.detector.observe(live.frame(1,slot))
            for slot in range(3)]
        seen = [0]
        def inject(d, ob):
            if len(d.keys) == 7 and seen[0] < 5:
                seen[0] += 1
                return old
            return ob
        result = variant_driver.Driver(sequence,self.gates.policy,inject).run()
        self.assertEqual(seen,[5])
        self.assertEqual(result.saved,[0,1,2,3,0,1,2])
        self.assertEqual(result.keys,["RIGHT"]*3+["LEFT"]*3+["DOWN","RIGHT","RIGHT"])
        self.assertEqual(result.reason,"count_limit")

    def test_approved_exception_still_completes_and_return_is_rechecked(self):
        sequence = self.gates.sequence()
        completed = variant_driver.Driver(sequence,self.gates.policy).run()
        self.assertEqual(completed.saved,list(range(4)))
        self.assertEqual(completed.keys,["RIGHT"]*3+["LEFT"]*3+["DOWN"])
        self.assertEqual(completed.reason,"folder_boundary")

        sequence[4] = self.gates.changed(sequence[4])
        stopped = variant_driver.Driver(sequence,self.gates.policy).run()
        self.assertEqual(stopped.saved,list(range(4)))
        self.assertEqual(stopped.keys,["RIGHT"]*3+["LEFT"])
        self.assertIn("difficulty movement",stopped.reason)
