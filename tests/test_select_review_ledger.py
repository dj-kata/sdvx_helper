"""Synthetic PR5 catalogue and PR1 round-trip tests (no production data)."""
import bz2
from hashlib import sha256
from collections import Counter
import pickle
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.select_addon import catalog
from src.select_ahash16 import ALGORITHM
from tools import select_register as reg
from tools.select_propose import load_master
from tools.select_propose_match import _legacy_index
from tools.select_review_ledger import (
    assignment_keys, build_ledger, collaboration_payload, filter_missing,
)
from tests.test_select_register import quadrant, pattern


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "captures"
        self.root.mkdir()
        titles = {
            "A": ["同名曲", "", "", 6, 11, 15, 0],
            "B": ["同名曲", "", "", 4, 8, 13, 17],
        }
        self.master = {"titles": titles, "jacket": {
            "nov": {"A": "1" * 16}, "adv": {"A": "2" * 16},
            "APPEND": {"A": "3" * 16},  # phantom chart must not be counted
        }}
        master = self.base / "synthetic-master"
        payload = bz2.compress(pickle.dumps(self.master))
        master.write_bytes(payload)
        self.mock = patch.object(reg, "MASTER", master)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.charts = catalog(titles)
        self.keys = {(v["song"], v["slot"]): k for k, v in self.charts.items()}
        self.header = {"algorithm": ALGORITHM, "master": sha256(payload).hexdigest(),
                       "screen": "select", "version": "demo"}
        self.inputs = SimpleNamespace(
            root=self.root, report=self.base / "proposals.json", rows=[],
            charts=self.charts, master=self.master, header=self.header,
            addon=None, synthetic=True, identity={"settings": {"condition": "jp"}},
            condition="jp",
        )
        self.inputs.revalidate = lambda: self.inputs
        self.decisions = {}

    def capture(self, source, key, image=None, **overrides):
        folder = self.root / source
        folder.mkdir()
        (image or quadrant()).save(folder / "jacket.png")
        r = next(r for r in reg.scan(self.root, self.base) if r["source"] == source)
        chart = self.charts[key]
        row = dict(source=source, digest=r["digest"], meta_sha256=None, hash16=r["hash"],
                   hash8="1" * 16, status="direct", invalid=False,
                   proposal_key=key, slot=chart["slot"], reasons=[],
                   right_check={"status": "match", "visual_review_required": False,
                                "matched_slot": chart["slot"], "matched_level": chart["level"]})
        row.update(overrides)
        self.inputs.rows.append(row)
        return row

    def decide(self, row, key, status):
        self.decisions[row["source"]] = {
            "key": key, "status": status, "stable_normal": status == "approved",
            "manual": True, "recheck": False,
        }

    def register(self, extra=None):
        work = self.base / "registration"
        work.mkdir()
        (work / "DEMO").touch()
        exported = {source: {"key": d["key"], "digest": next(
                    row["digest"] for row in self.inputs.rows if row["source"] == source),
                    "status": d["status"], "stable_normal": d["stable_normal"]}
                    for source, d in self.decisions.items()}
        reg.write(work / "decisions.json", exported)
        if extra:
            reg.write(work / "exceptions.json", extra)
        imported = []
        if self.inputs.addon is not None:
            path = self.base / "base-addon.json"
            reg.write(path, self.inputs.addon)
            imported.append(path)
        reg.run(self.root, work, inputs=imported)
        return work, exported

    def test_real_denominator_same_title_legacy_phantom(self):
        ledger = build_ledger(self.inputs, {})
        self.assertEqual(ledger["song_count"], 2)
        self.assertEqual(ledger["counts"]["total"]["total"], 7)
        self.assertEqual(ledger["counts"]["slots"]["APPEND"]["total"], 1)
        chart = ledger["charts"][self.keys["A", "nov"]]
        self.assertTrue(chart["legacy_jackets_differ"])
        self.assertFalse(chart["legacy_hash_missing"])
        self.assertEqual(len(filter_missing(ledger, slot="exh", reason="legacy_missing")), 2)
        self.assertEqual(len(filter_missing(ledger, reason="legacy_missing", query="同名")), 5)
        self.assertTrue(all(c["coverage"] == "unhandled" for c in ledger["charts"].values()))
        self.assertEqual(ledger["registration_state"], "unmeasured")
        self.assertIsNone(ledger["registration_missing_keys"])
        with self.assertRaises(ValueError):
            assignment_keys(ledger, [chart["key"]])

    def test_human_correction_separate_from_proposal_and_recheck(self):
        a, b = self.keys["A", "nov"], self.keys["B", "nov"]
        row = self.capture("chart_1", a, right_check={"status": "unverified",
                           "visual_review_required": True})
        self.decide(row, b, "approved")
        ledger = build_ledger(self.inputs, self.decisions)
        self.assertEqual(ledger["charts"][a]["proposal_count"], 1)
        self.assertEqual(ledger["charts"][a]["capture_count"], 0)
        self.assertEqual(ledger["charts"][b]["approved_count"], 1)
        self.assertEqual(ledger["charts"][b]["right_review_count"], 1)
        self.assertEqual(ledger["charts"][b]["unresolved_right_count"], 0)
        self.assertEqual(ledger["charts"][b]["coverage"], "unhandled")
        self.decisions["chart_1"]["recheck"] = True
        ledger = build_ledger(self.inputs, self.decisions)
        self.assertEqual(ledger["charts"][b]["approved_count"], 0)
        self.assertEqual(ledger["charts"][b]["pending_count"], 1)
        self.assertEqual(ledger["charts"][b]["unresolved_right_count"], 1)

    def test_duplicate_capture_does_not_fill_other_slots(self):
        a = self.keys["A", "nov"]
        for source, status in [("chart_1", "approved"), ("chart_2", "example")]:
            self.decide(self.capture(source, a), a, status)
        ledger = build_ledger(self.inputs, self.decisions)
        self.assertEqual(ledger["capture_count"], 2)
        self.assertEqual(ledger["charts"][a]["capture_count"], 2)
        self.assertEqual(ledger["charts"][a]["approved_count"], 1)
        self.assertEqual(ledger["charts"][self.keys["A", "adv"]]["capture_count"], 0)
        self.assertEqual(ledger["counts"]["total"]["unhandled"], 7)

    def test_actual_registration_and_assignment_privacy(self):
        a = self.keys["A", "nov"]
        self.decide(self.capture("chart_1", a), a, "approved")
        work, exported = self.register()
        ledger = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"], {
            "total": 7, "normal_approved": 1, "verified_exception": 0, "unhandled": 6})
        self.assertEqual(ledger["charts"][a]["exported_count"], 1)
        selected = self.keys["B", "APPEND"]
        payload = collaboration_payload(ledger, [selected])
        self.assertEqual(payload, {selected: self.charts[selected]})
        self.assertNotIn("chart_1", str(payload))
        self.assertNotIn(str(self.root), str(payload))
        assign = self.base / "keys.txt"
        assign.write_text("\n".join(assignment_keys(ledger, [selected])), encoding="utf8")
        reg.run(self.root, work, assign=assign)
        self.assertEqual(reg.read(work / "assignment.json"), payload)
        with self.assertRaises(ValueError):
            assignment_keys(ledger, [a])
        with self.assertRaises(ValueError):
            assignment_keys(ledger, [selected, selected])
        with self.assertRaises(ValueError):
            assignment_keys(ledger, ["unknown"])

    def test_stale_failed_or_unfinished_registration_never_counts_success(self):
        a = self.keys["A", "nov"]
        row = self.capture("chart_1", a)
        self.decide(row, a, "approved")
        work, exported = self.register()
        for filename, changed in (
            ("review.json", {"scope": "old", "errors": ["conflict"]}),
            ("missing.json", {}),
            ("charts.json", {}),
            ("addon.json", dict(self.header, normal={}, exceptions={})),
            ("local_approvals.json", {}),
            ("decisions.json", {}),
        ):
            path = work / filename
            original = path.read_bytes()
            try:
                reg.write(path, changed)
                ledger = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
                self.assertEqual(ledger["registration_state"], "registration_failed", filename)
                self.assertEqual(ledger["counts"]["total"]["normal_approved"], 0)
                with self.assertRaises(ValueError):
                    assignment_keys(ledger, list(self.charts))
            finally:
                path.write_bytes(original)
        (work / "addon.transaction").touch()
        self.assertEqual(build_ledger(self.inputs, self.decisions, exported=exported,
                        registration=work)["registration_state"], "registration_failed")

    def test_addon_normal_conflict_and_exception_labels_not_coverage(self):
        a, b = self.keys["A", "nov"], self.keys["B", "adv"]
        self.inputs.addon = dict(self.header, normal={a: "1" * 64, b: "1" * 64}, exceptions={})
        ledger = build_ledger(self.inputs, {})
        self.assertEqual(ledger["counts"]["total"]["normal_approved"], 0)
        self.assertIn("conflict", ledger["charts"][a]["missing_reasons"])
        self.inputs.addon = dict(self.header, normal={}, exceptions={"shared": {
            "kind": "shared", "condition": "jp", "songs": ["A", "B"],
            "samples": ["1" * 64], "incomplete": False}})
        ledger = build_ledger(self.inputs, {})
        self.assertEqual(ledger["counts"]["total"]["verified_exception"], 0)

    def test_explicit_exception_only_verified_chart_and_region(self):
        a = self.keys["A", "nov"]
        row = self.capture("chart_1", a)
        self.decide(row, a, "example")
        group = {"kind": "shared", "condition": "jp", "songs": ["A", "B"],
                 "incomplete": False, "approved_sources": {"chart_1": row["digest"]}}
        work, exported = self.register({"shared": group})
        ledger = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["verified_exception"], 1)
        self.assertEqual(ledger["charts"][a]["coverage"], "verified_exception")
        self.assertFalse(ledger["charts"][a]["assignable"])
        self.assertEqual(ledger["charts"][self.keys["B", "nov"]]["coverage"], "unhandled")
        self.inputs.condition = "other"
        ledger = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(ledger["counts"]["total"]["verified_exception"], 0)

    def test_verified_exception_needs_complete_group_slot_and_reviewed_image(self):
        a = self.keys["A", "nov"]
        row = self.capture("chart_1", a, right_check={"status": "unverified"})
        self.decide(row, a, "example")
        group = {"kind": "no_image", "condition": "jp", "songs": ["A"],
                 "incomplete": True, "approved_sources": {"chart_1": row["digest"]}}
        work, exported = self.register({"generic": group})
        ledger = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(ledger["registration_state"], "verified_registration",
                         ledger["registration_error"])
        self.assertEqual(ledger["counts"]["total"]["verified_exception"], 0)

    def test_registration_path_protected_inputs_and_file_replacement(self):
        a = self.keys["A", "nov"]
        self.decide(self.capture("chart_1", a), a, "approved")
        work, exported = self.register()
        self.inputs.protected_paths = (work / "old-calibration.json",)
        out = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(out["registration_state"], "registration_failed")
        self.inputs.protected_paths = ()
        from tools import select_review_ledger as ledger_module
        original_read = ledger_module.read_bytes
        def change_after_first_read(path, limit):
            data = original_read(path, limit)
            if path.name == "missing.json":
                path.write_bytes(b"{}")
            return data
        with patch.object(ledger_module, "read_bytes", side_effect=change_after_first_read):
            out = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(out["registration_state"], "registration_failed")
        self.assertIn("changed while verifying", out["registration_error"])

    def test_export_missing_or_type_changed_decision(self):
        a = self.keys["A", "nov"]
        row = self.capture("chart_1", a)
        self.decide(row, a, "approved")
        work, exported = self.register()
        with self.assertRaises(ValueError):
            build_ledger(self.inputs, self.decisions, exported={})
        modified = {name: dict(d, stable_normal=1) for name, d in exported.items()}
        reg.write(work / "decisions.json", modified)
        out = build_ledger(self.inputs, self.decisions, exported=exported, registration=work)
        self.assertEqual(out["registration_state"], "registration_failed")
        with self.assertRaises(ValueError):
            build_ledger(self.inputs, self.decisions, exported=modified)

    def test_public_master_exact_denominator_and_legacy_index(self):
        master, charts, header = load_master()
        inputs = SimpleNamespace(master=master, charts=charts, header=header, rows=[],
                                 addon=None, synthetic=False)
        ledger = build_ledger(inputs, {})
        # Independent enumeration from the title tuples; legacy entries cannot
        # make a nonexistent fourth chart real.
        expected = Counter()
        for row in master["titles"].values():
            for slot, level in zip(("nov", "adv", "exh", "APPEND"), row[3:7]):
                expected[slot] += bool(level)
        self.assertEqual(ledger["counts"]["total"]["total"], sum(expected.values()))
        for slot, total in expected.items():
            self.assertEqual(ledger["counts"]["slots"][slot]["total"], total)
        if header["master"] == "75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78":
            self.assertEqual(ledger["song_count"], 2313)
            self.assertEqual(ledger["counts"]["total"]["total"], 8629)
            self.assertEqual(expected, {"nov": 2313, "adv": 2313, "exh": 2313, "APPEND": 1690})
        available = {key for rows in _legacy_index(master, charts, ()).values()
                     for song, key, raw in rows}
        self.assertEqual({k for k, c in ledger["charts"].items() if not c["legacy_hash_missing"]}, available)
        phantoms = set(master["jacket"]["APPEND"]) - {c["song"] for c in charts.values()
                                                     if c["slot"] == "APPEND"}
        self.assertFalse(any(c["slot"] == "APPEND" and c["song"] in phantoms
                             for c in ledger["charts"].values()))


if __name__ == "__main__":
    unittest.main()
