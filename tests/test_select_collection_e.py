"""Independent E comparison and explicit zero-key manual evidence tests.

All scenes are generated. The acquisition clock, sender generation and sequence
are separate from pixels; repeating a cached identity never adds stability.
"""
from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageDraw
from tools import demo_select_propose as demo, select_collection_capture as cap
from tools.select_collection_e import (inspect_frame, ManualCaptureWindow, MethodE,
    down_row_assessment, same_static_selection)
from tools.select_collection_simulate import frame
from tests.test_select_collection_r47 import chart
from tests.test_select_collection_r40 import neighbor
from tests.test_select_collection_r34 import strokes
from tests.test_select_collection_quality import artwork, low, with_center


def move_strip(scene,dy,*,one_row=False):
    # Keep the independently fixed selection border, move only the row
    # content. A one-row edit intentionally lacks a common registration.
    out=scene.copy()
    for y in (867,1046):
        out.paste('black',(568,y,1050,y+7))
    box=(568,1053,1056,1227) if one_row else (568,675,1056,1460)
    shifted=out.crop(box)
    out.paste('black',box)
    out.paste(shifted,(box[0],box[1]+dy))
    for y in (867,1046):
        out.paste(scene.crop((568,y,1050,y+7)),(568,y))
    return out


class MethodETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);demo.calibration(p);cls.cal=cap.load_calibration(p/'calibration.json')
        cls.a=chart(0,0,91);cls.b=chart(1,0,791);cls.c=chart(0,1,531)
        cls.before=neighbor(neighbor(cls.a,cls.b,174),cls.c,348)
        cls.after=neighbor(neighbor(cls.b,cls.a,-174),cls.c,174)
        cls.skip=neighbor(cls.c,cls.b,-174)
        cls.bad=neighbor(cls.after,chart(0,1,829),174)
        cls.art=artwork(697)
        cls.nov=with_center(chart(0,0,51),cls.art)
        cls.adv=with_center(chart(0,1,51),cls.art)
        cls.coarse=with_center(cls.adv,low(cls.art))
        cls.blank=cls.adv.copy()
        cls.blank.paste('black',cap.BOXES['title']);cls.blank.paste('black',cap.BOXES['title_right'])

    def method(self,source,key='DOWN',*,passive=False,up='RIGHT'):
        d=cap.Detector(self.cal);o=d.observe(source)
        self.assertEqual(o.kind,'song',o.reason)
        return MethodE(d,o,key,generation=1,sequence=0,at=0.,t_up=None if passive else .01,
                       passive=passive,source_observation=o,up=up)

    def run_frames(self,source,frames,key='DOWN',*,passive=False,up='RIGHT'):
        e=self.method(source,key,passive=passive,up=up)
        for index,im in enumerate(frames,1):
            at=index*.16
            e.observe(im,generation=1,sequence=index,at=at,now=at)
        return e.finish()

    def test_registered_transition_never_mints_aligned_capture(self):
        for dy in (-5,-3,2,3,5):
            with self.subTest(dy=dy):
                shifted=move_strip(self.after,dy)
                a=down_row_assessment(self.before,shifted)
                self.assertEqual(a['offset'],dy);self.assertEqual(a['outcome'],'transition')
                self.assertTrue(a['common_offset_supported'])
                result=self.run_frames(self.before,[self.before,shifted,self.after,self.after,self.after],passive=True)
                self.assertTrue(result['profiles']['E1500_300']['movement_confirmed'],result)
                self.assertEqual(result['profiles']['E1500_300']['movement_confirmed_at'],.8)
                self.assertIsNone(result['profiles']['E1500_300']['capture_possible_at'])
                pending=self.run_frames(self.before,[shifted]*4,passive=True)
                self.assertFalse(pending['profiles']['E1500_300']['movement_confirmed'])

    def test_true_neighbor_and_jump_conflict_sticky_after_recovery(self):
        for bad in (self.bad,move_strip(self.bad,3),self.skip,move_strip(self.skip,-3)):
            with self.subTest(bad=bad is self.skip):
                result=self.run_frames(self.before,[self.before,bad,self.after,self.after,self.after],passive=True)
                self.assertIsNotNone(result['first_failure'],result)
                self.assertFalse(result['profiles']['E1500_300']['movement_confirmed'])
                self.assertEqual(result['first_failure']['sequence'],2)
        # Row-only shift has disagreeing junctions; it cannot be explained
        # by convenient per-row crop placement.
        result=down_row_assessment(self.before,move_strip(self.after,3,one_row=True))
        self.assertEqual(result['outcome'],'unknown');self.assertIsNone(result['offset'])

    def test_zero_reverse_and_shared_art_need_independent_row_evidence(self):
        reverse_source=neighbor(neighbor(self.before,self.c,-174),self.b,174)
        reverse=neighbor(self.c,self.a,174)
        assessment=down_row_assessment(reverse_source,reverse)
        self.assertEqual(assessment['outcome'],'reverse',assessment)
        normal=down_row_assessment(self.before,self.before)
        self.assertEqual(normal['outcome'],'zero_row')
        # Same chart artwork with distinct generated titles; the independent
        # titles reject competing mappings. A common blank title cannot.
        a,b,c=(chart(0,0,s) for s in (91,791,531))
        src=neighbor(neighbor(a,b,174),c,348);dst=neighbor(neighbor(b,a,-174),c,174)
        shared=neighbor(src,chart(0,0,901),-174)
        self.assertEqual(down_row_assessment(shared,shared)['outcome'],'zero_row')
        self.assertEqual(down_row_assessment(shared,dst)['outcome'],'one_row')
        pos=down_row_assessment(src,dst)
        self.assertEqual(pos['outcome'],'one_row',pos)
        blank=dst.copy()
        for dy in (-174,0,174):blank.paste('black',(648,1002+dy,1056,1044+dy))
        self.assertNotEqual(down_row_assessment(src,blank)['outcome'],'one_row')

    def test_source_slot_readable_conflict_stops_all_profiles(self):
        other=with_center(chart(0,0,204),self.art)
        for echo,accepted in ((other,False),(self.nov,True)):
            result=self.run_frames(self.nov,[echo]+[self.adv]*4,key='RIGHT')
            for profile in result['profiles'].values():
                self.assertEqual(profile['continue_candidate'],accepted)
                self.assertEqual(profile['capture_possible_at'] is not None,accepted)
                self.assertEqual(profile['next_key_permission'],'not_authorized')

    def test_passive_position_without_capture_quality(self):
        dst=with_center(self.b,low(self.art))
        src=neighbor(neighbor(self.a,dst,174),self.c,348)
        after=neighbor(neighbor(dst,self.a,-174),self.c,174)
        for frames,confirmed in (([after],False),([after]*4,True),([after]*4+[src],False)):
            result=self.run_frames(src,frames,passive=True)
            self.assertIsNone(result['quality_at'])
            for profile in result['profiles'].values():
                self.assertEqual(profile['movement_confirmed'],confirmed)
                self.assertIsNone(profile['capture_possible_at'])
                self.assertFalse(profile['continue_candidate'])

    def test_native_texture_and_generated_interpolation(self):
        import numpy as np
        from tools.select_collection_e import _sharpness
        y,x=np.indices((344,344))
        texture=7*(np.sin(1.5*x+.1*y)+np.cos(.7*y-.1*x))
        art=Image.fromarray(np.clip(np.asarray(self.art)+texture[:,:,None],0,255).astype('uint8'))
        self.assertTrue(_sharpness(art)[0])
        for size in (86,114,172,240):
            with self.subTest(size=size):
                self.assertFalse(_sharpness(low(art,size))[0])
        d=cap.Detector(self.cal)
        window=ManualCaptureWindow(d)
        for i,center in enumerate([low(art)]*3+[art]*3,1):
            accepted=window.observe(with_center(self.adv,center),generation=1,sequence=i,at=i*.16,now=i*.16)
            self.assertEqual(accepted is not None,i==6)
            if i==4:
                self.assertEqual(window.latest.quality['direction'],'refinement')
                self.assertEqual(window.count,1)

    def test_lower_jacket_overlay_is_not_refinement_or_a_pinned_match(self):
        art=self.art.copy()
        art.paste('black',(100,270,130,300))
        edited=with_center(self.adv,art)
        d=cap.Detector(self.cal)
        self.assertFalse(same_static_selection(inspect_frame(d,self.adv),inspect_frame(d,edited)))
        result=self.run_frames(self.nov,[self.adv,edited]+[self.adv]*4,key='RIGHT')
        self.assertEqual(result['first_failure']['reason'],'refinement_unverified')
        self.assertFalse(any(p['continue_candidate'] for p in result['profiles'].values()))

    def test_quantized_bilinear_fit_requires_consistent_rgb_values(self):
        from PIL import ImageFilter
        from tools.select_collection_e import _sharpness
        native=artwork(123).filter(ImageFilter.GaussianBlur(.9))
        self.assertTrue(_sharpness(native)[0])
        for size in (240,256,272):
            with self.subTest(size=size):
                accepted,detail=_sharpness(low(native,size))
                self.assertFalse(accepted)
                self.assertEqual(detail['bilinear_source_height'],size)

    def test_full_jacket_resampling_uses_crop_origin(self):
        from PIL import ImageFilter
        from tools.select_collection_e import _sharpness
        jacket=Image.new('RGB',(384,384),'white')
        jacket.paste(artwork(123).filter(ImageFilter.GaussianBlur(.9)),(20,20))
        self.assertTrue(_sharpness(jacket.crop(cap._RECAPTURE_CENTER))[0])
        for size,method in ((268,Image.Resampling.BILINEAR),(280,Image.Resampling.BILINEAR),
                            (248,Image.Resampling.BICUBIC),(256,Image.Resampling.BICUBIC)):
            with self.subTest(size=size,method=method):
                reduced=jacket.resize((size,size),Image.Resampling.BOX)
                center=reduced.resize(jacket.size,method).crop(cap._RECAPTURE_CENTER)
                accepted,quality=_sharpness(center)
                self.assertFalse(accepted)
                self.assertEqual(quality['resampling_fit'],
                                 dict(source_height=size,output_height=384,crop_top=20,
                                      kernel=method.name.lower()))

    def test_readable_source_structure_cannot_be_redeemed(self):
        before=neighbor(self.nov,self.b,174)
        target=neighbor(self.adv,self.b,174)
        levels=before.copy()
        levels.paste(demo.levels_image((3,8,15,17),'nov'),cap.BOXES['levels'])
        destination=target.copy()
        destination.paste(demo.levels_image((3,8,14,18),'adv'),cap.BOXES['levels'])
        changed=neighbor(before,chart(1,0,829),174)
        for dy in (0,-3,3):
            for image,reason in ((before,None),(levels,'source_levels_changed'),
                                 (destination,'destination_levels_changed'),
                                 (changed,'retained_neighbor_conflict')):
                with self.subTest(dy=dy,reason=reason):
                    e=self.method(before,key='RIGHT')
                    echo=move_strip(image,dy) if dy else image
                    # Arrive at 375 ms, inside even the shortest profile.
                    for i,im in enumerate([before,echo]+[target]*4,1):
                        e.observe(im,generation=1,sequence=i,at=i*.125,now=i*.125,variant_approved=True)
                    result=e.finish()
                    if reason:
                        self.assertIsNotNone(result['first_failure'])
                        self.assertEqual(result['first_failure']['sequence'],2)
                        self.assertEqual(result['first_failure']['at'],.25)
                        self.assertEqual(result['first_failure']['reason'],reason)
                    else:
                        self.assertIsNone(result['first_failure'])
                    for profile in result['profiles'].values():
                        self.assertEqual(profile['capture_possible_at'] is not None,reason is None)
                        self.assertEqual(profile['continue_candidate'],reason is None)
                        self.assertEqual(profile['next_key_permission'],'not_authorized')

    def test_passive_final_processing_deadline_is_independent_of_freshness(self):
        for end,reason in ((5.,None),(5.001,'operation_limit'),
                           (5.3,'acquisition_identity_or_freshness_unverified')):
            with self.subTest(end=end):
                flow=self.method(self.before,passive=True)
                for i in range(1,21):
                    at=i*.245
                    flow.observe(self.after,generation=1,sequence=i,at=at,now=end if i==20 else at)
                result=flow.finish()
                if reason:
                    self.assertEqual(result['first_failure']['reason'],reason)
                    self.assertEqual(result['first_failure']['sequence'],20)
                else:
                    self.assertIsNone(result['first_failure'])
                for profile in result['profiles'].values():
                    self.assertEqual(profile['movement_confirmed'],reason is None)
                    self.assertIsNone(profile['capture_possible_at'])
                    self.assertFalse(profile['continue_candidate'])
                    self.assertEqual(profile['next_key_permission'],'not_authorized')

    def test_passive_normalization_matches_raw_readout(self):
        from PIL import ImageOps
        from tools.select_collection_e import PassivePixels
        from tools.select_collection_shadow import local_evidence
        from tools.select_collection_route import Point
        for angle,flip,size in ((0,False,cap.SIZE),(90,True,(810,1440)),(180,False,(900,1600))):
            with self.subTest(angle=angle,flip=flip):
                def encode(im):
                    out=im.resize(size)
                    if angle:
                        out=out.transpose(cap.TURN[360-angle])
                    return ImageOps.flip(out) if flip else out
                d=cap.Detector(self.cal,rotate=str(angle),flip_y=flip)
                # Isolate normalization from digit OCR after rescaling.
                source=cap.Detector(self.cal).observe(self.before)
                geometry=d.observe(encode(self.before)).geometry
                self.assertIsNotNone(geometry)
                point=replace(Point.from_observation(source),geometry=geometry,row_stable=True)
                raw=encode(move_strip(self.after,3))
                frame=Image.new('RGB',(raw.width+20,raw.height+20))
                frame.paste(raw,(10,10))
                selected=cap.apply_region(frame,(10,10,*raw.size))
                packed=PassivePixels.capture(d,selected,point.geometry)
                self.assertEqual(local_evidence(d,raw,point,'DOWN').as_dict(),
                                 local_evidence(d,packed,point,'DOWN').as_dict())
                a,b=(inspect_frame(d,image,point.geometry) for image in (raw,packed))
                self.assertEqual((a.kind,a.offset,a.boundaries),(b.kind,b.offset,b.boundaries))
                for name in cap.BOXES:
                    self.assertEqual(a.parts[name].tobytes(),b.parts[name].tobytes())

    def test_passive_active_and_record_only_share_budget(self):
        from types import SimpleNamespace
        from tools.select_collection import Sample
        from tools.select_collection_route import Point
        from tools.select_collection_shadow_replay import ComparisonSession, MAX_PIXELS_BYTES
        d=cap.Detector(self.cal)
        ob=d.observe(self.before)
        witness=SimpleNamespace(key='DOWN',generation=1,sequence=0,at=0.,
                                source=replace(Point.from_observation(ob),row_stable=True),source_panes=None)
        s=ComparisonSession(d,None)
        s.start_passive(witness,'RIGHT',ob)
        s.passive_start=0.
        frame=self.after.copy()
        for seq in range(1,102):
            frame.putpixel((544,710),(seq,40,50))
            sm=Sample(frame,1,seq,seq*.049,sender_new=True)
            if seq<=85:
                s.poll(sm,sm.at)
                if seq==1:
                    s.observe(sm,ob,sm.at)
                    self.assertIsNone(s.frames[0].sample.image)
                    self.assertIsNone(s.frames[0].observation.parts)
                    self.assertIsNotNone(ob.parts)
                if seq==85:
                    s.observe_passive_record_only(sm,None,sm.at)
            else:
                s.observe_passive_record_only(sm,None,sm.at)
        self.assertEqual((len(s.frames),len(s.post_frames),s.post_cached),(85,16,1))
        self.assertLess(s.pixels_bytes+s.post_bytes,MAX_PIXELS_BYTES)
        self.assertEqual(s.frames[0].image.restore().getpixel((544,710)),(1,40,50))
        s.observe_passive_record_only(replace(sm,sequence=102,at=5.),None,5.)
        self.assertTrue(s.post_gap)
        self.assertEqual(s.post_dropped,1)
        self.assertFalse(s.gap)

    def test_horizontal_tab_starts_quality_wait_and_refinement_new_window(self):
        normal=self.run_frames(self.nov,[self.adv]*5,key='RIGHT')
        p=normal['profiles']['E400_300'];self.assertTrue(p['movement_confirmed'],normal)
        self.assertEqual(p['capture_possible_at'],.48);self.assertTrue(p['continue_candidate'])
        self.assertEqual(p['next_key_permission'],'not_authorized')
        coarse=self.run_frames(self.nov,[self.coarse]*5,key='RIGHT')
        self.assertFalse(coarse['profiles']['E400_300']['movement_confirmed'])
        self.assertEqual(coarse['first_change_at'],.16)
        refined=self.run_frames(self.nov,[self.coarse,self.coarse,self.adv,self.adv,self.adv],key='RIGHT')
        self.assertEqual(refined['profiles']['E400_300']['capture_possible_at'],.8)
        rev=self.run_frames(self.nov,[self.adv]*3+[self.coarse,self.adv,self.adv],key='RIGHT')
        self.assertEqual(rev['first_failure']['reason'],'quality_regression')
        self.assertIsNone(rev['profiles']['E400_300']['capture_possible_at'])

    def test_blank_title_can_capture_but_not_authorize_continuation(self):
        r=self.run_frames(self.nov,[self.blank]*5,key='RIGHT')
        p=r['profiles']['E400_300']
        self.assertTrue(p['movement_confirmed']);self.assertEqual(p['linkage'],'manual_link_required')
        self.assertIsNotNone(p['capture_possible_at']);self.assertFalse(p['continue_candidate'])
        self.assertEqual(p['next_key_permission'],'not_authorized')
        # Retained independent neighboring rows support position, separate
        # from missing titles. Neither can authorize a real key.
        source=neighbor(neighbor(self.nov,self.b,-174),self.c,174)
        target=neighbor(neighbor(self.blank,self.b,-174),self.c,174)
        p=self.run_frames(source,[target]*4,key='RIGHT')['profiles']['E400_300']
        self.assertTrue(p['movement_confirmed']);self.assertTrue(p['continue_candidate'])

    def test_folder_badges_and_art_mixture_are_not_capture(self):
        folder=frame(1,0,folder=True)
        mixed=self.adv.copy();mixed.paste(chart(1,0,22).crop((578,884,724,972)),(578,884))
        f=inspect_frame(cap.Detector(self.cal),mixed)
        self.assertFalse(f.eligible);self.assertEqual(f.reason,'left_right_art_mixed_or_unverified')
        p=self.run_frames(self.nov,[folder]*4,key='RIGHT')['profiles']['E400_300']
        self.assertFalse(p['movement_confirmed']);self.assertEqual(p['status'],'folder_boundary')
        wrong=self.adv.copy();wrong.paste(self.nov.crop(cap.BOXES['difficulty']),cap.BOXES['difficulty'])
        r=self.run_frames(self.nov,[wrong,wrong,self.adv,self.adv,self.adv],key='RIGHT')
        self.assertEqual(r['first_failure']['reason'],'persistent_badge_conflict')
        # Dark/covered UI or absent digit evidence is not a playable chart.
        blocked=self.adv.copy();blocked.paste('black',cap.BOXES['levels'])
        self.assertFalse(inspect_frame(cap.Detector(self.cal),blocked).eligible)

    def test_new_publication_only_and_late_contradiction(self):
        e=self.method(self.nov,'RIGHT')
        for at,seq in ((.16,1),(.16,1),(.16,1),(.32,2)):
            e.observe(self.adv,generation=1,sequence=seq,at=at,now=at)
        self.assertFalse(e.finish()['profiles']['E400_200']['movement_confirmed']);self.assertEqual(e.cached,2)
        e.observe(self.adv,generation=1,sequence=3,at=.48,now=.48)
        self.assertTrue(e.finish()['profiles']['E400_300']['movement_confirmed'])
        e.observe(self.nov,generation=1,sequence=4,at=.64,now=.64)
        self.assertFalse(e.finish()['profiles']['E400_300']['movement_confirmed'])
        self.assertEqual(e.finish()['first_failure']['reason'],'source_slot_returned')
        for args in (dict(generation=2,sequence=2,at=.32,now=.32),
                     dict(generation=1,sequence=0,at=.32,now=.32),
                     dict(generation=1,sequence=2,at=.32,now=.68),
                     dict(generation=1,sequence=2,at=.60,now=.60)):
            e=self.method(self.nov,'RIGHT');e.observe(self.adv,generation=1,sequence=1,at=.16,now=.16)
            e.observe(self.adv,**args);self.assertIsNotNone(e.finish()['first_failure'])

    def test_record_only_suffix_does_not_change_ad_report(self):
        from types import SimpleNamespace
        from tools.select_collection import Sample
        from tools.select_collection_route import Point
        from tools.select_collection_shadow_replay import ComparisonSession
        def run(extended, *, conflict=None, stall=0.):
            d=cap.Detector(self.cal);ob=d.observe(self.before)
            witness=SimpleNamespace(key='DOWN',generation=1,sequence=0,at=0.,
                                    source=replace(Point.from_observation(ob),row_stable=True),source_panes=None)
            s=ComparisonSession(d,None);s.start_passive(witness,'RIGHT',ob);s.passive_start=0.
            s.set_source_pixels(self.before,ob.geometry)
            shifted=move_strip(self.after,3)
            for i,im in enumerate((self.before,shifted),1):
                sm=Sample(im,1,i,i*.16,sender_new=True);s.poll(sm,sm.at);s.observe(sm,d.observe(im),sm.at)
            if extended:
                for i in range(3,3+extended):
                    frame=self.bad if i==conflict else self.after
                    sm=Sample(frame,1,i,.32+(i-2)*.05,sender_new=True)
                    s.observe_passive_record_only(sm,None,sm.at)
                s.passive_recorded_until=sm.at+stall
                s.passive_record_stop_reason='passive_recording_deadline'
            return s.finish(lambda *_:None,'passive row contradiction',observed_until=.32)
        prefix,extended=run(0),run(84)
        for name in ('profiles','frames','local_counts','observation_count','observed_until','stopped_at','first_failure'):
            self.assertEqual(prefix[name],extended[name],name)
        self.assertFalse(prefix['method_e']['profiles']['E1500_300']['movement_confirmed'])
        e=extended['method_e'];self.assertEqual(e['record_only_retained'],84)
        self.assertEqual(e['record_only_dropped'],0)
        self.assertEqual(e['record_only_images'],1)
        self.assertEqual(e['record_only_evaluated'],84)
        self.assertLess(e['record_only_bytes'],2*1024**2)
        stalled=run(10,stall=.5)['method_e']['profiles']['E1500_300']
        self.assertEqual(stalled['status'],'observation_incomplete')
        self.assertFalse(stalled['movement_confirmed'])
        for index in (40,86):
            failed=run(84,conflict=index)['method_e']
            self.assertEqual(failed['first_failure']['sequence'],index)
            self.assertFalse(failed['profiles']['E1500_300']['movement_confirmed'])
        self.assertTrue(e['profiles']['E1500_300']['movement_confirmed'],e)
        self.assertIsNone(e['profiles']['E1500_300']['capture_possible_at'])
        self.assertAlmostEqual(e['recorded_until'],4.52)
        self.assertIsNotNone(e['frames'][0]['right_vs_source'])

    def test_badge_reference_outside_and_readable_conflict_separate(self):
        from tools.select_propose_image import _right_feature
        reduced=dict(self.cal,right={k:v for k,v in self.cal['right'].items() if k[1]!=8})
        reduced['right']['adv',11]=[_right_feature(demo.difficulty_image('adv',11))]
        d=cap.Detector(reduced);source=d.observe(self.nov)
        self.assertEqual(source.kind,'song')
        f=inspect_frame(d,self.adv)
        self.assertEqual(f.badge['coverage']['level']['coverage_status'],'outside_calibration')
        self.assertEqual(f.badge['status'],'unverified');self.assertTrue(f.eligible)
        e=MethodE(d,source,'RIGHT',generation=1,sequence=0,at=0.,t_up=.01,source_observation=source)
        for i in range(1,4):e.observe(self.adv,generation=1,sequence=i,at=i*.16,now=i*.16)
        r=e.finish();self.assertTrue(r['profiles']['E400_300']['movement_confirmed'])
        self.assertEqual(r['frames'][0]['right_badge_diagnostic']['status'],'outside_calibration')
        # Outside coverage must not erase positive slot contradiction.
        wrong=self.adv.copy();wrong.paste(self.nov.crop(cap.BOXES['difficulty']),cap.BOXES['difficulty'])
        self.assertFalse(inspect_frame(d,wrong).eligible)

    def test_release_origin_is_not_pre_send_processing_interval(self):
        d=cap.Detector(self.cal);ob=d.observe(self.nov)
        e=MethodE(d,ob,'RIGHT',generation=1,sequence=0,at=0.,t_up=.265,source_observation=ob)
        for i,at in enumerate((.468,.625,.800),1):e.observe(self.adv,generation=1,sequence=i,at=at,now=at)
        r=e.finish();self.assertIsNone(r['first_failure'],r['first_failure'])
        self.assertEqual(r['profiles']['E400_300']['capture_possible_at'],.8)
        self.assertEqual(r['first_change_at'],.468)
        # Later .401 gap remains unsafe; no extension/retry.
        e.observe(self.adv,generation=1,sequence=4,at=1.201,now=1.201)
        self.assertIsNotNone(e.finish()['first_failure'])

    def test_manual_gate_same_frame_original_parts_and_provenance(self):
        d=cap.Detector(self.cal);window=ManualCaptureWindow(d)
        for n in range(1,4):
            at=n*.16;e=window.observe(self.blank,generation=1,sequence=n,at=at,now=at)
        self.assertIs(window.accepted,e);self.assertTrue(e.eligible);self.assertFalse(e.identity_ready)
        self.assertEqual(window.count,3);self.assertEqual(window.start,.16);self.assertEqual(window.last,.48)
        self.assertEqual({k:im.tobytes() for k,im in e.parts.items()},{k:im.tobytes() for k,im in cap.crops(self.blank).items()})
        self.assertTrue(same_static_selection(e,inspect_frame(d,self.adv)))
        self.assertFalse(same_static_selection(e,inspect_frame(d,self.nov)))
        self.assertIsNone(window.observe(self.blank,generation=1,sequence=3,at=.48,now=.48));self.assertIsNone(window.accepted)
        for n in range(4,7):
            at=n*.16;window.observe(self.coarse,generation=1,sequence=n,at=at,now=at)
        self.assertTrue(window.failed);self.assertEqual(window.reason,'quality_regression')

    def test_independent_long_panes_and_missing_phase_do_not_require_common_still(self):
        strips=(strokes(451,380,28,long=True),strokes(573,380,28,long=True),strokes(761,408,30,long=True))
        def phases(im,offsets,blank=False):
            f=im.copy()
            for i,(x,y,w,h) in enumerate(((150,915,380,28),(150,947,380,28),(648,1007,408,30))):
                if blank and i==1:f.paste('black',(x,y,x+w,y+h))
                else:f.paste(strips[i].crop((offsets[i],0,offsets[i]+w,h)),(x,y))
            return f
        src=phases(self.nov,(0,0,0))
        frames=[phases(self.adv,o,blank=i==3) for i,o in enumerate(((2,0,4),(6,3,4),(10,6,8),(14,9,12),(18,12,12)))]
        result=self.run_frames(src,frames,key='RIGHT')
        p=result['profiles']['E400_300']
        self.assertTrue(p['movement_confirmed'],result['first_failure'])
        self.assertTrue(any(any(v not in (None,0) for v in f.get('pane_motion',())) for f in result['frames']))
        self.assertEqual(p['next_key_permission'],'not_authorized')  # independently linked scrolling panes can corroborate position

    def test_internal_changed_glyph_common_shift_is_not_redeemed(self):
        bad=self.after.copy()
        # Change one interior stroke in a retained row with both flanks still
        # visible. The whole title stays mostly similar.
        box=(648+70,1007+174,648+87,1037+174)
        bad.paste((28,28,28),box)
        ImageDraw.Draw(bad).rectangle((box[0]+1,box[1]+2,box[0]+14,box[1]+5),fill=(245,245,245))
        aligned=down_row_assessment(self.before,bad)
        self.assertEqual(aligned['outcome'],'contradiction',aligned)
        r=self.run_frames(self.before,[move_strip(bad,3),self.after,self.after,self.after],passive=True)
        self.assertEqual(r['first_failure']['reason'],'mapped_row_readable_title_conflict')

    def test_reverse_direction_three_slots_and_same_level(self):
        source=chart(1,2,271);target=chart(1,1,271)
        r=self.run_frames(source,[target]*4,key='RIGHT',up='LEFT')
        self.assertTrue(r['profiles']['E400_300']['movement_confirmed'])
        self.assertIsNone(inspect_frame(cap.Detector(self.cal),target).levels[3])
        wrong=chart(1,0,271)
        r=self.run_frames(source,[wrong,target,target,target],key='RIGHT',up='LEFT')
        self.assertEqual(r['first_failure']['reason'],'unexpected_difficulty')


if __name__=='__main__':unittest.main()
