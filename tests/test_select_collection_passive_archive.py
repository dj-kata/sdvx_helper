"""Synthetic passive archive regression: same real A route, no OS keys."""
from contextlib import nullcontext
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from unittest.mock import patch

from PIL import Image

from tests.test_select_collection_integration import FakeClock
from tests.test_select_collection_r34 import scene, title
from tests.test_select_collection_r40 import neighbor
from tests.test_select_collection_r47 import chart
from tests.test_select_collection_shadow_driver import ReceiptKeys
from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_passive_archive import ROI, MAX_FRAMES
from tools.select_collection_route import Halt


class PassiveArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        demo.calibration(self.root)
        self.cal = cap.load_calibration(self.root/"calibration.json")
        a = scene(0, 53)
        b = scene(1, 109)
        c = chart(0, 1, 193)
        self.source = neighbor(neighbor(a,b,174),c,348)
        self.destination = neighbor(neighbor(b,a,-174),c,174)
        self.bad = neighbor(self.destination, title(c.copy(), 951), 174)
        self.skip = neighbor(c,b,-174)

    def drive(self, name, frames, *, archive=True, interrupt=None, compare=False, terminal=None, jackets=False):
        clock = FakeClock()
        logs = []
        root = self.root/name
        path = root/"passive-frames.zip"
        class Camera:
            folder = False
            slot = 3
            song = 0
            start = None
            index = 0
            def poll(camera):
                self.assertFalse(path.exists(), "diagnostic I/O during observation")
                image = self.source
                if camera.start is not None:
                    # Independent 150ms publications in the passive phase;
                    # full five-second evidence fits the existing 320MiB cap.
                    if terminal:
                        camera.index += 1
                        # Independent sender cadence even when A stops before its wait.
                        clock.sleep(max(0., camera.start + camera.index*.25 - .05 - clock()))
                    else:
                        clock.sleep(.11 if interrupt == "late_poll" else .10)
                    elapsed = clock()-camera.start
                    if terminal and camera.index >= 2:
                        image = frames[min(camera.index-2,len(frames)-1)]
                    elif elapsed >= .32:
                        image = frames[min(int((elapsed-.32)/.12),len(frames)-1)]
                    if interrupt == "disconnect" and elapsed >= .65:
                        return None
                return app.Sample(image, 1, round(clock()*1000), clock(), sender_new=True)
        cam = Camera()
        keys = ReceiptKeys(cam,clock)
        stage_patch = nullcontext()
        if terminal:
            from tools.select_collection_e import PassivePixels
            from tools.select_collection_panes import PaneEvidence
            stage, delay = terminal
            owner, method = {"rows": (app.Route, "observe_passive_down"),
                             "panes": (PaneEvidence, "observe"),
                             "tail": (PassivePixels, "capture")}[stage]
            original_stage = getattr(owner, method)
            def delayed(*args, **kwargs):
                result = original_stage(*args, **kwargs)
                if cam.index == 20:
                    clock.sleep(delay)
                return result
            stage_patch = patch.object(owner, method, staticmethod(delayed) if stage=="tail" else delayed)
        original = keys.pressed
        def pressed(k):
            if interrupt == "F9" and k == keys.F9 and cam.start is not None:
                return clock()-cam.start >= .65
            return original(k)
        keys.pressed = pressed
        def log(line):
            logs.append(line)
            if line.startswith("[PASSIVE]"):
                cam.start = clock()
                if interrupt == "focus":
                    keys.focus_loss = cam.start + .65
        with stage_patch, cap.Catalog(root) as cat:
            rec=app.Recorder(cat,"down","mock",log=log)
            try:
                app.run_auto(cam,cap.Detector(self.cal),rec,keys,mode="down",count=2,
                             clock=clock,sleep=clock.sleep,log=log,observe_down=True,
                             capture_passive_jackets=jackets,
                             compare_movement=compare,passive_archive=path if archive else None)
            except Halt as exc:
                self.assertIn(str(exc),("passive row contradiction","passive suspected skip"))
            self.assertEqual((rec.saved,rec.duplicates,keys.taps),(1,0,[]))
            self.assertFalse(keys.armed)
            self.assertEqual(len(cat.paths),1)
        result,=[json.loads(x.split(" ",1)[1]) for x in logs if x.startswith("[PASSIVE_RESULT] ")]
        manifest = None
        if archive:
            self.assertTrue(path.is_file())
            with ZipFile(path) as z:
                manifest=json.loads(z.read("manifest.json"))
                if not jackets:
                    self.assertNotIn("jacket_diagnostics",manifest)
                    self.assertFalse(any(name.endswith("/jacket.png") for name in z.namelist()))
                self.assertLessEqual(len(manifest["frames"]),MAX_FRAMES)
                self.assertEqual(manifest["automatic_inputs"],0)
                self.assertTrue(manifest["diagnostic_only"])
                stages={f['stage']:f for f in manifest['frames']}
                self.assertEqual(manifest["a_stop_reason"],result["stop_reason"])
                self.assertEqual(manifest["a_ended_at"],result["ended_at"])
                for stage,ref in (("source",self.source),("first_conflict",frames[0])):
                    if stage in stages:
                        with Image.open(BytesIO(z.read(stage+"/right-list.png"))) as actual:
                            self.assertEqual(actual.tobytes(),ref.crop(ROI).tobytes())
        else:
            self.assertFalse(path.exists())
        return result,manifest,logs

    def test_opt_in_does_not_change_a_conflict_or_skip(self):
        for name,bad,stop in (("row",self.bad,"passive row contradiction"),
                              ("skip",self.skip,"passive suspected skip")):
            with self.subTest(name=name):
                old,_,_=self.drive(name+"-old",[bad,self.destination],archive=False)
                new,manifest,_=self.drive(name+"-record",[bad,self.destination])
                self.assertEqual(old["stop_reason"],stop)
                for field in ("stop_reason","outcome","source","started_at","ended_at","new_publications","status_counts","skip_seen","conflict_seen"):
                    self.assertEqual(old[field],new[field],field)
                self.assertEqual(manifest["record_stop_reason"],"passive_recording_deadline")
                self.assertGreater(manifest["record_ended_at"],new["ended_at"])
                self.assertLessEqual(manifest["record_ended_at"],manifest["deadline"]+.00001)
                stages={f["stage"]:f for f in manifest["frames"]}
                self.assertIn("first_conflict",stages)
                self.assertEqual(stages["first_conflict"]["phase"],"a_active")
                self.assertEqual(stages["stable_after"]["phase"],"post_a_stop")
                self.assertGreater(stages["last"]["sequence"],stages["first_conflict"]["sequence"])
                self.assertGreater(manifest["omitted_by_stage_limit"],0)

    def test_extension_stops_on_f9_and_disconnect(self):
        for interrupt,reason in (("F9","F9 stop"),("focus","focus lost"),("disconnect","passive capture disconnected or stale")):
            with self.subTest(interrupt=interrupt):
                result,metadata,_=self.drive(interrupt,[self.bad,self.destination],interrupt=interrupt)
                self.assertEqual(result["stop_reason"],"passive row contradiction")
                self.assertEqual(metadata["record_stop_reason"],reason)
                self.assertLess(metadata["record_ended_at"],metadata["deadline"])

    def test_comparison_tail_is_e_only_and_a_d_unchanged(self):
        old,_,logs=self.drive("compare-old",[self.bad,self.destination],archive=False,compare=True)
        new,manifest,logs2=self.drive("compare-record",[self.bad,self.destination],compare=True)
        self.assertEqual(old["stop_reason"],new["stop_reason"])
        a,b=(next(json.loads(x.split(" ",1)[1]) for x in rows if x.startswith("[MOVE_COMPARE] "))
             for rows in (logs,logs2))
        self.assertEqual(a["profiles"],b["profiles"])
        self.assertEqual(a["frames"],b["frames"])
        self.assertGreater(b["method_e"]["record_only_retained"],0)
        self.assertGreater(manifest["record_ended_at"],new["ended_at"])

    def test_terminal_completion_includes_active_work_and_record_only_retention(self):
        from tests.test_select_collection_e import move_strip
        for stage in ("rows","panes","tail"):
            frames = [self.destination]
            if stage == "tail":
                # This fixture stops A while E can still evaluate the tail.
                frames.insert(0,move_strip(self.destination,7))
            for delay in (.050,.051):
                with self.subTest(stage=stage,delay=delay):
                    result,manifest,logs=self.drive(f"{stage}-{delay}",frames,compare=True,
                                                    terminal=(stage,delay))
                    self.assertEqual(result["stop_reason"],"passive row contradiction" if stage=="tail"
                                     else "passive_observation_complete")
                    last=next(f for f in manifest["frames"] if f["stage"]=="last")
                    self.assertAlmostEqual(last["acquisition_at"]-result["started_at"],4.95)
                    e=next(json.loads(line.split(" ",1)[1])["method_e"] for line in logs
                           if line.startswith("[MOVE_COMPARE] "))
                    self.assertEqual(len(e["profiles"]),6)
                    for profile in e["profiles"].values():
                        self.assertEqual(profile["movement_confirmed"],delay==.050)
                        self.assertIsNone(profile["capture_possible_at"])
                        self.assertFalse(profile["continue_candidate"])
                        self.assertEqual(profile["next_key_permission"],"not_authorized")
                    if delay>.050:
                        self.assertEqual(e["first_failure"]["reason"],"operation_limit")
                        self.assertEqual(e["first_failure"]["sequence"],last["sequence"])
                    else:
                        self.assertAlmostEqual(e["frames"][-1]["processed_at"],manifest["deadline"])
                    self.assertAlmostEqual(last["processed_at"],last["acquisition_at"]+delay)

    def test_last_poll_beyond_deadline_is_not_movement_evidence(self):
        result,_,logs=self.drive("late",[self.destination],interrupt="late_poll",compare=True)
        report=next(json.loads(line.split(" ",1)[1]) for line in logs if line.startswith("[MOVE_COMPARE] "))
        e=report["method_e"]
        self.assertGreater(result["ended_at"],result["started_at"]+5)
        self.assertEqual(report["buffer"]["retained"],result["new_publications"])
        self.assertEqual(e["active_evaluated"],result["new_publications"])
        self.assertTrue(e["profiles"]["E1500_300"]["movement_confirmed"])

    def test_poll_scoped_pixels_and_region(self):
        from tools.select_collection_e import PassivePixels
        from tools.select_collection_passive_archive import right_roi
        region=(7,9,2560,1440)
        raw=Image.new("RGB",(2580,1460))
        raw.paste(self.source.resize((1440,2560)).transpose(cap.TURN[270]),(7,9))
        detector=cap.Detector(self.cal,rotate="90")
        geometry=((2560,1440),(0,0,2560,1440),False,90)
        expected=right_roi(raw,geometry,region)
        selected=cap.apply_region(raw,region)
        reference=detector.observe(selected)
        packed=PassivePixels.capture(detector,selected,geometry)
        original=Image.Image.resize
        sizes=[]
        def counted(im,size,*args,**kwargs):
            if size==cap.SIZE:
                sizes.append(im.size)
            return original(im,size,*args,**kwargs)
        with patch.object(Image.Image,"resize",counted):
            with cap.passive_normalization(raw,region):
                self.assertEqual(PassivePixels.capture(detector,cap.apply_region(raw,region),geometry),packed)
                actual=detector.observe(cap.apply_region(raw,region))
                self.assertEqual((actual.kind,actual.reason,actual.levels),
                                 (reference.kind,reference.reason,reference.levels))
                self.assertEqual(right_roi(raw,geometry,region).tobytes(),expected.tobytes())
                self.assertEqual(sizes,[(1440,2560)])
                flipped=(*geometry[:2],True,90)
                self.assertNotEqual(right_roi(raw,flipped,region).tobytes(),expected.tobytes())
                self.assertEqual(len(sizes),2)
            # A sender may refill the same image object for a new publication.
            raw.paste("black",(0,0,*raw.size))
            with cap.passive_normalization(raw,region):
                self.assertIsNone(right_roi(raw,geometry,region).getbbox())
                self.assertEqual(len(sizes),3)

    def test_poll_timings_are_bounded_and_not_route_evidence(self):
        from tools.select_collection_passive_archive import PassiveArchive, PollTiming
        archive=PassiveArchive(self.root/"unused.zip")
        for i in range(105):
            timing=PollTiming(archive)
            timing.acquired(app.Sample(None,1,i,i*.05))
            timing.mark("wait_ms")
        self.assertEqual(len(archive.poll_timings),101)
        self.assertEqual(archive.omitted_timings,4)
        self.assertFalse(archive.frames)

    def test_private_jackets_match_retained_publications(self):
        from tools.select_collection_e import _sharpness
        result,manifest,logs=self.drive("jackets",[self.destination],compare=True,jackets=True)
        self.assertEqual(result["outcome"],"completed_move_confirmed")
        method=next(json.loads(line.split(" ",1)[1])["method_e"] for line in logs
                    if line.startswith("[MOVE_COMPARE] "))
        evaluated={row["sequence"]:row for row in method["frames"]}
        stages={frame["stage"]:frame for frame in manifest["frames"]}
        evidence=manifest["jacket_diagnostics"]
        self.assertEqual(set(evidence),{"source","stable_after","last"})
        with ZipFile(self.root/"jackets"/"passive-frames.zip") as z:
            self.assertEqual(sum(n.endswith("/jacket.png") for n in z.namelist()),3)
            for stage,item in evidence.items():
                self.assertEqual(item["sequence"],stages[stage]["sequence"])
                self.assertEqual(item["acquisition_at"],stages[stage]["acquisition_at"])
                ref=self.source if stage=="source" else self.destination
                with Image.open(BytesIO(z.read(item["file"]))) as im:
                    self.assertEqual(im.size,(384,384))
                    self.assertEqual(im.tobytes(),ref.crop(cap.BOXES["jacket"]).tobytes())
                    ready,quality=_sharpness(im.crop(cap._RECAPTURE_CENTER))
                self.assertEqual(item["quality_ready"],ready)
                self.assertEqual(item["quality"],quality)
                if stage!="source":
                    row=evaluated[item["sequence"]]
                    self.assertEqual(row["quality"]["checks"],quality["checks"])
                    self.assertEqual(set(row["badge_components"]),{"slot","level"})

    def test_jacket_identity_and_missing_stages(self):
        from tools.select_collection_passive_archive import PassiveArchive
        from tools.select_collection_e import PassivePixels
        from types import SimpleNamespace
        d=cap.Detector(self.cal)
        geometry=d.observe(self.destination).geometry
        archive=PassiveArchive(self.root/"unique.zip")
        archive.generation=1
        archive.geometry=geometry
        sample=app.Sample(self.destination,1,7,1.,True)
        archive.note(sample,1.,phase="post_a_stop",status="record_only")
        archive.frames["stable_after"]=archive.frames["last"]
        pixels=PassivePixels.capture(d,self.destination,geometry)
        entry=SimpleNamespace(sample=sample,image=pixels)
        comparison=SimpleNamespace(passive=True,first_source=None,witness=None,frames=[],post_frames=[entry])
        archive.select_jackets(comparison)
        self.assertIs(archive.jackets[7],pixels.jacket_rgb)
        archive.finish()
        with ZipFile(archive.path) as z:
            items=json.loads(z.read("manifest.json"))["jacket_diagnostics"]
            self.assertEqual(items["source"]["status"],"stage_missing")
            self.assertEqual(items["last"]["same_as"],"stable_after")
            self.assertEqual(sum(n.endswith("/jacket.png") for n in z.namelist()),1)
        archive.path=self.root/"missing.zip"
        entry.sample=app.Sample(self.destination,2,7,1.,True)
        archive.select_jackets(comparison)
        archive.finish()
        with ZipFile(archive.path) as z:
            items=json.loads(z.read("manifest.json"))["jacket_diagnostics"]
            self.assertEqual(items["last"]["status"],"pixels_missing")
            self.assertFalse(any(n.endswith("/jacket.png") for n in z.namelist()))

    def test_normal_and_cli_scope(self):
        result,manifest,_=self.drive("normal",[self.destination])
        self.assertEqual(result["outcome"],"completed_move_confirmed")
        self.assertEqual(manifest["omitted_timings"],0)
        active=[r for r in manifest["poll_timings"] if "recognition_ms" in r]
        self.assertEqual(len(active),result["new_publications"])
        for row in active:
            for key in ("poll_ms","comparison_ms","recognition_ms","rows_ms",
                        "panes_ms","archive_ms","wait_ms"):
                self.assertGreaterEqual(row[key],0)
        self.assertEqual(manifest["record_stop_reason"],"passive_observation_complete")
        with self.assertRaises(SystemExit):
            app.main(["--capture-passive-jackets","--mode","down","--simulate"])
        with self.assertRaises(SystemExit) as err:
            app.main(["--capture-passive-frames","--mode","down","--simulate"])
        self.assertEqual(err.exception.code,2)
