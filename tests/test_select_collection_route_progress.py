"""Generated route progress and explicit local policy entry-point checks."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from contextlib import redirect_stdout
from io import StringIO
import os

from tools import demo_select_propose as demo
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_simulate import frame


class RouteProgress(TestCase):
    def setUp(self):
        self.base=Path(self.enterContext(TemporaryDirectory())).resolve()
        demo.calibration(self.base)
        self.calpath=self.base/"calibration.json"
        self.cal=cap.load_calibration(self.calpath)
        self.det=cap.Detector(self.cal)
        self.root=self.base/"collection"

    def variant_sequence(self):
        observations=[self.det.observe(frame(0,i)) for i in range(4)]
        # Independently generated different display in one selected slot;
        # Recorder accepts route identity only as the already verified
        # caller's explicit argument, never authorizes movement itself.
        parts=observations[3].parts.copy()
        title=self.det.observe(frame(1,0)).parts
        for name in ("title","title_right"):
            parts[name]=title[name]
        observations[3]=replace(observations[3],parts=parts,sig=cap.Signature.make(parts))
        self.assertFalse(observations[0].sig.same_song(observations[3].sig))
        return observations

    def test_confirmed_route_preserves_observed_slots_across_display_change(self):
        obs=self.variant_sequence()
        with cap.Catalog(self.root) as cat:
            rec=app.Recorder(cat,"all","spout",log=lambda _:None)
            for ob in obs:
                rec.record(ob,stable_frames=5,stable_ms=680,song_number=1)
            rec.finish("count_limit")
        with cap.Catalog(self.root) as cat:
            self.assertEqual(set(cat.progress["current_slots"]), {"nov","adv","exh","APPEND"})
            self.assertEqual(len(cat.paths),4)
            for detail in cat.progress["current_slots"].values():
                self.assertIn(self.root/detail["capture"],cat.paths)

    def test_manual_and_new_route_do_not_inherit_previous_slots(self):
        obs=self.variant_sequence()
        with cap.Catalog(self.root) as cat:
            rec=app.Recorder(cat,"manual","spout",log=lambda _:None)
            for ob in obs:
                rec.record(ob,stable_frames=5,stable_ms=680)
            self.assertEqual(set(rec.current_slots),{"APPEND"})
            with self.assertRaises(app.Halt):
                rec.record(obs[0],stable_frames=5,stable_ms=680,song_number=1)
            rec=app.Recorder(cat,"all","spout",log=lambda _:None)
            for ob in obs:
                rec.record(ob,stable_frames=5,stable_ms=680,song_number=1)
            rec.record(self.det.observe(frame(1,0)),stable_frames=5,stable_ms=680,song_number=2)
            self.assertEqual(set(rec.current_slots),{"nov"})

    def test_confirmed_number_does_not_hide_changed_geometry_or_levels(self):
        obs=self.variant_sequence()
        with cap.Catalog(self.root) as cat:
            rec=app.Recorder(cat,"all","spout",log=lambda _:None)
            rec.record(obs[0],stable_frames=5,stable_ms=680,song_number=1)
            changed=self.det.observe(frame(1,2))
            rec.record(changed,stable_frames=5,stable_ms=680,song_number=1)
            self.assertEqual(set(rec.current_slots),{"exh"})
            rec.record(replace(obs[1],geometry=((1920,1080),(0,0,1920,1080),90,False)),
                       stable_frames=5,stable_ms=680,song_number=1)
            self.assertEqual(set(rec.current_slots),{"adv"})

    def test_cli_loads_policy_before_output_and_protects_private_root(self):
        private=self.base/"policy"
        private.mkdir()
        conf=private/"approved.json"
        conf.write_text("synthetic placeholder")
        policy=SimpleNamespace(root=private,calibration_identity=self.cal["identity"])
        args=["--mode","all","--calibration",str(self.calpath),"--variants",str(conf)]
        logs=StringIO()
        with (redirect_stdout(logs),
              patch("tools.select_collection_variants.load_policy",return_value=policy) as load,
              patch.object(app,"SpoutSource") as source,
              patch("tools.select_collection_route.Win"),
              patch.object(app,"run_auto",return_value=0) as run):
            self.assertEqual(app.main(args+["--out",str(private/"forbidden")]),1)
            self.assertFalse((private/"forbidden").exists())
            source.assert_not_called()
            self.assertEqual(app.main(args+["--out",str(self.root)]),0)
            self.assertIs(run.call_args.kwargs["variant_policy"],policy)
            load.assert_called_with(conf)

    def test_invalid_or_mismatched_policy_stops_before_lock(self):
        conf=self.base/"approved.json"
        args=["--mode","all","--calibration",str(self.calpath),"--variants",str(conf),
              "--out",str(self.root)]
        with (redirect_stdout(StringIO()),
              patch("tools.select_collection_variants.load_policy",
                    return_value=SimpleNamespace(root=self.base/"policy",calibration_identity={})),
              patch.object(app,"SpoutSource") as source):
            self.assertEqual(app.main(args),1)
            self.assertFalse(self.root.exists())
            source.assert_not_called()
        with (redirect_stdout(StringIO()),
              patch("tools.select_collection_variants.load_policy",side_effect=ValueError("invalid evidence")),
              patch.object(app,"SpoutSource") as source):
            self.assertEqual(app.main(args),1)
            self.assertFalse(self.root.exists())
            source.assert_not_called()
