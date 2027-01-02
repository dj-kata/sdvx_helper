"""Exercise registration evidence and production arbitration with generated crops only."""
import json
from unittest import TestCase
from unittest.mock import patch

from src.select_shadow import Shadow
from tests import test_select_contributor as fixture
from tools import select_supplement as s


class Supplement(TestCase):
    def test_private_crops_reopened(self):
        c = fixture.Contributor()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.review()
        options = dict(work=c.work, export=c.export, group="shared_c")
        cli = fixture.cli
        cli.run(c.inputs, c.csv, c.b/"pre", **options)
        preview = c.b/"pre"/"preview.json"
        cli.run(c.inputs, c.csv, c.b/"out", preview=preview,
                apply=s.digest(preview.read_bytes()), official=True, **options)
        addon = c.b/"out"/"addon.json"
        paths = dict(root=c.root, csv=c.csv, calibration=c.b/"calibration.json",
                     ledger=c.b/"out"/"reuse.json", export=c.export/"export.json",
                     old_addon=c.base, addon=addon)
        index = Shadow(c.inputs.header["master"], c.inputs.master["titles"], addon, "jp")
        keys = sorted(k for k, v in index.charts.items() if v["song"] in c.shared)
        sources = {f"chart_import_{i:03}" for i in range(2, 8)}
        self.enterContext(patch.multiple(s, OLD_ADDON=s.digest(c.base.read_bytes()),
                                         NEW_ADDON=s.digest(addon.read_bytes()),
                                         SOURCES=sources, SHARED_C=c.shared,
                                         COUNTS=dict(s.COUNTS, actual=2, reuse_candidates=5, reused=5)))
        self.enterContext(patch.object(s, "limited_keys", return_value=keys))
        self.enterContext(patch.object(s, "static", return_value=s.EXPECTED))
        # Keep private outputs outside all PR A input directories.
        from tempfile import TemporaryDirectory
        from pathlib import Path
        directory = Path(self.enterContext(TemporaryDirectory()))/"private"
        argv = ["--out", str(directory)]
        for k, v in paths.items():
            argv.extend(["--"+k.replace("_", "-"), str(v)])
        s.main(argv)
        summary = directory/"results.json"
        result = s.parse(summary.read_bytes())
        self.assertEqual(s.verify(directory, index), result)
        self.assertEqual(len(result["rows"]), 6)
        self.assertEqual({(x["reason"], x["group"], x["distance"], x["selected_key"])
                          for x in result["rows"]}, {("title_required", "shared_c", 0, None)})
        self.assertNotIn(str(c.b), json.dumps(result, ensure_ascii=False))
        path = c.root/"chart_import_002"/"title.png"
        original = path.read_bytes()
        path.unlink()
        with self.assertRaises(ValueError):
            s.verify(directory, index)
        path.write_bytes((c.root/"chart_import_003"/"title.png").read_bytes())
        with self.assertRaises(ValueError):
            s.verify(directory, index)
        path.write_bytes(original)
        ledger = s.parse(paths["ledger"].read_bytes())
        backup = paths["ledger"].read_bytes()
        rows = [r for r in ledger["records"] if r.get("source") in sources]
        for field in ("key", "source", "jpeg", "song", "digest"):
            with self.subTest(field=field):
                saved = rows[0][field]
                rows[0][field] = rows[1][field]
                paths["ledger"].write_text(json.dumps(ledger))
                with self.assertRaises((ValueError, KeyError)):
                    s.verify(directory, index)
                rows[0][field] = saved
        paths["ledger"].write_bytes(backup)
        groups = index.groups
        name, group, samples = groups[0]
        for new_groups in ([], [("other", group, samples)], [(name, group, [samples[0] ^ 0x1ffff])]):
            index.groups = new_groups
            with self.assertRaisesRegex(ValueError, "shared_c hold"):
                s.verify(directory, index)
        index.groups = groups
        result["rows"][0]["distance"] = 1
        summary.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "supplement changed"):
            s.verify(directory, index)
