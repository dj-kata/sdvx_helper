"""Independent synthetic comparison facts and local-pixel checks.

No game, capture persistence or key adapter. Synthetic Proof records stand in
for the independently tested strict route replay; this tests only comparison
model gates, not the correctness of those supplied route proofs.
"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from tools import demo_select_propose as demo
from tools import select_collection_capture as cap
from tools.select_collection_route import Point
from tools.select_collection_shadow import (
    EvidenceTracker, LocalEvidence, Proof, PROFILES, ShadowComparison,
    ShadowFrame, local_evidence,
)
from tools.select_collection_simulate import frame
from tests.test_select_collection_r34 import scene
from tests.test_select_collection_r40 import neighbor
from tests import test_select_collection_reset_quality as reset_quality


def proof(*, ready=True, capture=False, candidate=True, identity="destination",
          contradiction=None):
    return Proof(candidate=candidate, detail_ready=ready, quality_ready=ready,
                 identity_ready=ready, guards_ready=ready, duplicate_clear=ready,
                 stable_identity=identity if ready else None, capture=capture,
                 contradiction=contradiction)


def feed(model, seq, at, local="candidate", *, ready=True, capture=False,
         processed_at=None, proofs=None, contradiction=None, gap_verified=True):
    if proofs is None:
        proofs = {name: proof(ready=ready, capture=capture) for name in PROFILES}
    model.observe(ShadowFrame(model.generation, seq, at, LocalEvidence(local),
                              processed_at=processed_at, proofs=proofs,
                              contradiction=contradiction, gap_verified=gap_verified))


class ComparisonFacts(TestCase):
    def model(self, start=0., up=.20, *, passive=False):
        return ShadowComparison("DOWN", 1, 1, start, None if passive else start+up,
                                passive=passive, passive_start=start+.05 if passive else None)

    def test_local_candidate_before_detail_and_strict_final_gate(self):
        m = self.model()
        feed(m, 2, .28, ready=False, proofs={n: proof(ready=False,candidate=False) for n in PROFILES})
        feed(m, 3, .39, ready=True)
        feed(m, 4, .49, ready=True)
        boundary = .39 + .20
        feed(m, 5, boundary, ready=True)
        r = m.finish()["profiles"]
        self.assertEqual(r["B"]["candidate_at"], .39)
        self.assertEqual(r["C200"]["candidate_at"], .28)
        self.assertEqual(r["C200"]["detail_ready_at"], .39)
        self.assertEqual(r["C200"]["stable_complete_at"], boundary)
        self.assertIsNone(r["C200"]["capture_possible_at"])
        feed(m, 6, .70, capture=True)
        r = m.finish()["profiles"]
        self.assertEqual(r["C300"]["capture_possible_at"], .70)
        self.assertEqual(r["C200"]["capture_possible_at"], .70)

    def test_early_local_but_late_full_can_distinguish_B_and_C(self):
        m = self.model()
        absent = {n:proof(ready=False,candidate=False) for n in PROFILES}
        for seq, t in enumerate((.30,.45,.60),2):
            feed(m,seq,t,ready=False,proofs=absent)
        for seq,t in enumerate((.75,.90,1.05),5):
            feed(m,seq,t,capture=True)
        r=m.finish()["profiles"]
        self.assertIsNone(r["B"]["candidate_at"])
        self.assertEqual(r["B"]["capture_possible_at"],.75)
        self.assertEqual(r["C300"]["candidate_at"], .30)
        self.assertEqual(r["C300"]["capture_possible_at"],1.05)

    def test_B_legacy_capture_fallback_is_not_verified_movement(self):
        m=self.model()
        absent={n:proof(candidate=False,ready=False) for n in PROFILES}
        feed(m,2,.30,"source_echo",proofs=absent)
        feed(m,3,.50,"unknown",proofs=absent)
        pp={n:proof(candidate=False,ready=True,capture=True) for n in PROFILES}
        feed(m,4,.70,"unknown",proofs=pp)
        r=m.finish()["profiles"]
        self.assertIsNone(r["B"]["candidate_at"])
        self.assertEqual(r["B"]["status"],"capture_possible")
        self.assertIsNone(r["C200"]["capture_possible_at"])

    def test_B_stability_fields_from_strict_replay(self):
        m=self.model()
        pp={"B":replace(proof(capture=True),stable_started_at=.25,
                        stable_completed_at=.33,stable_frames=3)}
        feed(m,2,.35,proofs=pp)
        r=m.finish()["profiles"]["B"]
        self.assertEqual(r["stable_start_at"],.25)
        self.assertEqual(r["stable_complete_at"],.33)
        self.assertEqual(r["stable_frames"],3)

    def test_capture_milestones_survive_extra_frames_but_veto_is_sticky(self):
        m=self.model()
        feed(m,2,.30)
        feed(m,3,.40)
        feed(m,4,.55,capture=True)
        before=m.finish()["profiles"]["C200"]
        feed(m,5,.65,proofs={n:Proof(reason="hypothetical_route_completed") for n in PROFILES})
        after=m.finish()["profiles"]["C200"]
        for key in ("stable_start_at","stable_complete_at","stable_frames","capture_possible_at"):
            self.assertEqual(after[key],before[key])
        self.assertEqual(after["reason"],"strict_route_capture")
        feed(m,6,.75,"skip")
        final=m.finish()["profiles"]["C200"]
        self.assertEqual(final["status"],"stopped")
        self.assertEqual(final["first_failure"]["sequence"],6)
        self.assertEqual(final["stable_complete_at"],before["stable_complete_at"])
        self.assertIsNone(final["capture_possible_at"])
        self.assertEqual(final["provisional_capture_at"],before["capture_possible_at"])

    def test_minimum_three_distinct_acquisitions_and_mixed_restart(self):
        m=self.model()
        feed(m,2,.3)
        feed(m,2,.3)
        feed(m,3,.45,"mixed")
        feed(m,4,.55,capture=True)
        feed(m,5,.75,capture=True)
        self.assertIsNone(m.finish()["profiles"]["C200"]["capture_possible_at"])
        feed(m,6,.85,capture=True)
        r=m.finish()["profiles"]["C200"]
        self.assertEqual(r["stable_start_at"],.55)
        self.assertEqual(r["stable_frames"],3)
        self.assertEqual(r["capture_possible_at"],.85)
        self.assertEqual(m.cached,1)
        summary=m.finish()
        self.assertEqual(summary["first_local_change"]["sequence"],2)
        self.assertEqual([event["sequence"] for event in summary["events"]],[2,3,4,5,6])

    def test_changed_stable_identity_cannot_compose_partial_windows(self):
        m=self.model()
        feed(m,2,.3)
        feed(m,3,.4)
        changed={n:proof(identity="other",capture=True) for n in PROFILES}
        feed(m,4,.5,proofs=changed)
        feed(m,5,.7,proofs=changed)
        r=m.finish()["profiles"]["C200"]
        self.assertIsNone(r["capture_possible_at"])
        self.assertEqual(r["stable_frames"],2)

    def test_latched_local_and_legacy_vetoes_are_independent(self):
        m=self.model()
        feed(m,2,.3)
        feed(m,3,.4,"skip")
        feed(m,4,.5,capture=True)
        feed(m,5,.7,capture=True)
        r=m.finish()["profiles"]
        self.assertEqual(r["B"]["status"],"capture_possible")
        self.assertEqual(m.finish()["first_local_failure"]["sequence"],3)
        for name in PROFILES:
            if name!="B":
                self.assertEqual(r[name]["status"],"stopped")
                self.assertEqual(r[name]["first_failure"]["at"],.4)
                self.assertIsNone(r[name]["capture_possible_at"])

    def test_strict_profile_rejection_never_erased_by_later_proof(self):
        m=self.model()
        feed(m,2,.3,proofs={"B":proof(contradiction="legacy_hold"),
                           "C200":proof(contradiction="strict_row_veto")})
        for seq,at in enumerate((.4,.5,.4+.3),3):
            feed(m,seq,at,capture=True)
        r=m.finish()["profiles"]
        self.assertEqual(r["B"]["first_failure"]["reason"],"legacy_hold")
        self.assertEqual(r["C200"]["first_failure"]["reason"],"strict_row_veto")
        self.assertEqual(r["C300"]["status"],"capture_possible")

    def test_ordinary_local_fallback_requires_complete_route_candidate(self):
        m=self.model()
        absent={n:proof(ready=False,candidate=False) for n in PROFILES}
        feed(m,2,.3,"fallback",proofs=absent)
        self.assertIsNone(m.finish()["profiles"]["C200"]["candidate_at"])
        feed(m,3,.4,"fallback",capture=True)
        feed(m,4,.5,"fallback",capture=True)
        feed(m,5,.7,"fallback",capture=True)
        self.assertEqual(m.finish()["profiles"]["C200"]["capture_possible_at"],.7)

    def test_gap_is_not_refreshed_by_duplicate_and_B_uses_its_own_rule(self):
        m=self.model(up=.05)
        feed(m,2,.10)
        feed(m,2,.10)
        feed(m,3,.501,capture=True)
        r=m.finish()["profiles"]
        self.assertEqual(r["C200"]["first_failure"]["reason"],"acquisition_continuity_unverified")
        self.assertIsNone(r["B"]["first_failure"])

    def test_receipt_generation_and_monotonic_fail_closed(self):
        for up in (None,float("nan"),-.1):
            m=ShadowComparison("DOWN",1,1,0.,up)
            feed(m,2,.25,capture=True)
            result=m.finish()
            self.assertEqual(result["profiles"]["B"]["status"],"stopped")
            json.dumps(result,allow_nan=False)
        m=self.model()
        feed(m,2,.3)
        m.observe(ShadowFrame(2,3,.4,LocalEvidence("candidate")))
        feed(m,4,.5,capture=True)
        self.assertEqual(m.finish()["profiles"]["C200"]["first_failure"]["reason"],
                         "acquisition_identity_unverified")
        m=self.model()
        feed(m,2,.3)
        feed(m,2,.31)
        self.assertEqual(m.finish()["profiles"]["B"]["status"],"stopped")

    def test_capture_freshness_349_350_351_without_rounding(self):
        for origin in (0.,10.,500.):
            for delta in (.349,.350,.351):
                with self.subTest(origin=origin,delta=delta):
                    m=self.model(origin,.1)
                    feed(m,2,origin+.2)
                    feed(m,3,origin+.3)
                    at=origin+.45
                    feed(m,4,at,capture=True,processed_at=at+delta)
                    r=m.finish()["profiles"]
                    self.assertEqual(r["C200"]["capture_possible_at"] is not None,delta<=.350)
                    self.assertEqual(r["B"]["capture_possible_at"] is not None,delta<=.350)

    def test_candidate_boundaries_399_400_401_original_origin(self):
        for base in (0.,10.,500.):
            for delta in (.399,.400,.401,.406):
                m=self.model(base,.10)
                start=base+.10
                feed(m,2,start+.10,"source_echo",ready=False,
                     proofs={n:proof(ready=False,candidate=False) for n in PROFILES})
                feed(m,3,start+.25,"source_echo",ready=False,
                     proofs={n:proof(ready=False,candidate=False) for n in PROFILES})
                feed(m,4,start+delta)
                r=m.finish()["profiles"]
                self.assertEqual(r["C200"]["candidate_at"] is not None,delta<=.4)
                self.assertEqual(r["B"]["candidate_at"] is not None,delta<=.4)
                self.assertIsNotNone(r["D1000_200"]["candidate_at"])

    def test_five_second_boundary_and_capture_age_at_boundary(self):
        for delta,expected in ((4.999,True),(5.,True),(5.001,False)):
            m=self.model(up=.05)
            origin=.05
            for seq in range(2,19):
                feed(m,seq,origin+(seq-1)*.25,ready=False,
                     proofs={n:proof(ready=False,candidate=True) for n in PROFILES})
            feed(m,19,origin+4.5)
            feed(m,20,origin+4.75)
            feed(m,21,origin+delta,capture=True)
            for name in PROFILES:
                self.assertEqual(m.finish()["profiles"][name]["status"]=="capture_possible",expected)
        m=self.model(up=.05)
        for seq in range(2,21):
            feed(m,seq,.05+(seq-1)*.25)
        feed(m,21,5.05,capture=True,processed_at=5.051)
        self.assertIsNone(m.finish()["profiles"]["C200"]["capture_possible_at"])

    def test_exact_settle_threshold_no_nextafter_early_authorization(self):
        from math import nextafter, inf
        for base in (0.,10.,500.):
            m=self.model(base,.10)
            first=base+.20
            feed(m,2,first,capture=True)
            feed(m,3,first+.10,capture=True)
            threshold=first+.20
            feed(m,4,nextafter(threshold,-inf),capture=True)
            self.assertIsNone(m.finish()["profiles"]["C200"]["capture_possible_at"])
            feed(m,5,threshold,capture=True)
            self.assertEqual(m.finish()["profiles"]["C200"]["capture_possible_at"],threshold)

    def test_passive_has_no_t_up_or_auto_capture_even_after_reaction_delay(self):
        m=self.model(passive=True)
        feed(m,2,.30,"source_echo",ready=False)
        feed(m,3,.53,"source_echo",ready=False)
        feed(m,4,.76,"candidate",capture=True)
        feed(m,5,.99,"candidate",capture=True)
        feed(m,6,1.21,"candidate",capture=True)
        s=m.finish()
        self.assertTrue(s["passive"])
        self.assertIsNone(s["t_up"])
        self.assertEqual(s["profiles"]["D1000_300"]["candidate_at"],.76)
        self.assertEqual(s["profiles"]["D1000_300"]["status"],"observation_only")
        self.assertIsNone(s["profiles"]["D1000_300"]["capture_possible_at"])
        self.assertIsNone(s["profiles"]["D1000_300"]["arrival_deadline"])

    def test_stop_wall_time_does_not_create_observation_extent(self):
        m=self.model()
        feed(m,2,.3,"unknown",ready=False,
             proofs={n:proof(ready=False,candidate=False) for n in PROFILES})
        result=m.finish(observed_until=5.,stop_reason="F9")
        self.assertEqual(result["observed_until"],.3)
        self.assertEqual(result["stopped_at"],5.)
        self.assertEqual(result["profiles"]["D1500_200"]["status"],"observation_unavailable")


class LocalPixelEvidence(TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);demo.calibration(p)
            cls.detector=cap.Detector(cap.load_calibration(p/"calibration.json"))

    def source(self, image):
        ob=self.detector.observe(image)
        self.assertEqual(ob.kind,"song",ob.reason)
        return replace(Point.from_observation(ob),row_stable=True)

    def test_horizontal_independent_when_full_detail_unreadable(self):
        source=self.source(frame(0,0))
        image=frame(0,1)
        image.paste("black",cap.BOXES["title"])
        full=self.detector.observe(image)
        self.assertEqual(full.kind,"unknown")
        own_state=(self.detector.last,self.detector._echo_observation,self.detector._echo_pixels)
        result=local_evidence(self.detector,image,source,"RIGHT",full_observation=full)
        self.assertEqual(result.state,"candidate")
        self.assertEqual(result.detail["slot"],1)
        self.assertEqual((self.detector.last,self.detector._echo_observation,self.detector._echo_pixels),own_state)

    def test_horizontal_positive_panels_without_selection_ui_are_not_evidence(self):
        source=self.source(frame(0,0))
        image=frame(0,1)
        for box in ((568,867,1050,874),(568,1046,1050,1053),(536,893,542,1024),
                    (105,235,436,239),(88,251,92,555),(449,251,453,555)):
            image.paste("black",box)
        self.assertEqual(local_evidence(self.detector,image,source,"RIGHT").state,"unknown")

    def test_reverse_three_and_four_slots_and_distinct_jacket(self):
        for song,initial,key,target in ((0,2,"RIGHT",3),(0,3,"LEFT",2),(1,2,"LEFT",1),(1,1,"RIGHT",2)):
            with self.subTest(song=song,initial=initial,key=key,target=target):
                source=self.source(frame(song,initial))
                result=local_evidence(self.detector,frame(song,target),source,key)
                self.assertEqual(result.state,"candidate")
        source=self.source(frame(1,2))
        self.assertEqual(local_evidence(self.detector,frame(1,2),source,"RIGHT").state,"unknown")

    def test_down_artwork_only_0_1_2_and_incomplete(self):
        a,b,c,d=scene(0,53),scene(1,109),scene(1,193),scene(0,259)
        # Independent thumb art is needed for all three source rows.
        from tools.demo_select_propose import jacket
        c.paste(jacket(59).resize((146,88)),(578,884))
        source_image=neighbor(neighbor(a,b,174),c,348)
        source=self.source(source_image)
        self.assertEqual(local_evidence(self.detector,source_image,source,"DOWN").state,"source_echo")
        candidate=neighbor(neighbor(b,a,-174),c,174)
        # Obscure full title and the three local right titles; structure and
        # thumbnails remain. The same frame may supply only movement evidence.
        candidate.paste("black",cap.BOXES["title"])
        for off in (-174,0,174):
            candidate.paste("black",(648,1002+off,1056,1044+off))
        full=self.detector.observe(candidate)
        self.assertEqual(full.kind,"unknown")
        local=local_evidence(self.detector,candidate,source,"DOWN",full_observation=full)
        self.assertEqual(local.state,"candidate")
        self.assertEqual(local.detail["pairs"]["expected"]["text"],"unverified")
        self.assertIsNone(cap._list_row_evidence(candidate,0))  # default guard unchanged
        self.assertIsNotNone(cap._list_row_evidence(candidate,0,require_title=False))
        skip=neighbor(c,b,-174)
        self.assertEqual(local_evidence(self.detector,skip,source,"DOWN").state,"skip")
        candidate.paste("black",(578,884+174,724,972+174))
        self.assertNotEqual(local_evidence(self.detector,candidate,source,"DOWN").state,"candidate")

    def test_folder_requires_positive_full_classification(self):
        source=self.source(frame(0,0))
        for pack in (False,True):
            image=frame(2,folder=True,pack=pack,shaded=True)
            full=self.detector.observe(image)
            self.assertEqual(full.kind,"folder")
            self.assertEqual(local_evidence(self.detector,image,source,"DOWN",full_observation=full).state,
                             "folder")
        blank=frame(0,0)
        blank.paste("black",(0,0,*blank.size))
        self.assertNotEqual(local_evidence(self.detector,blank,source,"DOWN").state,"folder")

    def test_pending_reset_reversal_is_sticky_on_raw_observations(self):
        reset_quality.ResetQuality.setUpClass()
        case=reset_quality.ResetQuality()
        case.setUp()
        local=LocalEvidence("candidate")
        t=EvidenceTracker(case.w.source,"RIGHT",source_observation=case.source)
        self.assertTrue(t.observe(case.coarse,sequence=1,at=1.,local=local).quality_pending)
        self.assertTrue(t.observe(case.mid,sequence=2,at=1.2,local=local).quality_pending)
        observed=t.observe(case.coarse,sequence=3,at=1.4,local=local)
        self.assertIsNotNone(observed.contradiction)
        self.assertEqual(t.observe(case.final,sequence=4,at=1.6,local=local).contradiction,observed.contradiction)


def benchmark():
    """Deterministic fixed-stream and mock-clock logic-level cohorts.

    All modes see the same retained acquisitions in each case. A and strict
    route proofs are *supplied synthetic facts*, not real game observations or
    independent end-to-end route test results. Unknown truth is kept separate.
    """
    cases = (
        # name, truth_move, truth_capture, local arrival, complete detail, stop, disturbance
        ("normal",True,True,.10,.20,1.40,None),
        ("D1_timing",True,True,.234,.234,1.35,None),
        ("D2_unreadable",True,False,None,None,.85,None),
        ("late_C_boundary",True,True,.65,.80,1.75,None),
        ("late_D_boundary",True,True,1.20,1.35,2.35,None),
        ("common_art_fallback",True,True,.15,.28,1.45,"fallback"),
        ("skip",False,False,.15,None,1.05,"skip"),
        ("false_provisional_then_skip",False,False,.10,None,.90,"skip_later"),
        ("low_detail",True,False,.12,None,.95,None),
        ("temporary_mixed",True,True,.10,.70,1.80,"mixed"),
        ("observed_prefix_only",True,None,.12,None,.33,None),
        ("folder",False,False,.15,None,.75,"folder"),
        ("reversal",True,False,.12,None,.90,"reverse"),
    )
    profiles=("A",*PROFILES)
    result={}
    for mode in ("fixed","mock_load"):
        metrics={name:{k:0 for k in ("movement_truth_yes","movement_truth_no",
                    "capture_truth_yes","capture_truth_no","capture_truth_unknown",
                    "movement_candidate_true","movement_candidate_false",
                    "movement_final_true","movement_final_false",
                    "capture_possible_true","capture_possible_false",
                    "capture_possible_unknown","stopped","hold","undetected",
                    "observation_unavailable")} for name in profiles}
        latency={name:{"candidate":[],"capture":[]} for name in profiles}
        gaps=[]; ages=[]; n_observations=0
        for case in cases:
            name,move_truth,cap_truth,arrival,detail,stop,disturbance=case
            pre=0.
            up=.282 if name=="D1_timing" else (.10 if mode=="fixed" else .235)
            load=.02 if mode=="fixed" else .18
            wait=.01 if mode=="fixed" else .055
            # Under load the next actual poll sees the latest genuine 50ms
            # simulated receiver acquisition, not a fabricated observation.
            # Loading affects samples and processing age, never their clock.
            poll=up+.01
            last=0
            records=[]
            while poll <= up+stop:
                seq=int(poll/.05)
                at=seq*.05
                if seq>last:
                    value=at-up
                    local="source_echo"
                    if arrival is None:
                        local="unknown" if value>=.15 else "source_echo"
                    elif value>=arrival:
                        local="fallback" if disturbance=="fallback" else "candidate"
                    if disturbance=="skip" and value>=(arrival or 0):
                        local="skip"
                    elif disturbance=="skip_later" and value>=.40:
                        local="skip"
                    elif disturbance=="folder" and value>=(arrival or 0):
                        local="folder"
                    elif disturbance=="mixed" and .30<=value<.65:
                        local="mixed"
                    reversal=disturbance=="reverse" and value>=.45
                    ready=(detail is not None and value>=detail and local not in ("mixed","skip","folder"))
                    records.append((seq,at,at+load,local,ready,reversal))
                    last=seq
                poll+=max(.05,load+wait)
            m=ShadowComparison("DOWN",1,0,pre,up)
            a_candidate=None; a_capture=None; a_failure=False
            first_detail=None
            b_candidate=None
            last_at=pre
            for seq,at,processed,local,ready,reversal in records:
                elapsed=at-up
                if at<=up:
                    m.observe(ShadowFrame(1,seq,at,LocalEvidence(local),processed_at=processed))
                    last_at=at
                    continue
                if ready and first_detail is None:
                    first_detail=at
                # Existing strict route stand-in: destination requires full
                # detail and its independent identity; false candidates end
                # at the injected contradiction, not timing alone.
                negative=local in ("skip","folder") or reversal
                if negative:
                    a_failure=True
                if ready and at<=pre+.4 and a_candidate is None:
                    a_candidate=at
                if ready and at<=up+.4 and b_candidate is None:
                    b_candidate=at
                if (cap_truth is True and a_candidate is not None and not a_failure and
                        first_detail is not None and at>=first_detail+.60 and processed<=at+.35):
                    a_capture=a_capture or at
                pp={}
                for profile,(window,settle) in PROFILES.items():
                    required=.60 if settle is None else settle
                    pp[profile]=proof(candidate=(b_candidate is not None if profile=="B" else ready),
                        ready=ready, capture=(cap_truth is True and ready and
                          first_detail is not None and at>=first_detail+required and not negative),
                        contradiction="strict_synthetic_veto" if negative else None)
                m.observe(ShadowFrame(1,seq,at,LocalEvidence(local),processed_at=processed,
                          proofs=pp,contradiction="synthetic_reversal" if reversal else None))
                gaps.append((at-last_at)*1000); ages.append((processed-at)*1000)
                last_at=at; n_observations+=1
            actual={"candidate_at":a_candidate,"capture_possible_at":a_capture,
                    "status":"stopped" if a_failure else "capture_possible" if a_capture
                             else "hold" if a_candidate else "observation_unavailable"
                             if last_at<pre+.4 else "undetected"}
            out=m.finish(actual=actual,observed_until=up+stop,stop_reason="synthetic_end")
            for profile,val in out["profiles"].items():
                tally=metrics[profile]
                tally["movement_truth_yes" if move_truth else "movement_truth_no"]+=1
                tally["capture_truth_unknown" if cap_truth is None else
                      "capture_truth_yes" if cap_truth else "capture_truth_no"]+=1
                candidate=val["candidate_at"] is not None
                capture=val["status"]=="capture_possible"
                if candidate:
                    tally["movement_candidate_true" if move_truth else "movement_candidate_false"]+=1
                    latency[profile]["candidate"].append((val["candidate_at"]-up)*1000)
                    if val["status"]!="stopped":
                        tally["movement_final_true" if move_truth else "movement_final_false"]+=1
                if capture:
                    tally["capture_possible_unknown" if cap_truth is None else
                          "capture_possible_true" if cap_truth else "capture_possible_false"]+=1
                    latency[profile]["capture"].append((val["capture_possible_at"]-up)*1000)
                if val["status"] in ("stopped","hold","undetected","observation_unavailable"):
                    tally[val["status"]]+=1
        for name in profiles:
            for kind,times in latency[name].items():
                metrics[name][kind+"_latency_ms"]={"n":len(times),
                    "mean":sum(times)/len(times) if times else None,
                    "max":max(times) if times else None}
        result[mode]={"n_cases":len(cases),"n_observations":n_observations,
                "acquisition_gap_ms":{"n":len(gaps),"mean":sum(gaps)/len(gaps),"max":max(gaps)},
                "processing_age_ms":{"n":len(ages),"mean":sum(ages)/len(ages),"max":max(ages)},
                "profiles":metrics}
    return {"kind":"synthetic_fact_level_only","cohorts":result}


class ComparisonBenchmark(TestCase):
    def test_cohort_denominators_and_no_false_capture(self):
        data=benchmark()
        json.dumps(data,allow_nan=False)
        for mode,group in data["cohorts"].items():
            self.assertEqual(group["n_cases"],13)
            for profile,metrics in group["profiles"].items():
                self.assertEqual(metrics["movement_truth_yes"]+metrics["movement_truth_no"],13)
                self.assertEqual(metrics["capture_truth_yes"]+metrics["capture_truth_no"]+
                                 metrics["capture_truth_unknown"],13)
                self.assertEqual(metrics["capture_possible_false"],0)
                self.assertEqual(metrics["capture_possible_unknown"],0)
                self.assertEqual(metrics["movement_final_false"],0)
        self.assertGreater(data["cohorts"]["mock_load"]["acquisition_gap_ms"]["mean"],
                           data["cohorts"]["fixed"]["acquisition_gap_ms"]["mean"])
