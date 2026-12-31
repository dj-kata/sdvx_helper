"""R18/R22: generated local fixtures; never use real input or private captures."""
import contextlib
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools import select_collection_review as review
from tools.select_collection_simulate import frame, traversal


def quiet(_):
    pass


def inventory(root):
    return {p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest()
            if p.is_file() else None) for p in root.rglob("*")}


class StorageEdges(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        demo.calibration(self.base)
        self.cal = self.base / "calibration.json"
        self.root = self.base / "collection"
        self.det = cap.Detector(cap.load_calibration(self.cal))

    def test_spout_manual_to_down_all_after_failed_initialization(self):
        # Real main/constructor; only receiver, keyboard and acquisition loops
        # simulated. The failed first start must leave a reopenable directory.
        def once(source, detector, recorder, **kw):
            recorder.record(detector.observe(frame()), stable_frames=4, stable_ms=900)
            recorder.finish("fixture")
            return 0

        def automatic(source, detector, recorder, win, **kw):
            return once(source, detector, recorder)

        fake_os = MagicMock(wraps=os)
        fake_os.name = "nt"
        module = MagicMock()
        receiver = module.SpoutCapture.return_value
        receiver.start.side_effect = [False, True, True, True]
        args = ["--calibration", str(self.cal), "--out", str(self.root)]
        with (patch.object(app, "os", fake_os),
              patch.dict(sys.modules, {"PySide6.QtGui": MagicMock(), "src.spout_capture": module}),
              patch.object(app, "run_manual", once),
              patch.object(app, "run_auto", automatic),
              patch("tools.select_collection_route.Win"),
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(app.main(["--mode", "manual", "--once", *args]), 1)
            logs = self.root / "receiver-logs" / "log"
            logs.mkdir()
            (logs / "spout_capture.log").write_text("existing log", encoding="utf8")
            (logs / "spout_capture.log.1").write_text("rotated log", encoding="utf8")
            old = inventory(logs)
            self.assertEqual(app.main(["--mode", "manual", "--once", *args]), 0)
            self.assertEqual(app.main(["--mode", "down", *args]), 0)
            self.assertEqual(app.main(["--mode", "all", *args]), 0)
            self.assertEqual(inventory(logs), old)
        with cap.Catalog(self.root) as catalog:
            self.assertEqual(len(catalog.paths), 1)
            self.assertEqual(catalog.progress["duplicates_this_run"], 1)

    def test_reject_abnormal_log_layout_before_lock(self):
        cases = ("file", "nested", "foreign", "hardlink")
        for name in cases:
            with self.subTest(name=name):
                root = self.base / name
                root.mkdir()
                logs = root / "receiver-logs"
                if name == "file":
                    logs.write_text("not a directory")
                else:
                    (logs / "log").mkdir(parents=True)
                    if name == "nested":
                        (logs / "log" / "another-work").mkdir()
                    elif name == "foreign":
                        (logs / "log" / "decisions.json").write_text("{}")
                    else:
                        target = self.base / "unrelated.log"
                        target.write_text("keep")
                        try:
                            os.link(target, logs / "log" / "spout_capture.log")
                        except OSError:
                            # Portable hardlink support is optional; other
                            # cases still run, and no permission is weakened.
                            continue
                before = inventory(root)
                with self.assertRaises(ValueError):
                    cap.Catalog(root)
                self.assertEqual(inventory(root), before)
                self.assertFalse((root / cap.LOCK).exists())

    def test_existing_log_path_cannot_be_collection_or_link(self):
        logs = self.root / "receiver-logs" / "log"
        logs.mkdir(parents=True)
        for folder in (logs.parent, logs, logs / "new"):
            with self.assertRaises(ValueError):
                cap.Catalog(folder)
        link = self.root / "receiver-logs" / "log" / "spout_capture.log"
        external = self.base / "external.log"
        external.write_text("keep")
        try:
            link.symlink_to(external)
        except OSError:
            return  # Windows may not permit creating symbolic links.
        with self.assertRaises(ValueError):
            cap.Catalog(self.root)
        self.assertEqual(external.read_text(), "keep")
        self.assertFalse((self.root / cap.LOCK).exists())

    def test_frozen_round_overlap_before_any_write_and_resume(self):
        with cap.Catalog(self.root) as cat:
            traversal(self.det, cat, "down", 1, log=quiet)
        rounds = self.base / "reviews"
        session, where, _ = review.review_round(self.root, rounds, self.cal, status=quiet)
        before = inventory(rounds)
        for target in (rounds, where, where / "captures", where / "captures" / "new",
                       where / "work" / ".." / "captures"):
            with self.subTest(target=target):
                with self.assertRaises((ValueError, OSError)):
                    cap.Catalog(target)
                self.assertEqual(inventory(rounds), before)
        session.inputs.revalidate()
        _, same, resumed = review.review_round(self.root, rounds, self.cal, status=quiet)
        self.assertTrue(resumed)
        self.assertEqual(same, where)
        self.assertEqual(inventory(rounds), before)

    def test_interrupted_preparation_reserves_round_before_snapshot(self):
        with cap.Catalog(self.root) as cat:
            traversal(self.det, cat, "down", 1, log=quiet)
        rounds = self.base / "reviews"
        real_copy = review._copy
        def interrupted(root, snapshot, manifest):
            self.assertTrue((snapshot.parent / cap.REVIEW_PREPARING).is_file())
            before = inventory(rounds)
            for target in (rounds, snapshot.parent, snapshot):
                with self.assertRaises(ValueError):
                    cap.Catalog(target)
                self.assertEqual(inventory(rounds), before)
            real_copy(root, snapshot, manifest)
            raise RuntimeError("simulated interruption")
        with patch.object(review, "_copy", interrupted):
            with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
                review.review_round(self.root, rounds, self.cal, status=quiet)
        partial, = rounds.iterdir()
        before = inventory(partial)
        with self.assertRaises(ValueError):
            cap.Catalog(partial / "captures")
        self.assertEqual(inventory(partial), before)
        _, completed, resumed = review.review_round(self.root, rounds, self.cal, status=quiet)
        self.assertFalse(resumed)
        self.assertNotEqual(completed, partial)
        self.assertEqual(inventory(partial), before)

    def test_legacy_round_marker_protects_renamed_root(self):
        old = self.base / "old-review"
        (old / "captures").mkdir(parents=True)
        (old / cap.REVIEW_MARKER).write_text("{}")
        before = inventory(old)
        for target in (old, old / "captures", old / "captures" / "new"):
            with self.assertRaises(ValueError):
                cap.Catalog(target)
        self.assertEqual(inventory(old), before)

    def test_frozen_snapshot_alias_and_reparse_log_are_rejected(self):
        from types import SimpleNamespace
        import stat
        with cap.Catalog(self.root) as cat:
            traversal(self.det, cat, "down", 1, log=quiet)
        _, where, _ = review.review_round(self.root, self.base / "reviews", self.cal, status=quiet)
        snapshot = where / "captures"
        before = inventory(where)
        alias = self.base / "alias"
        try:
            alias.symlink_to(snapshot, target_is_directory=True)
        except OSError:
            pass
        else:
            with self.assertRaises(ValueError):
                cap.Catalog(alias)
            self.assertEqual(inventory(where), before)
        # Exercise Windows' junction/reparse attribute through the real
        # ordinary-tree validator without needing permission to create a
        # directory junction on the test host.
        logs = self.root / "receiver-logs"
        logs.mkdir()
        original_lstat = Path.lstat
        def reparse(path):
            info = original_lstat(path)
            if path == logs:
                return SimpleNamespace(st_mode=info.st_mode,
                    st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info
        prior = inventory(self.root)
        with patch.object(Path, "lstat", reparse):
            with self.assertRaises(ValueError):
                cap.Catalog(self.root)
        self.assertEqual(inventory(self.root), prior)


class CaptureOnlyStorage(unittest.TestCase):
    """Generated live-entry fixtures; no game/Portal/Windows input involved."""

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        demo.calibration(self.base)
        self.cal = self.base / "calibration.json"
        self.root = self.base / "collection"
        self.det = cap.Detector(cap.load_calibration(self.cal))
        from tests.select_collection_test_support import chart
        self.valid = chart(0, 0, 71)
        self.blank = self.valid.copy()
        self.blank.paste((10,10,10), (148,912,532,980))
        self.other = chart(1, 1, 85)

    def drive(self, image=None, *, change=None, failure=None, main=False, root=None):
        from tools import select_collection_manual as manual
        from tests.test_select_collection_integration import FakeClock
        clock = FakeClock()
        image = self.valid if image is None else image
        root = self.root if root is None else root

        change_at_release = self.other
        class Source:
            closed = False
            interrupted = False
            def poll(self):
                if failure == "f9_poll" and clock.now >= .80:
                    self.interrupted = True
                if clock.now >= .55 and failure == "missing":
                    return None
                current = change if change is not None and clock.now >= .55 else image
                if failure == "release_swap" and clock.now == .45:
                    current = change_at_release
                generation = ("generated",2 if failure == "generation" and clock.now >= .55 else 1)
                if failure == "cache" and clock.now >= .55:
                    return app.Sample(current,generation,10,.5,sender_new=True)
                return app.Sample(current,generation,round(clock.now*20),clock.now,
                                  sender_new=not(failure=="unconfirmed" and clock.now>=.55))
            def close(self):
                self.closed = True

        class Gate:
            F8,F9 = 0x77,0x78
            armed = False
            arms = 0
            def pressed(self,key):
                if key == self.F9:
                    return source.interrupted or clock.now >= (0.65 if failure=="f9" else 2.0)
                if failure == "held":
                    return True
                return .35 <= clock.now < .45
            def arm(self):
                self.arms += 1
                self.armed = True
            def disarm(self):
                self.armed = False
            def check(self):
                if not self.armed or (failure == "focus" and clock.now >= .55):
                    from tools.select_collection_route import Halt
                    raise Halt("focus lost")
            def check_final(self):
                self.check()
            def exclusive(self):
                return contextlib.nullcontext()

        source,gate = Source(),Gate()
        if main:
            # Real argparse/Catalog/ManualCaptureStore/ManualCaptureWindow.
            # Only Windows read-only foreground, acquisition and clock are mocks.
            original = manual.run_capture_only
            def run(*args, **kwargs):
                return original(*args,**kwargs,clock=clock,sleep=clock.sleep)
            # Inject operator stop after the real E evaluation, and after the
            # first actual staged PNG respectively. Both are later than the
            # outer loop's original F9 check.
            from tools import select_collection_e as method_e
            from tools.select_collection_e import ManualCaptureWindow
            # Fault-injection cohorts below test time/receiver/stop logic, not
            # repeat pixel classification for every unchanged artificial
            # frame. Keep actual E classification once as the fixture, and
            # copy a separate evidence object for each explicit sequence/time.
            # Positive saves/duplicate/changed-chart tests use full E.
            if failure is not None and failure != "release_swap" and change is None:
                import copy
                observed = method_e.inspect_frame(self.det,image)
                inspection = patch.object(method_e,"inspect_frame",
                    side_effect=lambda *args,**kw:copy.copy(observed))
            else:
                inspection = contextlib.nullcontext()
            observe = ManualCaptureWindow.observe
            def observe_with_stop(window,*args,**kwargs):
                result = observe(window,*args,**kwargs)
                if failure=="f9_recognition" and clock.now >= .78 and result is not None:
                    source.interrupted = True
                return result
            write_pngs = cap._write_capture_pngs
            def write_with_stop(*args,**kwargs):
                if failure=="f9_write":
                    original_check=kwargs["before_each"]
                    count=[0]
                    def checked():
                        count[0]+=1
                        if count[0]==2:
                            source.interrupted=True
                        original_check()
                    kwargs["before_each"]=checked
                return write_pngs(*args,**kwargs)
            with (inspection,
                  patch.object(app,"SpoutSource",return_value=source) as factory,
                  patch.object(manual,"ManualForeground",return_value=gate),
                  patch.object(manual,"run_capture_only",side_effect=run),
                  patch.object(ManualCaptureWindow,"observe",observe_with_stop),
                  patch.object(cap,"_write_capture_pngs",write_with_stop),
                  patch("tools.select_collection_route.Win",side_effect=AssertionError("no key sender")) as sender,
                  contextlib.redirect_stdout(io.StringIO())):
                result = app.main(["--mode","manual","--once","--capture-only",
                                   "--calibration",str(self.cal),"--out",str(root)])
                self.assertEqual(factory.call_args.kwargs["allow_fallback"],False)
                sender.assert_not_called()
            self.assertTrue(source.closed)
        else:
            with cap.Catalog(root) as catalog:
                store = manual.ManualCaptureStore(catalog,log=quiet)
                result = manual.run_capture_only(source,self.det,store,gate,
                             clock=clock,sleep=clock.sleep,log=quiet)
                self.assertEqual(catalog.paths,[])
                self.assertEqual(catalog.progress,{})
        self.assertFalse(gate.armed)
        self.assertEqual(gate.arms,0 if failure=="held" else 1)
        return result

    def test_capture_only_entry_exact_crops_known_and_unknown(self):
        from tools import select_collection_manual as manual
        for image,identity in ((self.valid,True),(self.blank,False)):
            self.assertEqual(self.drive(image,main=True),0)
            records = manual.discover_manual(self.root)
            path = records[-1]
            parts,meta,_,_ = manual.read_manual_record(path)
            self.assertEqual(meta["identity_ready"],identity)
            self.assertEqual(meta["observed_slot"],"nov")
            self.assertEqual(meta["observed_levels"],[3,8,14,17])
            self.assertGreaterEqual(meta["source"]["stable_frames"],3)
            self.assertGreater(meta["source"]["first_at"],.45)
            self.assertTrue(all(parts[k].tobytes()==v.tobytes() for k,v in cap.crops(image).items()))
            self.assertEqual(set(p.name for p in path.iterdir()),set(manual.MANUAL_NAMES.values())|{manual.META_NAME})
            # An old recursive chart_* reader cannot see these materials.
            self.assertFalse(list(self.root.rglob("chart_*")))
        first,last = manual.discover_manual(self.root)
        meta=manual.read_manual_record(last)[1]
        self.assertEqual((meta["capture_order"],meta["previous_capture"]),(2,first.name))
        first_meta=manual.read_manual_record(first)[1]
        self.assertEqual(manual.manual_order_issues([(first,first_meta),(last,meta)]),{})
        broken={**meta,"capture_order":1}
        warnings=manual.manual_order_issues([(first,first_meta),(last,broken)])
        self.assertIn("duplicate_capture_order",warnings[first])
        self.assertIn("previous_capture_order_inconsistent",warnings[last])
        with cap.Catalog(self.root) as c:
            self.assertEqual(c.paths,[])
            self.assertEqual(c.progress,{})
        self.assertFalse((self.root/cap.PROGRESS).exists())

    def test_capture_only_real_entry_to_fixed_review_and_registration_input(self):
        from tools import select_collection_manual as manual
        from tools import select_register as register
        from tools.select_review_ui import chart_search, approval_images
        from types import SimpleNamespace
        from tools.select_collection_e import inspect_frame
        from tools.select_collection_route import Halt
        # A fabricated evidence object is not an admitted stability window.
        with cap.Catalog(self.base/"forged") as catalog:
            store = manual.ManualCaptureStore(catalog, log=quiet)
            ob = inspect_frame(self.det,self.valid)
            sample = app.Sample(self.valid,1,1,1.,sender_new=True)
            with self.assertRaises(Halt):
                store.record(ob,sample=sample,window=SimpleNamespace(accepted=ob))
            self.assertEqual(store.saved,0)
        self.assertEqual(self.drive(self.blank,main=True),0)
        captured, = manual.discover_manual(self.root)
        source = captured.relative_to(self.root).as_posix()
        # Master is synthetic, independently supplied, and not a capture
        # from the collector. Explicit chart choice uses the original key.
        demo.generate(self.base/"master-fixture")
        master = self.base/"master-fixture"/"master.json"
        rounds = self.base/"manual-review-rounds"
        def open_review():
            return review.review_round(self.root,rounds,self.cal,synthetic_master=master,status=quiet)
        s, fixed, resumed = open_review()
        self.assertFalse(resumed)
        row = s.rows[source]
        self.assertTrue(row["capture_only"])
        self.assertEqual(row["status"],"review")
        self.assertFalse(row["invalid"],row["reasons"])
        self.assertIsNone(row["proposal_key"])
        self.assertEqual(row["evidence_count"],0)
        self.assertEqual(len(approval_images(s.inputs,row)),5)
        key = demo.chart_key("A","nov")
        self.assertIn(key,chart_search(s.inputs.charts,s.inputs.charts[key]["title"],"nov",s.inputs.master))
        self.assertIn(source,s.batch_preview([source])["excluded"])
        self.assertEqual(s.export(self.base/"empty-export"),{})
        self.assertEqual(s.ledger()["charts"][key]["capture_count"],0)
        s.decide(source,key,"approved",manual=True,stable_normal=True,reason="generated independent review")
        s.save()
        again,path,resumed = open_review()
        self.assertTrue(resumed)
        self.assertEqual(fixed,path)
        exported = again.export(self.base/"manual-export")
        self.assertEqual(exported[source]["key"],key)
        self.assertTrue(exported[source]["capture_only"])
        self.assertIn(source,again.batch_preview([source])["excluded"])
        rows=register.scan(again.inputs.root,None)
        self.assertEqual(list(register.approved(rows,exported,again.inputs.charts)),[(key,row["hash16"])])
        self.assertEqual(again.ledger(exported=exported)["charts"][key]["approved_count"],1)

    def test_capture_only_exact_duplicate_resume_preserves_material(self):
        from tools import select_collection_manual as manual
        import json
        self.assertEqual(self.drive(main=True),0)
        first,=manual.discover_manual(self.root)
        exact=inventory(first)
        self.assertEqual(self.drive(main=True),0)
        self.assertEqual(manual.discover_manual(self.root),[first])
        self.assertEqual(inventory(first),exact)
        state=json.loads((self.root/manual.PROGRESS_NAME).read_text(encoding="utf-8"))
        self.assertEqual((state["saved_this_run"],state["duplicates_this_run"],
                          state["last_observed_material"],state["automatic_keys"],
                          state["confirmed_charts"]),(0,1,first.name,0,0))
        # Ordinary route uses its own chart-only coverage and can coexist.
        with cap.Catalog(self.root) as catalog:
            rec=app.Recorder(catalog,"manual","mock",log=quiet)
            rec.record(self.det.observe(frame()),stable_frames=3,stable_ms=600)
            rec.finish("fixture")
            self.assertEqual(len(catalog.paths),1)
        self.assertEqual(inventory(first),exact)

    def test_capture_only_invalid_metadata_and_image_no_duplicate(self):
        from tools import select_collection_manual as manual
        import json
        self.assertEqual(self.drive(main=True),0)
        path,=manual.discover_manual(self.root)
        meta_path=path/manual.META_NAME
        raw=meta_path.read_bytes()
        for field,value in (("schema","unknown"),("transition",True),("stable",False),
                            ("observed_slot","APPEND"),("capture_order",True)):
            changed=json.loads(raw)
            changed[field]=value
            meta_path.write_text(json.dumps(changed),encoding="utf-8")
            with self.subTest(field=field),self.assertRaises(ValueError):
                manual.read_manual_record(path)
        meta_path.write_bytes(raw)
        image=path/manual.MANUAL_NAMES["jacket.png"]
        image.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            manual.read_manual_record(path)
        self.assertEqual(self.drive(main=True),0)
        self.assertEqual(len(manual.discover_manual(self.root)),2)
        self.assertEqual(image.read_bytes(),b"invalid")

    def test_capture_only_does_not_save_after_source_or_focus_loss(self):
        from tools import select_collection_manual as manual
        for failure in ("missing","generation","unconfirmed","cache","focus","f9","held","release_swap",
                        "f9_poll","f9_recognition","f9_write"):
            with self.subTest(failure=failure):
                root=self.base/failure
                result=self.drive(failure=failure,main=True,root=root)
                self.assertEqual(result,0 if failure in ("f9","held") else 1)
                self.assertEqual(manual.discover_manual(root),[])
                with cap.Catalog(root) as c:
                    self.assertEqual(c.paths,[])
                    self.assertEqual(c.progress,{})
        # Changing to another genuine chart while the F8 pin is held is not a
        # successful manual selection, even if the destination stabilizes.
        root=self.base/"changed"
        self.assertEqual(self.drive(change=self.other,main=True,root=root),1)
        self.assertEqual(manual.discover_manual(root),[])

    def test_capture_only_bad_arguments_and_save_failure(self):
        from tools import select_collection_manual as manual
        base=["--calibration",str(self.cal),"--out",str(self.root),"--capture-only"]
        cases=[[],["--mode","all","--once"],["--once","--screen"],
               ["--once","--input",str(self.cal)],["--once","--force-once"],
               ["--once","--simulate"],["--once","--reverse"]]
        for args in cases:
            with self.subTest(args=args),contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    app.main(base+args)
                self.assertEqual(caught.exception.code,2)
        self.assertFalse(self.root.exists())
        with patch.object(cap,"_write_capture_pngs",side_effect=OSError("simulated disk failure")):
            self.assertEqual(self.drive(main=True),1)
        self.assertEqual(manual.discover_manual(self.root),[])
