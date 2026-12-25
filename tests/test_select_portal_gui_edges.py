"""Portal text is view-only; all proposal/approval/assignment keys stay raw."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.select_addon import catalog
from tools import demo_select_propose as demo, select_propose as proposal
from tools.select_portal_text import portal_display
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs
from tools.select_review_ledger import filter_missing
from tools.select_review_ui import (batch_preview_text, chart_identity, chart_label,
                                    chart_search, detail_data, group_label,
                                    ledger_search_text, review_detail_text, safe_tooltip)

RAW = "&#8364;omet popcorn"
VISIBLE = "€omet popcorn"
KEY = "d35da44d79f84be9f57b0c05886ed9b8b2b1e217f3f2a11a2307d7555d58fd48"


class CompleteReferences(unittest.TestCase):
    def test_invalid_numeric_and_incomplete_references_remain_literal(self):
        for raw in ("&#;", "&#x;", "&#xQ;", "&#-1;", "&#0;", "&#xD800;", "&#x110000;",
                    "&#1114112;", "&#xFDD0;", "&#x10FFFF;", "&#x80;", "&#1;", "&#127;",
                    "&#x20AC", "&copy", "&bogus;", "&notit;", "&", "A & B", "&#９;", "&#" + "9" * 10000 + ";"):
            with self.subTest(raw=raw[:128]):
                self.assertEqual(portal_display(raw), raw)

    def test_known_complete_references_once_without_normalization(self):
        for raw, visible in (
                ("&#0008364;", "€"), ("&#X20AC;", "€"), ("&#x1F600;", "😀"),
                ("&lt;tag&gt;", "<tag>"), ("&NotEqualTilde;", "≂\u0338"),
                ("&amp;#8364;", "&#8364;"), ("&amp;amp;", "&amp;"),
                ("A&copy; B", "A© B"), ("Applique&#769;", "Applique\u0301"),
                ("&lt;tag&gt; &amp; &notit; &#8364", "<tag> & &notit; &#8364")):
            with self.subTest(raw=raw):
                self.assertEqual(portal_display(raw), visible)

    def test_tooltip_only_escapes_already_decoded_text(self):
        raw = "&lt;img src=&quot;x&quot;&gt; &amp;#8364;"
        shown = portal_display(raw)
        self.assertEqual(shown, '<img src="x"> &#8364;')
        self.assertEqual(safe_tooltip(shown),
                         "<qt>&lt;img src=&quot;x&quot;&gt; &amp;#8364;</qt>")


class MasterIdentity(unittest.TestCase):
    def test_public_master_search_and_key_bytes(self):
        master, charts, header = proposal.load_master()
        if header["master"] == "75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78":
            self.assertEqual((len(master["titles"]), len(charts)), (2313, 8629))
        expected = {sha256((song + suffix).encode("utf-8")).hexdigest(): (song, row[0])
                    for song, row in master["titles"].items()
                    for suffix, level in zip(("novice", "advanced", "exhaust", "maximum"), row[3:7])
                    if level}
        self.assertEqual(expected, {k: (row["song"], row["title"]) for k, row in charts.items()})
        before = deepcopy(master)
        before_charts = deepcopy(charts)
        visible = chart_search(charts, VISIBLE, master=master)
        self.assertEqual(visible, chart_search(charts, RAW, master=master))
        self.assertEqual(len(visible), 4)
        self.assertIn(KEY, visible)
        self.assertIn("pan", chart_label(charts, KEY, master))
        self.assertIn(RAW, chart_identity(charts, KEY, master))
        self.assertEqual(charts[KEY]["song"].encode("utf-8"), RAW.encode("utf-8"))
        self.assertEqual(charts[KEY]["title"].encode("utf-8"), RAW.encode("utf-8"))
        self.assertIn("ØVER《Δ》", chart_label(charts, chart_search(charts, "&#216;VER《Δ》", master=master)[0], master))
        self.assertEqual(chart_search(charts, "ØVER《Δ》", master=master),
                         chart_search(charts, "&#216;VER《Δ》", master=master))
        self.assertEqual(master, before)
        self.assertEqual(charts, before_charts)

    def test_detail_preview_and_search_leave_raw_values(self):
        raw = "&lt;title&gt; &amp;#8364;"
        master = {"titles": {raw: [raw, "X&#9825;Y", "", 3, 8, 14, 17, "old alias"]}}
        charts = catalog(master["titles"])
        key = next(iter(charts))
        row = {"source": "chart_test", "proposal_key": key, "proposal_song": raw,
               "proposal_title": raw, "candidates": [{"key": key, "song": raw, "title": raw, "distance": 2}],
               "exception_matches": [{"songs": [raw], "name": "test"}]}
        decision = {"key": key, "status": "approved"}
        warnings = ["warning"]
        preview = {"eligible": ["chart_test"], "excluded": {},
                   "changes": [{"source": "chart_test", "key": key, "title": raw,
                                "status": "approved", "previous": None}]}
        orig = deepcopy((master, charts, row, decision, warnings, preview))
        body = review_detail_text(row, decision, warnings, charts, master)
        self.assertIn("<title> &#8364;", body)
        self.assertIn("X♡Y", body)
        self.assertIn("距離: 2", body)
        self.assertIn(key, body)
        self.assertNotIn("old alias", body)
        self.assertNotIn("<title> €", body)
        self.assertEqual(detail_data(row, decision, warnings)["元提案"]["proposal_title"], raw)
        self.assertIn("<title> &#8364;", batch_preview_text(preview, charts, master))
        self.assertIn("x♡y", ledger_search_text(key, charts[key], master))
        self.assertEqual(orig, (master, charts, row, decision, warnings, preview))


class DisplayCollisions(unittest.TestCase):
    def test_group_picker_filter_approval_export_resume_keep_both_keys(self):
        with TemporaryDirectory() as directory:
            base = Path(directory) / "fixture"
            root = demo.generate(base)
            master_path = base / "master.json"
            from src.select_addon import read
            master = read(master_path)
            for old, raw, artist in (("A", RAW, "X&#9825;Y"), ("B", VISIBLE, "X♡Y")):
                row = master["titles"].pop(old)
                row[:2] = [raw, artist]
                master["titles"][raw] = row
                for hashes in master["jacket"].values():
                    if old in hashes:
                        hashes[raw] = hashes.pop(old)
            demo.write_json(master_path, master)
            cal = base / "calibration.json"
            report = base / "report"
            proposal.run(root, report, cal, synthetic_master=master_path)
            inp = load_inputs(root, report/"proposals.json", cal, synthetic_master=master_path)
            report_before = (report/"proposals.json").read_bytes()
            work = base/"work"
            s = ReviewSession(inp, work)
            a, b = demo.chart_key(RAW, "nov"), demo.chart_key(VISIBLE, "nov")
            self.assertEqual(s.effective_key("chart_A_nov"), a)
            self.assertEqual(s.effective_key("chart_B_nov"), b)
            orig = deepcopy((inp.master, inp.charts, inp.rows))
            self.assertEqual({RAW, VISIBLE}, set(s.groups(query=VISIBLE)))
            self.assertEqual({RAW}, set(s.groups(query=RAW)))
            self.assertEqual({RAW, VISIBLE}, set(s.groups(query="X♡Y")))
            self.assertEqual({RAW}, set(s.groups(query="X&#9825;Y")))
            self.assertEqual({RAW}, set(s.groups(query=a)))
            self.assertEqual({RAW}, set(s.groups(query="chart_A_adv")))
            self.assertEqual({RAW}, set(s.groups(query=VISIBLE, filter_name="inferred")))
            self.assertNotEqual(group_label(s.groups()[RAW], s), group_label(s.groups()[VISIBLE], s))
            self.assertEqual({a,b}, set(chart_search(inp.charts, VISIBLE, "nov", inp.master)))
            self.assertEqual(chart_search(inp.charts, a, "nov", inp.master), [a])
            self.assertEqual(chart_search(inp.charts, b, "nov", inp.master), [b])
            with self.assertRaises(ValueError):
                s.approve_batch(["chart_A_nov", "chart_B_nov"])
            s.approve_batch(["chart_A_nov"])
            s.approve_batch(["chart_B_nov"])
            s.save()
            self.assertEqual(s.decisions["chart_A_nov"]["key"], a)
            self.assertEqual(s.decisions["chart_B_nov"]["key"], b)
            saved = deepcopy(s.decisions)
            exported = s.export(base/"out")
            self.assertEqual(exported["chart_A_nov"]["key"], a)
            self.assertEqual(exported["chart_B_nov"]["key"], b)
            self.assertEqual(orig, (inp.master, inp.charts, inp.rows))
            self.assertEqual((report/"proposals.json").read_bytes(), report_before)
            resumed = ReviewSession(load_inputs(root, report/"proposals.json", cal,
                                                synthetic_master=master_path), work, resume=True)
            self.assertEqual(saved, resumed.decisions)
            self.assertEqual(s.groups(), resumed.groups())
            self.assertEqual(resumed.ledger(), s.ledger())
            self.assertEqual(filter_missing(resumed.ledger(), slot="nov", query=VISIBLE, master=master),
                             filter_missing(resumed.ledger(), slot="nov", query="X♡Y", master=master))
            self.assertEqual({a,b}, {r["key"] for r in filter_missing(resumed.ledger(), slot="nov",
                                                                     query=VISIBLE, master=master)})
            self.assertEqual({a}, {r["key"] for r in filter_missing(resumed.ledger(), slot="nov",
                                                                   query=RAW, master=master)})
            self.assertEqual({b}, {r["key"] for r in filter_missing(resumed.ledger(), slot="nov",
                                                                   query=b, master=master)})
