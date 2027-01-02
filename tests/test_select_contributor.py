"""Generated images only. Patch both trusted master locations, not GUI checks."""
import bz2
import csv
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo, select_contributor as cli
from tools.select_review_inputs import load_inputs
from tools.select_review import ReviewSession, contributor_inputs


class Contributor(unittest.TestCase):
    def setUp(self):
        b = self.b = Path(self.enterContext(TemporaryDirectory()))
        self.root = b/"captures"
        self.csv = b/"review.csv"
        self.work = b/"work"
        self.export = b/"export"
        self.base = b/"base"/"addon.json"
        self.base.parent.mkdir()
        demo.calibration(b)
        self.master = b/"master"
        self.enterContext(patch.object(cli.io, "MASTER", self.master))
        self.enterContext(patch.object(cli.reg, "MASTER", self.master))
        self.normal = "Demo,　♪"
        self.shared = [f"shared{i}" for i in range(6)]
        titles = {}
        self.lines = []
        for i, song in enumerate([self.normal, "three", *self.shared, "prior"]):
            levels = (3, 8, 14, None) if i == 1 else demo.LEVELS
            titles[song] = [song, "", "", *levels]
            if song == "prior":
                continue
            image = demo.jacket(min(i, 2)+15)
            source = f"chart_import_{i:03}"
            demo.capture(self.root, source, image, "nov", levels, title_seed=100+i)
            for slot, level in zip(demo.SLOTS, levels):
                if not level:
                    continue
                actual = slot == "nov"
                self.lines.append(["fixture", song, "artist", slot, str(level),
                                   "実写" if actual else "未撮影",
                                   "共通ジャケット候補" if i >= 2 else "通常候補",
                                   demo.chart_key(song, slot)] +
                                  ([f"captures/{source}", "zip", "wrong_APPEND.jpg",
                                    f"{i+1:064x}", demo.new_hash(image), "1", "1"]
                                   if actual else [""]*7))
        self.master.write_bytes(bz2.compress(pickle.dumps(dict(
            titles=titles, jacket={s: {} for s in demo.SLOTS}))))
        _, _, header = cli.io.load_master()
        self.prior = {demo.chart_key("prior", "nov"): "a"*64}
        self.old = {"prior_group": dict(kind="no_image", condition="us", songs=["prior"],
                                        samples=["c"*64], incomplete=True)}
        demo.write_json(self.base, dict(header, normal=self.prior, exceptions=self.old))
        self.write()
        self.inputs = self.analyze()

    def analyze(self):
        cal = self.b/"calibration.json"
        report = self.b/"report"
        cli.io.run(self.root, report, cal, addon=self.base, condition="jp")
        return load_inputs(self.root, report/"proposals.json", cal, addon=self.base, condition="jp")

    def write(self):
        with self.csv.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([cli.HEADER, *self.lines])

    def review(self):
        s = ReviewSession(self.inputs, self.work)
        out = self.b/"table"
        self.assertEqual(cli.run(self.inputs, self.csv, out), 2)
        path = out/"candidates.json"
        data = cli.parse(path.read_bytes())
        preview = cli.sheet.preview(s, data)
        self.assertEqual([v for v, k in preview], ["新規"]*2)
        s.apply_candidates(data, preview, path=path)
        self.assertEqual([d["status"] for d in s.decisions.values()], ["pending"]*2)
        s.approve_batch(list(s.decisions), imported=True)
        for i, song in enumerate(self.shared, 2):
            s.decide(f"chart_import_{i:03}", demo.chart_key(song, "nov"),
                     "example", manual=True, reason="synthetic shared sample")
        s.save()
        ReviewSession(self.inputs, self.work, resume=True).export(self.export)

    def run_plan(self, name, **kwargs):
        return cli.run(self.inputs, self.csv, self.b/name, work=self.work,
                       export=self.export, group="sample", **kwargs)

    def test_end_to_end(self):
        self.review()
        before = self.base.read_bytes()
        counts = self.run_plan("pre", exclude=[3])
        self.assertEqual((counts["held"], counts["shared_missing"]), (4, 18))
        preview = self.b/"pre/preview.json"
        self.assertFalse((preview.parent/"addon.json").exists())
        options = dict(preview=preview, apply=sha256(preview.read_bytes()).hexdigest(),
                       official=True, exclude=[3])
        for name in ("a", "b"):
            self.assertEqual(self.run_plan(name, **options)["reused"], 4)
        out = self.b/"a/addon.json"
        original = out.read_bytes()
        self.assertEqual(original, (self.b/"b/addon.json").read_bytes())
        addon = cli.parse(original)
        self.assertEqual(addon["exceptions"]["prior_group"], self.old["prior_group"])
        self.assertEqual(addon["normal"] | self.prior, addon["normal"])
        self.assertEqual(len(addon["normal"]), 7)
        self.assertEqual(len(addon["exceptions"]["sample"]["samples"]), 1)
        self.assertEqual(len(cli.parse((self.b/"a/local_approvals.json").read_bytes())), 2)
        self.assertEqual(len(cli.parse((self.b/"a/exceptions.json").read_bytes())["sample"]["approved_sources"]), 6)
        self.assertEqual(addon["normal"][demo.chart_key(self.normal, "APPEND")],
                         addon["normal"][demo.chart_key(self.normal, "nov")])
        self.assertNotIn(demo.chart_key(self.normal, "adv"), addon["normal"])
        for changes in (dict(official=False), dict(exclude=[]), {}):
            with self.assertRaises(ValueError):
                self.run_plan("bad" if changes else "a", **(options | changes))
        ledger = cli.parse(preview.read_bytes())
        ledger["rows"][0]["value"] = "1"*64
        demo.write_json(preview, ledger)
        options["apply"] = sha256(preview.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            self.run_plan("tampered", **options)
        self.assertFalse((self.b/"tampered").exists())
        self.assertEqual(original, out.read_bytes())
        self.assertEqual(before, self.base.read_bytes())

    def test_inputs(self):
        for index, value in [(7, self.lines[1][7]), (3, "adv"), (4, "4"), (12, "0"*64),
                             (8, "../chart_import_000"), (5, "未撮影"), (1, "three")]:
            with self.subTest(column=index):
                old = self.lines[0][index]
                self.lines[0][index] = value
                self.write()
                with self.assertRaises(ValueError):
                    cli.build(self.inputs, self.csv.read_bytes())
                self.lines[0][index] = old
        self.lines.append(self.lines[0])
        self.write()
        with self.assertRaises(ValueError):
            cli.build(self.inputs, self.csv.read_bytes())

    def test_schema_and_image(self):
        s = ReviewSession(self.inputs, self.work)
        data, _ = cli.build(self.inputs, self.csv.read_bytes())
        old = {k: v for k, v in data["rows"][0].items() if k in cli.sheet.FIELDS}
        self.assertEqual(cli.sheet.preview(s, dict(data, schema=1, rows=[old]))[0][0], "無効")
        with self.assertRaises(ValueError):
            cli.sheet.preview(s, dict(data, origin_master_sha256="a"*64))
        folder = self.root/"chart_import_000"
        for payload in ("{}", "bad", '{"capture_only":true}'):
            (folder/"meta.json").write_text(payload)
            with self.assertRaises(ValueError):
                cli.build(self.inputs, self.csv.read_bytes())
        (folder/"meta.json").unlink()
        demo.jacket(593).save(folder/"jacket.png")
        with self.assertRaises(ValueError):
            cli.run(self.inputs, self.csv, self.b/"changed")

    def test_non_sources(self):
        _, records = cli.build(self.inputs, self.csv.read_bytes())
        decisions = {r["source"]: dict(status="example" if r["shared"] else "approved",
                     key=k, digest=r["digest"], stable_normal=not r["shared"])
                     for k, r in records.items() if "source" in r}
        for change in (dict(status="pending"), dict(status="example"), dict(key=self.lines[4][7]),
                       dict(key=self.lines[1][7]), dict(stable_normal=False)):
            edited = decisions.copy()
            edited["chart_import_000"] = decisions["chart_import_000"] | change
            with self.assertRaises(ValueError):
                cli.reviewed(self.inputs, records, edited, "sample")
        with self.assertRaises(ValueError):
            cli.reuse(records, {self.lines[1][7]: "a"*64}, set())
        del records[self.lines[0][7]]
        with self.assertRaises(ValueError):
            cli.reuse(records, {}, set())

    def test_manifest_and_changed_image_block_application(self):
        self.review()
        self.run_plan("pre")
        preview = self.b/"pre/preview.json"
        options = dict(preview=preview, apply=sha256(preview.read_bytes()).hexdigest(), official=True)
        path = self.export/"decisions.json"
        saved = path.read_bytes()
        path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.run_plan("bad", **options)
        path.write_bytes(saved)
        demo.jacket(432).save(self.root/"chart_import_000/jacket.png")
        with self.assertRaises(ValueError):
            self.run_plan("bad", **options)
        self.assertFalse((self.b/"bad").exists())

    def test_exact_detection_boundary_and_different_song(self):
        _, records = cli.build(self.inputs, self.csv.read_bytes())
        actual = records[self.lines[0][7]]["value"]
        key = self.lines[1][7]
        for n in (16, 17):
            sample = f"{int(actual,16) ^ ((1 << n)-1):064x}"
            group = {"old": dict(kind="shared", condition="us", songs=self.shared,
                                 incomplete=True, samples=[sample])}
            _, blocked, _ = cli.reg.merge([(key, actual)], group, self.inputs.charts)
            self.assertEqual(bool(blocked), n == 16)
        _, blocked, _ = cli.reg.merge([(key, actual), (self.lines[4][7], actual)],
                                       {}, self.inputs.charts)
        self.assertEqual(len(blocked), 2)

    def test_preexisting_exception_and_reimport(self):
        self.review()
        self.run_plan("pre")
        p = self.b/"pre/preview.json"
        self.run_plan("result", preview=p, apply=sha256(p.read_bytes()).hexdigest(), official=True)
        other = self.b/"other"
        other.mkdir()
        empty = self.b/"empty"
        empty.mkdir()
        original = self.b/"result/addon.json"
        cli.reg.run(empty, other, [original])
        cli.reg.run(empty, other, [original])
        self.assertEqual(cli.parse(original.read_bytes()), cli.parse((other/"addon.json").read_bytes()))

    def test_cli_and_physical_checks(self):
        import sys
        with patch.object(sys, "argv", ["tool", "--root", str(self.root),
                "--report", str(self.b/"report/proposals.json"), "--calibration",
                str(self.b/"calibration.json"), "--csv", str(self.csv),
                "--addon", str(self.base), "--out", str(self.b/"via_cli")]):
            cli.main()
        source = self.inputs.rows[0]
        with patch.dict(source, capture_only=True), self.assertRaises(ValueError):
            cli.build(self.inputs, self.csv.read_bytes())
        for changes in ({"right_check": {}}, {"levels": [3, 8, 14, None]},
                        {"levels": [3, 9, 14, 17]}, {"slot": "adv"}):
            with patch.dict(source, changes):
                table, records = cli.build(self.inputs, self.csv.read_bytes())
                self.assertIn("hold", records[self.lines[0][7]])
                self.assertNotIn(source["source"], [r["source"] for r in table["rows"]])

    def test_catalog_set_including_uncaptured_and_shared(self):
        lines = self.lines
        for missing in ((1,), (8,), (2, 3, 5, 8, 10), (0, 7)):
            self.lines = [line for i, line in enumerate(lines) if i not in missing]
            self.write()
            with self.assertRaisesRegex(ValueError, "台帳不整合") as caught:
                cli.run(self.inputs, self.csv, self.b/"blocked")
            for i in missing:
                line = lines[i]
                self.assertIn(f"不足 {line[1]} / {line[3]} / {line[7]}", str(caught.exception))
            self.assertNotIn("CSV ", str(caught.exception))
        self.lines.append(lines[0][:7]+["bad"]+lines[0][8:])
        self.write()
        with self.assertRaises(ValueError) as caught:
            cli.build(self.inputs, self.csv.read_bytes())
        self.assertIn("bad", str(caught.exception))
        self.assertIn(lines[7][7], str(caught.exception))

    def test_missing_after_valid_preview(self):
        self.review()
        self.run_plan("pre")
        path = self.b/"pre/preview.json"
        before = path.read_bytes()
        del self.lines[1]
        self.write()
        for options in ({}, dict(preview=path, apply=sha256(before).hexdigest(), official=True)):
            with patch.object(cli, "plan") as plan, self.assertRaisesRegex(ValueError, "不足"):
                self.run_plan("bad", **options)
            plan.assert_not_called()
            self.assertFalse((self.b/"bad").exists())
        self.assertEqual(path.read_bytes(), before)

    def test_collect_all_and_resume(self):
        rows = deepcopy(self.inputs.rows)
        rows[1].update(right_check=dict(status="unverified", reason="right_uncertain"), reasons=[])
        rows[2].update(right_check=dict(status="conflict", reason="right_conflict",
                                        matched_slot="adv", matched_level=8))
        rows[3]["levels"][1] = None
        rows[3]["level_details"][1]["status"] = "uncertain"
        rows[4]["slot"] = None
        self.inputs = replace(self.inputs, rows=rows)
        out = self.b/"mixed"
        self.assertEqual(cli.run(self.inputs, self.csv, out), 1)
        holds = cli.parse((out/"holds.json").read_bytes())
        self.assertEqual(len(holds), 4)
        self.assertIn("right_uncertain", holds[0]["hold"]["reasons"])
        self.assertEqual(holds[0]["hold"]["measured"]["level_status"][3], "blank")
        self.assertEqual(holds[1]["hold"]["measured"]["right_check"]["matched_slot"], "adv")
        self.assertEqual(holds[2]["hold"]["measured"]["level_status"][1], "uncertain")
        self.assertEqual(holds[3]["hold"]["expected"]["slot"], "nov")
        self.assertTrue(all(r["line"] and r["source"] and r["song"] for r in holds))
        path = out/"candidates.json"
        data = cli.parse(path.read_bytes())
        inputs = contributor_inputs(self.inputs, self.csv)
        session = ReviewSession(inputs, self.work)
        session.apply_candidates(data, cli.sheet.preview(session, data), path=path)
        self.assertEqual(session.decisions[rows[0]["source"]]["status"], "pending")
        session.approve_batch([rows[0]["source"]], imported=True)
        session.save()
        restored = ReviewSession(inputs, self.work, resume=True)
        self.assertEqual(restored.decisions[rows[0]["source"]]["status"], "approved")
        with self.assertRaises(ValueError):
            ReviewSession(self.inputs, self.work, resume=True)
        for imported in (True, False):
            self.assertFalse(restored.batch_preview(data["held_sources"], imported=imported)["eligible"])

    def test_even_plausible_direct_and_inferred_blocked(self):
        # Both sides could match NOV perfectly while CSV expects ADV.
        a, b = self.lines[:2]
        a[5], b[5] = b[5], a[5]
        a[8:], b[8:] = b[8:], a[8:]
        self.write()
        for status in ("direct", "inferred"):
            rows = deepcopy(self.inputs.rows)
            row = rows[0]
            row.update(status=status, proposal_key=a[7], proposal_song=a[1], reasons=[])
            inputs = contributor_inputs(replace(self.inputs, rows=rows), self.csv)
            session = ReviewSession(inputs, self.b/status)
            source = row["source"]
            failures = session.batch_preview([source])["excluded"][source]
            self.assertTrue(any("読取保留" in r for r in failures))
            with self.assertRaises(ValueError):
                session.approve_batch([source])

    def test_all_held_no_plan_even_after_diagnostic_edit(self):
        self.review()
        self.run_plan("pre")
        path = self.b/"pre/preview.json"
        options = dict(preview=path, apply=sha256(path.read_bytes()).hexdigest(), official=True)
        self.run_plan("success", **options)
        kept = self.b/"success/addon.json"
        original = kept.read_bytes()
        rows = deepcopy(self.inputs.rows)
        for row in rows:
            row.update(right_check=dict(status="unverified", reason="right_uncertain"))
        self.inputs = replace(self.inputs, rows=rows)
        out = self.b/"all"
        self.assertEqual(cli.run(self.inputs, self.csv, out), 0)
        diag = out/"holds.json"
        self.assertEqual(len(cli.parse(diag.read_bytes())), 8)
        for attempt in ({}, options):
            if attempt:
                diag.unlink()
            else:
                demo.write_json(diag, [])
            with patch.object(cli, "plan") as plan, self.assertRaisesRegex(ValueError, "読取保留 8"):
                self.run_plan("blocked", exclude=[3], **attempt)
            plan.assert_not_called()
            self.assertFalse((self.b/"blocked").exists())
        self.assertEqual(kept.read_bytes(), original)

    def test_actual_reanalysis_after_missing_right_calibration(self):
        cal = self.b/"calibration.json"
        saved = cal.read_bytes()
        demo.write_json(cal, cli.parse(saved) | {"right": []})

        def fresh(name):
            report = self.b/name
            cli.io.run(self.root, report, cal, addon=self.base, condition="jp")
            return load_inputs(self.root, report/"proposals.json", cal, addon=self.base, condition="jp")

        self.inputs = fresh("uncertain")
        out = self.b/"diagnostic"
        self.assertEqual(cli.run(self.inputs, self.csv, out), 0)
        holds = cli.parse((out/"holds.json").read_bytes())
        self.assertEqual(len(holds), 8)
        self.assertIn("right_calibration_missing", holds[0]["hold"]["reasons"])
        cal.write_bytes(saved)
        self.inputs = fresh("corrected")
        self.review()
        self.run_plan("pre", exclude=[3])
        p = self.b/"pre/preview.json"
        result = self.run_plan("final", exclude=[3], preview=p,
                               apply=sha256(p.read_bytes()).hexdigest(), official=True)
        self.assertEqual((result["excluded"], result["reused"]), (1, 4))

    def assert_export_blocked(self, session, count):
        out = self.b/"blocked-export"
        with self.assertRaisesRegex(ValueError, f"読取保留 {count} 件.*再解析"):
            session.export(out)
        self.assertFalse(out.exists())
        with self.assertRaisesRegex(ValueError, "読取保留"):
            session._export_decisions()

    def test_missing_right_cannot_approve_or_export(self):
        cal = self.b/"calibration.json"
        demo.write_json(cal, cli.parse(cal.read_bytes()) | {"right": []})
        report = self.b/"no-right"
        cli.io.run(self.root, report, cal, addon=self.base, condition="jp")
        inputs = load_inputs(self.root, report/"proposals.json", cal, addon=self.base, condition="jp")
        s = ReviewSession(contributor_inputs(inputs, self.csv), self.work)
        source, key = "chart_import_000", self.lines[0][7]
        self.assertEqual(len(s._reading_holds), 8)
        self.assertFalse(s.batch_preview([source])["eligible"])
        self.assert_export_blocked(s, 8)
        for status in ("approved", "example"):
            with self.assertRaisesRegex(ValueError, "読取保留.*再解析"):
                s.decide(source, key, status, manual=True, stable_normal=status=="approved",
                         reason="synthetic test")
            self.assertEqual(s.decisions, {})
        s.decide(source, self.lines[1][7], "pending", manual=True, corrected=True, reason="correction")
        before = deepcopy(s.decisions)
        with self.assertRaisesRegex(ValueError, "読取保留"):
            s.decide(source, self.lines[1][7], "approved", manual=True, stable_normal=True,
                     confirmed_same_song=True, reason="reviewed")
        self.assertEqual(s.decisions, before)
        s.save()
        self.assert_export_blocked(s, 8)

    def mixed_sheet(self):
        a, b = self.lines[:2]
        a[5], b[5] = b[5], a[5]
        a[8:], b[8:] = b[8:], a[8:]
        self.write()
        out = self.b/"mixed-table"
        cli.run(self.inputs, self.csv, out)
        path = out/"candidates.json"
        return path, cli.parse(path.read_bytes())

    def test_partial_export_independent_of_decision_and_diagnostics(self):
        path, data = self.mixed_sheet()
        inputs = contributor_inputs(self.inputs, self.csv)
        s = ReviewSession(inputs, self.work)
        self.assert_export_blocked(s, 1)
        s.apply_candidates(data, cli.sheet.preview(s, data), path=path)
        good, held = "chart_import_001", "chart_import_000"
        s.approve_batch([good], imported=True)
        s.decide("chart_import_002", self.lines[7][7], "example", manual=True, reason="verified")
        s.save()
        self.assertNotIn(held, s.decisions)
        expected = deepcopy(s.decisions)
        self.assert_export_blocked(s, 1)
        demo.write_json(path.with_name("holds.json"), [])
        s = ReviewSession(inputs, self.work, resume=True)
        self.assertEqual(s.decisions, expected)
        with self.assertRaisesRegex(ValueError, "読取保留"):
            s.decide(held, self.lines[0][7], "approved", manual=True,
                     stable_normal=True, reason="attempt")
        self.assertEqual(s.decisions, expected)
        self.assert_export_blocked(s, 1)
        path.with_name("holds.json").unlink()
        for status in ("pending", "rejected", "reshoot"):
            s.decide(held, self.lines[0][7], status, manual=True, reason="not approved")
            s.save()
            s = ReviewSession(inputs, self.work, resume=True)
            self.assertEqual(s.decisions[held]["status"], status)
            self.assertEqual(s.decisions[good], expected[good])
            self.assert_export_blocked(s, 1)

    def test_late_sheet_quarantines_existing_batch_or_manual_without_erasing(self):
        path, data = self.mixed_sheet()
        for linked in (True, False):
            with self.subTest(linked=linked):
                work = self.b/str(linked)
                s = ReviewSession(self.inputs, work)
                held, key = "chart_import_000", self.lines[0][7]
                if linked:
                    s.decide(held, key, "approved", manual=True, stable_normal=True,
                             reason="confirmed before import")
                else:
                    # The old source was provisionally mapped by an earlier sheet.
                    a, b = self.lines[:2]
                    a[5], b[5] = b[5], a[5]
                    a[8:], b[8:] = b[8:], a[8:]
                    self.write()
                    prior, _ = cli.build(self.inputs, self.csv.read_bytes())
                    s.apply_candidates(prior, cli.sheet.preview(s, prior))
                    s.approve_batch([held], imported=True)
                s.save()
                success = self.b/("original-"+str(linked))
                s.export(success)
                original = {p.name: p.read_bytes() for p in success.iterdir()}
                before = deepcopy(s.decisions[held])
                s.apply_candidates(data, cli.sheet.preview(s, data), path=path if linked else None)
                self.assertEqual(s.decisions[held], before)
                self.assert_export_blocked(s, 1)
                s.save()
                resumed = ReviewSession(self.inputs, work, resume=True)
                self.assertEqual(resumed.decisions[held], before)
                self.assert_export_blocked(resumed, 1)
                with self.assertRaisesRegex(ValueError, "読取保留"):
                    resumed.export(success)
                self.assertEqual(original, {p.name: p.read_bytes() for p in success.iterdir()})
