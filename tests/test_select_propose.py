"""Independent synthetic CLI regressions for the offline proposal-only tool."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from tools import demo_select_propose as demo


REPO = Path(__file__).resolve().parents[1]


def inventory(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


def rows_by_source(result):
    return {row["source"]: row for row in result["rows"]}


def registration_digest(folder):
    """The PR 1 digest intentionally includes the literal backslash-zero separator."""
    digest = hashlib.sha256()
    for path in sorted(folder.glob("*.png")):
        digest.update(path.name.encode() + b"\\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class ProposalCLITests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "demo"
        self.root = demo.generate(self.base)
        self.master = self.base / "master.json"
        self.calibration = self.base / "calibration.json"

    def cli(self, out, *extra, succeeds=True, root=None, master=None, calibration=None):
        # No external applications, device access, network or real master.
        cmd = [sys.executable, "-B", "-m", "tools.select_propose",
               str(self.root if root is None else root), str(out),
               "--calibration", str(self.calibration if calibration is None else calibration),
               "--synthetic-master", str(self.master if master is None else master),
               *map(str, extra)]
        env = dict(os.environ, HTTP_PROXY="http://127.0.0.1:1",
                   HTTPS_PROXY="http://127.0.0.1:1", ALL_PROXY="http://127.0.0.1:1")
        completed = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True,
                                   text=True, encoding="utf-8", timeout=30)
        if succeeds:
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertTrue((out / "proposals.html").is_file())
            result = json.loads((out / "proposals.json").read_text(encoding="utf-8"))
            return result
        self.assertNotEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return completed

    def test_independent_expected_proposals_and_hashes(self):
        original = inventory(self.root)
        result = self.cli(self.base / "proposals")
        rows = rows_by_source(result)
        self.assertEqual(set(rows), {p.name for p in self.root.iterdir()})
        self.assertEqual(len(result["rows"]), 9)
        self.assertEqual(result["schema"], "select-jacket-proposals-v1")
        self.assertEqual(result["approval"], "unapproved")
        self.assertIsNone(result["addon"])
        self.assertEqual(result["master"]["master"], hashlib.sha256(self.master.read_bytes()).hexdigest())
        self.assertEqual(result["counts"]["total"], 9)
        self.assertEqual(sum(result["counts"][status] for status in ("direct", "inferred", "review", "invalid")), 9)
        self.assertEqual(result["counts"]["unique_proposed_charts"], 5)
        for slot in demo.SLOTS:
            source = f"chart_A_{slot}"
            row = rows[source]
            self.assertEqual(row["status"], "direct" if slot == "nov" else "inferred", row)
            self.assertEqual(row["proposal_key"], demo.chart_key("A", slot), row)
            self.assertEqual(row["proposal_song"], "A", row)
            self.assertEqual(row["slot"], slot, row)
            self.assertEqual(row["levels"], list(demo.LEVELS))
            self.assertEqual(row["digest"], registration_digest(self.root / source))
            with Image.open(self.root / source / "jacket.png") as image:
                self.assertEqual(row["hash8"], demo.old_hash(image))
                self.assertEqual(row["hash16"], demo.new_hash(image))
        self.assertEqual(len({rows[f"chart_A_{slot}"]["hash16"] for slot in demo.SLOTS}), 4)
        self.assertEqual(rows["chart_B_nov"]["status"], "direct")
        self.assertEqual(rows["chart_B_nov"]["proposal_key"], demo.chart_key("B", "nov"))
        # B deliberately exercises an old ROI boundary: moving x by one pixel
        # changes a bit even though the actual title remains recognizable.
        for source in ("chart_B_nov", "chart_C_nov", "chart_C_adv"):
            with Image.open(self.root / source / "jacket.png") as image:
                self.assertEqual(rows[source]["hash8"], demo.old_hash(image))
                self.assertEqual(rows[source]["hash16"], demo.new_hash(image))
                self.assertNotEqual(demo.old_hash(image), demo.ahash(image, (17, 17, 369, 369), 8))
        for source in ("chart_C_nov", "chart_C_adv", "chart_transition", "chart_missing"):
            self.assertIn(rows[source]["status"], ("review", "invalid"), rows[source])
            self.assertIsNone(rows[source]["proposal_key"])
            self.assertTrue(rows[source]["reasons"])
        self.assertEqual(rows["chart_C_nov"]["group_id"], rows["chart_C_adv"]["group_id"])
        self.assertTrue(rows["chart_C_nov"]["group_id"])
        self.assertEqual(rows["chart_transition"]["status"], "invalid")
        self.assertEqual(rows["chart_missing"]["status"], "invalid")
        self.assertEqual(inventory(self.root), original)

    def test_deterministic_json_and_meta_recomputed(self):
        # A second output for identical input must be byte reproducible.
        first = self.base / "first"
        second = self.base / "second"
        rows = rows_by_source(self.cli(first))
        self.cli(second)
        self.assertEqual((first / "proposals.json").read_bytes(),
                         (second / "proposals.json").read_bytes())
        meta = self.root / "chart_A_nov" / "meta.json"
        demo.write_json(meta, {"stable": False})
        changed = rows_by_source(self.cli(self.base / "changed"))
        self.assertEqual(changed["chart_A_nov"]["digest"], rows["chart_A_nov"]["digest"])
        self.assertIn(changed["chart_A_nov"]["status"], ("review", "invalid"))
        # Invalidated anchor must no longer supply other-slot evidence.
        for slot in demo.SLOTS[1:]:
            self.assertFalse(changed[f"chart_A_{slot}"]["status"] in ("direct", "inferred"),
                             changed[f"chart_A_{slot}"])

    def test_unknown_song_all_legacy_slots_withdrawn(self):
        master = json.loads(self.master.read_text(encoding="utf-8"))
        for entries in master["jacket"].values():
            entries.pop("A", None)
        absent = self.base / "absent.json"
        demo.write_json(absent, master)
        rows = rows_by_source(self.cli(self.base / "without-A", master=absent))
        for slot in demo.SLOTS:
            row = rows[f"chart_A_{slot}"]
            self.assertIn(row["status"], ("review", "invalid"))
            self.assertIsNone(row["proposal_key"])
        self.assertEqual(rows["chart_B_nov"]["status"], "direct")

    def test_evaluation_only_exclusion_keeps_all_captures_and_master(self):
        # Evaluation has an explicit non-CLI entry point. Remove a song's
        # entire legacy family, not a single held-out difficulty, retaining
        # all observations and the original master identity.
        from tools.select_propose import calculate
        before = inventory(self.root)
        master_before = self.master.read_bytes()
        result = calculate(self.root, self.calibration, synthetic_master=self.master,
                           exclude_songs=("A",))
        self.assertEqual(result["counts"]["total"], 9)
        self.assertEqual(result["settings"]["evaluation_excluded_songs"], ["A"])
        self.assertEqual(result["master"]["master"], hashlib.sha256(master_before).hexdigest())
        rows = rows_by_source(result)
        for slot in demo.SLOTS:
            self.assertIsNone(rows[f"chart_A_{slot}"]["proposal_key"])
        self.assertEqual(rows["chart_B_nov"]["status"], "direct")
        self.assertEqual(self.master.read_bytes(), master_before)
        self.assertEqual(inventory(self.root), before)

    def test_rank_before_level_filter_does_not_promote_second_place(self):
        master = json.loads(self.master.read_text(encoding="utf-8"))
        original = int(master["jacket"]["nov"]["A"], 16)
        master["titles"]["E"] = ["Synthetic E", "Artist E", "", 4, 8, 14, 17]
        master["jacket"]["nov"]["E"] = f"{original:016x}"  # distance zero, but wrong levels
        master["jacket"]["nov"]["A"] = f"{original ^ 15:016x}"  # distance 4, levels match
        wrong = self.base / "wrong-nearest.json"
        demo.write_json(wrong, master)
        rows = rows_by_source(self.cli(self.base / "wrong-nearest", master=wrong))
        self.assertIn(rows["chart_A_nov"]["status"], ("review", "invalid"))
        self.assertIsNone(rows["chart_A_nov"]["proposal_key"])
        for slot in demo.SLOTS[1:]:
            self.assertIsNone(rows[f"chart_A_{slot}"]["proposal_key"])

    def test_legacy_append_without_master_chart_not_a_candidate(self):
        master = json.loads(self.master.read_text(encoding="utf-8"))
        master["titles"]["E"] = ["Synthetic E", "Artist E", "", 3, 8, 14, 0]
        with Image.open(self.root / "chart_A_APPEND" / "jacket.png") as image:
            master["jacket"]["APPEND"]["E"] = demo.old_hash(image)
        revised = self.base / "phantom.json"
        demo.write_json(revised, master)
        rows = rows_by_source(self.cli(self.base / "phantom", master=revised))
        # No false direct matching to nonexistent APPEND. A is still inferable.
        self.assertEqual(rows["chart_A_APPEND"]["status"], "inferred", rows["chart_A_APPEND"])
        self.assertEqual(rows["chart_A_APPEND"]["proposal_key"], demo.chart_key("A", "APPEND"))

    def test_duplicate_and_unrelated_capture_do_not_strengthen_identity(self):
        normal = rows_by_source(self.cli(self.base / "baseline"))
        shutil.copytree(self.root / "chart_A_nov", self.root / "chart_anchor_duplicate")
        # A separate independently invalid capture cannot become a source of evidence.
        demo.capture(self.root, "chart_added", demo.jacket(12345), "nov", title_seed=777,
                     meta={"transition": True})
        current = rows_by_source(self.cli(self.base / "expanded"))
        for source in normal:
            self.assertEqual(current[source]["status"], normal[source]["status"])
            self.assertEqual(current[source]["proposal_key"], normal[source]["proposal_key"])
        self.assertEqual(current["chart_anchor_duplicate"]["digest"], current["chart_A_nov"]["digest"])

    def test_right_conflict_vs_unverified_and_partial_digit(self):
        # An absent right reference is not a successful independent match.
        calibration = json.loads(self.calibration.read_text(encoding="utf-8"))
        calibration.pop("right")
        no_right = self.base / "no-right.json"
        demo.write_json(no_right, calibration)
        rows = rows_by_source(self.cli(self.base / "no-right", calibration=no_right))
        self.assertEqual(rows["chart_A_nov"]["right_check"]["status"], "unverified")
        # A known but different right badge poisons the anchor.
        demo.difficulty_image("adv", 8).save(self.root / "chart_A_nov" / "difficulty.png")
        # Remove the leading digit from B rather than turning it into zero.
        with Image.open(self.root / "chart_B_nov" / "levels.png") as src:
            modified = src.convert("RGB")
        modified.paste("black", (47, 20, 74, 70))
        modified.save(self.root / "chart_B_nov" / "levels.png")
        rows = rows_by_source(self.cli(self.base / "conflict-and-partial"))
        self.assertEqual(rows["chart_A_nov"]["right_check"]["status"], "conflict")
        for slot in demo.SLOTS:
            self.assertIsNone(rows[f"chart_A_{slot}"]["proposal_key"])
        self.assertEqual(rows["chart_B_nov"]["level_details"][0]["status"], "partial")
        self.assertIsNone(rows["chart_B_nov"]["levels"][0])
        self.assertIsNone(rows["chart_B_nov"]["proposal_key"])

    def test_right_transition_conflict_with_other_background_disqualifies_anchor(self):
        # Only A NOV has direct evidence. Same slot and wrong level on the
        # right, using a background from the left's expected label, must
        # not seed any other slot. Keep the calibrated JSON format unchanged.
        spec = json.loads(self.calibration.read_text(encoding="utf-8"))
        ref = self.base / "reference" / "right_nov.png"
        demo.difficulty_image("nov", 3, (86, 40, 48)).save(ref)
        demo.difficulty_image("nov", 8, (146, 87, 89)).save(
            self.base / "reference" / "right_nov8.png")
        spec["right"].append({"image": "reference/right_nov8.png", "slot": "nov", "level": 8})
        demo.write_json(self.calibration, spec)
        control = rows_by_source(self.cli(self.base / "r10-control"))
        self.assertEqual(control["chart_A_nov"]["status"], "direct")
        self.assertEqual(control["chart_A_exh"]["status"], "inferred")
        demo.difficulty_image("nov", 8, (86, 40, 48)).save(
            self.root / "chart_A_nov" / "difficulty.png")
        rows = rows_by_source(self.cli(self.base / "r10-transition"))
        check = rows["chart_A_nov"]["right_check"]
        self.assertEqual(check["status"], "conflict", check)
        self.assertEqual(check["slot_details"]["value"], "nov")
        self.assertEqual(check["level_details"]["value"], 8)
        for slot in demo.SLOTS:
            self.assertIsNone(rows[f"chart_A_{slot}"]["proposal_key"])
        self.assertEqual(rows["chart_B_nov"]["status"], "direct")

    def test_partial_right_calibration_cli_separates_unknown_and_conflict(self):
        # A's actual left level is 6, while the right can be on 8 during
        # selection switch. 8 is deliberately absent from right templates.
        levels = (6, 8, 14, 17)
        master = json.loads(self.master.read_text(encoding="utf-8"))
        master["titles"]["A"][3:7] = levels
        master["titles"]["D"][3:7] = levels  # compatible runner-up
        demo.write_json(self.master, master)
        for slot in demo.SLOTS:
            folder = self.root / f"chart_A_{slot}"
            demo.levels_image(levels, slot).save(folder / "levels.png")
        def dim(slot, level):
            return demo.difficulty_image(slot, level).point(lambda x: round(x*205/255))
        spec = json.loads(self.calibration.read_text(encoding="utf-8"))
        spec["right"] = []
        for slot, level in (("nov", 6), ("adv", 13), ("exh", 15), ("APPEND", 18)):
            name = f"reference/r12_{slot}_{level}.png"
            dim(slot, level).save(self.base / name)
            spec["right"].append({"image": name, "slot": slot, "level": level})
        demo.write_json(self.calibration, spec)
        anchor = self.root / "chart_A_nov" / "difficulty.png"
        dim("nov", 6).save(anchor)
        control = rows_by_source(self.cli(self.base / "r12-known"))
        self.assertEqual(control["chart_A_nov"]["right_check"]["status"], "match")
        self.assertEqual(control["chart_A_nov"]["status"], "direct")
        # Unknown right glyph does not falsely match 6, but the other
        # evidence still permits an explicitly unapproved proposal.
        dim("nov", 8).save(anchor)
        out = self.base / "r12-unknown"
        result = self.cli(out)
        rows = rows_by_source(result)
        check = rows["chart_A_nov"]["right_check"]
        self.assertEqual(result["approval"], "unapproved")
        self.assertEqual(check["status"], "unverified", check)
        self.assertIsNone(check["matched_level"])
        self.assertTrue(check["visual_review_required"])
        self.assertEqual(rows["chart_A_nov"]["status"], "direct")
        self.assertEqual(rows["chart_A_nov"]["proposal_key"], demo.chart_key("A", "nov"))
        self.assertEqual(result["calibration"]["settings"]["right_level_max_mse"], .010)
        self.assertEqual(result["calibration"]["settings"]["right_level_max_relative_mse"], .04)
        html = (out / "proposals.html").read_text(encoding="utf-8")
        self.assertIn("右欄未照合・要目視確認", html)
        # Adding the right glyph from another slot makes this a trustworthy
        # level contradiction. This time A cannot seed any other slot.
        name = "reference/r12_adv_8.png"
        dim("adv", 8).save(self.base / name)
        spec["right"].append({"image": name, "slot": "adv", "level": 8})
        demo.write_json(self.calibration, spec)
        rows = rows_by_source(self.cli(self.base / "r12-conflict"))
        check = rows["chart_A_nov"]["right_check"]
        self.assertEqual(check["status"], "conflict", check)
        self.assertEqual(check["matched_level"], 8)
        self.assertIn("right_conflict", rows["chart_A_nov"]["reasons"])
        for slot in demo.SLOTS:
            self.assertIsNone(rows[f"chart_A_{slot}"]["proposal_key"])

    def test_known_no_image_region_and_disqualified_anchor(self):
        with Image.open(self.root / "chart_A_nov" / "jacket.png") as image:
            sample = demo.new_hash(image)
        addon = {
            "algorithm": "select_ahash16_v1",
            "master": hashlib.sha256(self.master.read_bytes()).hexdigest(),
            "version": "demo",
            "screen": "select",
            "normal": {},
            "exceptions": {
                "placeholder": {"kind": "no_image", "condition": "jp", "songs": [],
                                "samples": [sample], "incomplete": True}
            },
        }
        addon_path = self.base / "addon.json"
        demo.write_json(addon_path, addon)
        before = addon_path.read_bytes()
        rows = rows_by_source(self.cli(self.base / "with-jp", "--addon", addon_path, "--condition", "jp"))
        for slot in demo.SLOTS:
            self.assertIsNone(rows[f"chart_A_{slot}"]["proposal_key"], rows[f"chart_A_{slot}"])
        self.assertEqual(rows["chart_B_nov"]["status"], "direct")
        rows = rows_by_source(self.cli(self.base / "other-region", "--addon", addon_path, "--condition", "other"))
        self.assertEqual(rows["chart_A_nov"]["status"], "direct")
        self.assertEqual(addon_path.read_bytes(), before)
        # Existing addon master mismatch is a global validation failure.
        addon["master"] = "0" * 64
        demo.write_json(addon_path, addon)
        self.cli(self.base / "invalid-addon", "--addon", addon_path, succeeds=False)
        self.assertFalse((self.base / "invalid-addon").exists())

    def test_html_is_escaped_and_local(self):
        master = json.loads(self.master.read_text(encoding="utf-8"))
        marker = "<script>alert('disabled')</script>"
        master["titles"]["A"][0] = marker
        revised = self.base / "escaped.json"
        demo.write_json(revised, master)
        out = self.base / "escaped"
        rows = rows_by_source(self.cli(out, master=revised))
        self.assertEqual(rows["chart_A_nov"]["proposal_key"], demo.chart_key("A", "nov"))
        html = (out / "proposals.html").read_text(encoding="utf-8")
        self.assertNotIn(marker, html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("title_right.png", html)
        self.assertIn("difficulty.png", html)
        self.assertNotIn("data:image", html)
        self.assertNotIn("https://", html)

    def test_no_overwrite_protected_data_even_on_failure(self):
        # Old registration data and an interrupted transaction are independent of PR 4.
        old = self.base / "registration"
        old.mkdir()
        for name in ("review.json", "review.html", "decisions.json", "addon.json",
                     "local_approvals.json", "exceptions.json", "approval.json",
                     "addon.transaction", "addon.next"):
            (old / name).write_bytes(b"old protected record " + name.encode())
        protected = inventory(old)
        capture_before = inventory(self.root)
        self.cli(self.root, succeeds=False)
        self.cli(self.root / "chart_A_nov" / "nested", succeeds=False)
        self.cli(self.base, succeeds=False)
        invalid = self.base / "bad-calibration.json"
        invalid.write_text("{BROKEN", encoding="utf-8")
        self.cli(self.base / "bad-output", calibration=invalid, succeeds=False)
        self.assertEqual(inventory(old), protected)
        self.assertEqual(inventory(self.root), capture_before)
        self.assertFalse((self.base / "bad-output" / "proposals.json").exists())
        # Also test a legal proposal run in a clean directory while leaving
        # neighboring approval data untouched.
        self.cli(self.base / "safe-output")
        self.assertEqual(inventory(old), protected)

    def test_existing_output_and_links_rejected_without_changes(self):
        output = self.base / "prior"
        self.cli(output)
        prior = inventory(output)
        old = inventory(self.root)
        self.cli(output, succeeds=False)
        self.assertEqual(inventory(output), prior)
        self.assertEqual(inventory(self.root), old)
        # A linked output (or linked parent) may point at registration state.
        link = self.base / "linked-output"
        try:
            link.symlink_to(output, target_is_directory=True)
        except (OSError, NotImplementedError):
            return  # Windows may not permit link creation without elevation.
        self.cli(link, succeeds=False)
        self.cli(link / "nested", succeeds=False)
        self.assertEqual(inventory(output), prior)
        self.assertFalse((output / "nested").exists())

    def test_linked_capture_is_never_a_second_anchor(self):
        external = self.base / "external"
        shutil.copytree(self.root / "chart_A_nov", external)
        before = inventory(external)
        link = self.root / "chart_linked"
        try:
            link.symlink_to(external, target_is_directory=True)
            (self.root / "chart_file_link").symlink_to(external / "jacket.png")
            (self.root / "chart_broken_link").symlink_to(external / "missing")
        except (OSError, NotImplementedError):
            return  # Link creation requires elevation on some Windows setups.
        (self.root / "chart_plain_file").write_text("Not a directory", encoding="utf-8")
        result = self.cli(self.base / "linked-capture")
        rows = rows_by_source(result)
        for source in ("chart_linked", "chart_file_link", "chart_broken_link", "chart_plain_file"):
            self.assertEqual(rows[source]["status"], "invalid")
            self.assertIsNone(rows[source]["proposal_key"])
            self.assertIsNone(rows[source]["digest"])
            self.assertIsNone(rows[source].get("duplicate_of"))
        self.assertEqual(result["counts"]["total"], 13)
        self.assertEqual(result["counts"]["duplicate_captures"], 0)
        self.assertEqual(inventory(external), before)

    def test_concurrent_output_reservation_never_replaces_existing_directory(self):
        from tools import select_propose as cli
        out = self.base / "raced-output"
        original = cli.check_output
        count = 0

        def race(*args, **kwargs):
            nonlocal count
            original(*args, **kwargs)
            count += 1
            if count == 2:
                # Concurrent creation immediately after the final validation.
                out.mkdir()
        with patch.object(cli, "check_output", side_effect=race):
            with self.assertRaises(FileExistsError):
                cli.run(self.root, out, self.calibration, synthetic_master=self.master)
        self.assertTrue(out.is_dir())
        self.assertEqual(list(out.iterdir()), [])

    def test_output_failure_preserves_unrelated_concurrent_file(self):
        from tools import select_propose as cli
        out = self.base / "interrupted-output"
        original = Path.open

        def fail(path, *args, **kwargs):
            if path == out / "proposals.json":
                (out / "unrelated.dat").write_bytes(b"new external data")
                raise OSError("synthetic output failure")
            return original(path, *args, **kwargs)
        with patch.object(Path, "open", fail):
            with self.assertRaisesRegex(OSError, "synthetic output failure"):
                cli.run(self.root, out, self.calibration, synthetic_master=self.master)
        self.assertEqual(inventory(out), {"unrelated.dat": hashlib.sha256(b"new external data").hexdigest()})
        self.assertFalse((out / "proposals.json").exists())

    def test_cli_entry_does_not_import_gui_or_application_state(self):
        script = """
import sys
from tools import select_propose
sys.argv = ["select_propose", *sys.argv[1:]]
select_propose.main()
for name in ("src.funcs", "src.classes", "stream_helper_core", "PySide6", "obsws_python"):
    assert name not in sys.modules, name
"""
        out = self.base / "no-gui"
        completed = subprocess.run(
            [sys.executable, "-B", "-c", script, str(self.root), str(out), "--calibration",
             str(self.calibration), "--synthetic-master", str(self.master)],
            cwd=REPO, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertTrue((out / "proposals.json").is_file())

    def test_demo_refuses_nonempty_destination(self):
        before = inventory(self.base)
        with self.assertRaises(ValueError):
            demo.generate(self.base)
        self.assertEqual(inventory(self.base), before)


if __name__ == "__main__":
    unittest.main()
