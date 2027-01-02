"""Exercise actual PR4, private draft and PR1 registration with generated pixels."""
import bz2
import json
import pickle
import unittest
from pathlib import Path
from PIL import ImageDraw
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools import demo_select_propose as demo, select_register as register
from tools.select_review import ReviewSession
from tools.select_review_inputs import generate_inputs, load_inputs


class Resolution(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = self.base = Path(tmp.name)
        root = self.root = base / "captures"
        root.mkdir()
        demo.calibration(base)
        self.cal = base / "calibration.json"
        self.master = base / "master.json"
        self.work = base / "draft"
        self.report = base / "report"
        self.data = dict(titles={s: [s, "artist", "", *demo.LEVELS] for s in "ABCDE"},
                         jacket={slot: {} for slot in demo.SLOTS})
        self.keys, self.hashes = {}, {}
        for i, (song, slots) in enumerate([("A", demo.SLOTS), ("B", ("adv", "APPEND")),
                                           ("C", ("adv", "exh", "APPEND"))]):
            for j, slot in enumerate(slots):
                source = "chart_" + song + slot
                image = demo.jacket(711 + i * 10 + (0 if not i else j))
                if not i and j == 3:
                    ImageDraw.Draw(image).rectangle((65, 50, 85, 70), fill=(255,)*3)
                title = 77 + i if i or j < 3 else 99
                demo.capture(root, source, image, slot, title_seed=title)
                self.keys[source] = demo.chart_key(song, slot)
                self.hashes[self.keys[source]] = demo.new_hash(image)
                if i:
                    legacy = ("D" if i == 1 else "E") if slot == "adv" else song
                    self.data["jacket"][slot][legacy] = demo.old_hash(image)
        for slot in demo.SLOTS:
            self.data["jacket"][slot]["A"] = demo.old_hash(demo.jacket(800))
        alternate = demo.jacket(721)
        ImageDraw.Draw(alternate).rectangle((65, 50, 145, 130), fill=(255,)*3)
        demo.capture(root, "chart_other", alternate, "adv", title_seed=137)
        demo.write_json(self.master, self.data)

    def session(self, resume=False):
        inputs = (load_inputs(self.root, self.report/"proposals.json", self.cal, synthetic_master=self.master)
                  if resume else generate_inputs(self.root, self.report, self.cal, synthetic_master=self.master))
        return ReviewSession(inputs, self.work, resume=resume)

    def correct(self, s, source, key=None):
        s.decide(source, key or self.keys[source], "pending", manual=True, corrected=True, reason="assigned")

    def approve(self, s, source, reason="verified", confirmed=True):
        s.decide(source, self.keys[source], "approved", manual=True, stable_normal=True,
                 reason=reason, confirmed_same_song=confirmed)

    def test_nine(self):
        s = self.session()
        self.assertIn("batch_same_key_conflict", s.rows["chart_Badv"]["reasons"])
        for source in self.keys:
            self.assertTrue(s.needs_resolution(source), s.rows[source]["reasons"])
            self.correct(s, source)
        s.set_alias("chart_AAPPEND", "alternate name")
        s.save()
        s = self.session(True)
        with self.assertRaises(ValueError):
            s.approve_batch(list(self.keys))
        with patch("tools.select_propose.calculate", side_effect=AssertionError):
            for source in reversed(self.keys):
                self.approve(s, source)
            s.save()
        s = self.session(True)
        result = s.export(self.base/"out")
        self.assertEqual(self.keys, {k: v["key"] for k, v in result.items()})
        obs = json.loads((self.base/"out/export.json").read_text())["observations"]
        self.assertEqual(obs["chart_AAPPEND"]["alias"], "alternate name")
        # Separate synthetic PR1 sandbox, not a production manifest or DB.
        sandbox = self.base/"sandbox"
        sandbox.mkdir()
        (sandbox/"DEMO").write_text("synthetic")
        demo.write_json(sandbox/"decisions.json", result)
        fixture = self.base/"synthetic.bz2"
        fixture.write_bytes(bz2.compress(pickle.dumps(self.data)))
        with patch.object(register, "MASTER", fixture):
            register.run(self.root, sandbox)
        self.assertEqual(self.hashes, json.loads((sandbox/"addon.json").read_text())["normal"])

    def test_no_shortcuts(self):
        s = self.session()
        first, other = "chart_Badv", "chart_BAPPEND"
        s.set_alias(first, "alias")
        with self.assertRaises(ValueError):
            self.approve(s, first)
        self.correct(s, first)
        with self.assertRaises(ValueError):
            self.approve(s, first)
        self.correct(s, other, demo.chart_key("C", "APPEND"))
        with self.assertRaises(ValueError):
            self.approve(s, first)
        self.correct(s, other)
        with self.assertRaises(ValueError):
            self.approve(s, first, " ")
        with self.assertRaises(ValueError):
            self.approve(s, first, confirmed=False)
        self.correct(s, "chart_other", self.keys[first])
        with self.assertRaises(ValueError):
            self.approve(s, first)

    def test_evidence_bound_both_directions(self):
        s = self.session()
        first, other = "chart_Badv", "chart_BAPPEND"
        self.correct(s, first)
        s.save()
        s = self.session(True)
        self.correct(s, other)
        self.approve(s, first)
        with self.assertRaises(ValueError):
            self.correct(s, other, demo.chart_key("C", "APPEND"))
        with self.assertRaises(ValueError):
            s.set_alias(other, "changed")
        self.assertEqual(s.effective_key(other), self.keys[other])
        self.approve(s, other)
        s.save()
        s.decisions[first]["reason"] = "edited"
        with self.assertRaises(ValueError):
            s.save()
        s = self.session(True)
        for source in (first, other):
            s.decide(source, self.keys[source], "pending", manual=True, reason="pending")
        s.set_alias(other, "changed")

    def test_unlisted_near_image(self):
        demo.capture(self.root, "chart_hidden", demo.jacket(711), "nov", title_seed=234)
        s = self.session()
        for source in self.keys:
            self.correct(s, source)
        self.correct(s, "chart_hidden", demo.chart_key("D", "nov"))
        with self.assertRaises(ValueError):
            self.approve(s, "chart_Aadv")

    def test_unknown_or_changed_images(self):
        s = self.session()
        for source in self.keys:
            self.correct(s, source)
        self.approve(s, "chart_Aadv")
        demo.jacket(999).save(self.root/"chart_AAPPEND/jacket.png")
        with self.assertRaises(ValueError):
            self.approve(s, "chart_Anov")
        s.save()
        self.assertTrue(s.unverified)
        with self.assertRaises(ValueError):
            s.export(self.base/"unsafe")

    def test_example_is_not_a_slot(self):
        s = self.session()
        for source in self.keys:
            self.correct(s, source)
        s.decide("chart_Anov", self.keys["chart_Anov"], "example", manual=True, reason="common")
        with self.assertRaises(ValueError):
            self.approve(s, "chart_Aadv")

    def test_unconfirmed_import_style_pending_does_not_unlock(self):
        s = self.session()
        self.correct(s, "chart_Badv")
        s.decide("chart_BAPPEND", self.keys["chart_BAPPEND"], "pending",
                 manual=True, reason="個別確認")
        s.save()
        with self.assertRaises(ValueError):
            self.approve(self.session(True), "chart_Badv")

    def test_invalid_and_exception_are_not_resolved_by_assignment(self):
        s = self.session()
        for source in self.keys:
            self.correct(s, source)
        row = s.rows["chart_Badv"]
        for change in (dict(invalid=True), dict(exception_matches=["sample"]),
                       dict(right_check={"status": "conflict"}),
                       dict(levels=[2, 8, 14, 17]),
                       dict(reasons=row["reasons"] + ["addon_near_other_song"])):
            with self.subTest(change=change), patch.dict(row, change):
                with self.assertRaises(ValueError):
                    s.resolution_rows("chart_BAPPEND", self.keys["chart_BAPPEND"])

    def test_component_not_truncated_to_report_example(self):
        from tools.select_propose_match import _title_conflicts, title_trace, title_components
        from types import SimpleNamespace
        rows = [dict(source=str(i), slot="adv", reasons=[], hash16="a"*64) for i in range(12)]
        index = SimpleNamespace(groups=[[0], list(range(1, 12))], pairs=lambda: [(0, 1, [])])
        with title_trace() as trace:
            _title_conflicts(rows, index, {i: (str(i), str(i)) for i in range(12)}, set(range(12)))
        self.assertEqual(["1"], rows[0]["conflict_sources"])
        self.assertEqual(12, len(title_components(trace)))
        self.assertEqual(1, len(set(title_components(trace).values())))
