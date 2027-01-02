"""R9 comparison: synthetic captures only. No commits or uv required."""
from contextlib import redirect_stderr, redirect_stdout
import csv
from functools import partial
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import demo_select_propose as demo, select_compare as comparison
from tools import select_propose as proposal, select_review_inputs as inputs
from tools.select_progress import cli_progress


class ComparisonTests(unittest.TestCase):
    def test_modes_preserve_preview_and_count_current_calls(self):
        with TemporaryDirectory() as td:
            base = Path(td).resolve() / "比較"
            root = demo.generate(base)
            cal, master = base/"calibration.json", base/"master.json"
            old = base / "baseline"
            old.mkdir()
            sheet = base / "candidates.json"
            demo.write_json(sheet, dict(schema=1, origin_master_sha256="1"*64, rows=[]))
            # Isolate the two old-commit processes; they cannot be assumed
            # present in CI's checkout. Count only the current interpreter.
            calculate = proposal.calculate
            original = calculate(root, cal, synthetic_master=master)

            def legacy(command, **kwargs):
                dest = Path(command[-2])
                dest.mkdir()
                demo.write_json(dest/"proposals.json", original)

            results = []
            for fast in (True, False):
                out = base / str(fast)
                stdout, stderr = io.StringIO(), io.StringIO()
                with (
                    patch.object(comparison, "git", side_effect=[comparison.BASE, "", "", "new"]),
                    patch.object(comparison.subprocess, "run", side_effect=legacy),
                    patch.object(inputs, "generate_inputs", partial(inputs.generate_inputs, synthetic_master=master)),
                    patch.object(comparison, "load_inputs", partial(inputs.load_inputs, synthetic_master=master)),
                    patch.object(proposal, "calculate", wraps=calculate) as count,
                    redirect_stdout(stdout), redirect_stderr(stderr), cli_progress(),
                ):
                    comparison.compare(root, cal, old, out, sheet, fast=fast)
                self.assertEqual(count.call_count, 1 if fast else 2)
                summary = json.loads(stdout.getvalue())
                self.assertEqual(summary, json.loads((out/"summary.json").read_text(encoding="utf8")))
                self.assertEqual(summary["analyses"], 2 + count.call_count)
                self.assertIsNone(summary["eligibility"]["r6"])
                for label in ("旧処理v2", "旧処理v3", "新処理v3", "候補表プレビュー", "独立再検証"):
                    self.assertIn(label, stderr.getvalue())
                self.assertEqual("短縮" in stderr.getvalue(), fast)
                results.append((summary["after_import"], (out/"eligibility.csv").read_bytes()))
                with self.assertRaises(ValueError):
                    comparison.compare(root, cal, old, out)
            self.assertEqual(*results)

    def test_single_root_is_an_eligibility_delta_not_a_destination_change(self):
        rows = {s: dict(proposal_key=s, proposal_song="A", slot=s)
                for s in ("nov", "adv", "exh", "mxm")}
        old = dict(rows, adv=dict(rows["adv"], proposal_song="B", proposal_key="other"))
        normal = dict(eligible=["nov", "adv"], changes=[dict(source="nov"),
                      dict(source="adv", single_root="nov")], excluded={"mxm": ["個別"]})
        manual = dict(eligible=["exh"], excluded={})
        with TemporaryDirectory() as td:
            dest = Path(td) / "result.csv"
            stats = comparison.write_eligibility(dest, old, rows, rows, normal, manual, ([], ["exh"]))
            self.assertEqual(stats["r6"]["combined"], dict(added=1, lost=0, total=2))
            self.assertEqual(stats["r7"], dict(added=1, lost=0, total=3))
            self.assertEqual(stats["contradictions"], 1)
            with dest.open(encoding="utf-8-sig", newline="") as f:
                data = [{k: json.loads(v) for k, v in row.items()} for row in csv.DictReader(f)]
            self.assertTrue(all(row["proposed"] == row["after_sheet"] for row in data))
            self.assertEqual(data[1]["r7_root"], "nov")
            self.assertEqual(data[-1]["individual_reasons"], ["個別"])
