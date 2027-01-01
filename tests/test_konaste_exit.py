"""Exercise the real exit worker, chart matching and old-store history offline."""
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src import portal_manager, summary_generator  # noqa: F401 - open log before chdir
from src.classes import clear_lamp as Lamp, difficulty as D
from src.konaste import EVERLASTING
from src.portal_exit import run_exit_portal_upload
from src.portal_uploaded_scores import ManageUploadedScores
from src.result import OneResult
from src.result_database import ResultDatabase

MASTER = Path("resources/musiclistv3.sdvxh")


class ExitUpload(unittest.TestCase):
    def setUp(self):
        master = Path(__file__).resolve().parents[1] / MASTER
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path("log").mkdir()
        MASTER.parent.mkdir()
        MASTER.write_bytes(master.read_bytes())
        self.db = ResultDatabase(start_services=False)
        self.addCleanup(self.db.shutdown)
        self.enterContext(patch.object(portal_manager, "_HMAC_KEY", "offline"))

    def check_exit(self, rows, expected):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), patch("src.portal_manager.requests.post") as post:
                history = Path(f"old-{reverse}.pkl")
                manager = portal_manager.PortalManager("old", history_path=history)
                manager.pending_results.extend(rows)
                charts = [{"difficulty": "GRV", "level": 19}, {"difficulty": "ULT", "level": 20}]
                master = Mock(status_code=200)
                master.json.return_value = {"musics": [
                    {"music_id": "7", "title": EVERLASTING, "charts": charts[::-1] if reverse else charts},
                    {"music_id": "8", "title": "Verse IV", "charts": [{"difficulty": "EXH", "level": 17}]},
                ]}
                accepted = Mock(status_code=200)
                accepted.json.return_value = {"revision": 41}
                post.side_effect = [master, accepted]
                outcome = run_exit_portal_upload(
                    manager, self.db, manager.pending_results, player_name="P", volforce="0",
                )
                self.assertEqual(outcome.kind, "accepted" if expected else "not_submitted")
                self.assertEqual(post.call_count, 2 if expected else 1)
                self.assertTrue(post.call_args_list[0].args[0].endswith("/export/musics"))
                if expected:
                    self.assertTrue(post.call_args.args[0].endswith("/import/scores"))
                    self.assertEqual(post.call_args.kwargs["headers"]["X-Auth-Token"], "old")
                    csv = post.call_args.kwargs["files"]["regist_score"][1].decode()
                    self.assertCountEqual(csv.splitlines()[1:-1], expected)
                saved = ManageUploadedScores(history).verified_snapshot()
                self.assertCountEqual([
                    f"{s.music_id},{s.difficulty},{s.score},{s.exscore},{s.lamp}" for s in saved
                ], expected)
                self.assertFalse(Path("out/uploaded_score.pkl").exists())

    def test_grv_alone(self):
        self.check_exit([OneResult(EVERLASTING, D.maximum, Lamp.clear, 9900000, 123, 19)],
                        ["7,GRV,9900000,123,COMP"])

    def test_grv_and_historical_exh(self):
        self.check_exit([
            OneResult(EVERLASTING, D.maximum, Lamp.clear, 9900000, 123, 19),
            OneResult("Verse IV", D.exhaust, Lamp.clear, 9800000, 124, 18),
        ], ["7,GRV,9900000,123,COMP", "8,EXH,9800000,124,COMP"])

    def test_mixed_only_eligible_scores_are_sent_and_saved(self):
        self.check_exit([
            OneResult(EVERLASTING, D.maximum, Lamp.clear, 9900000, 123, 19),
            OneResult("Verse IV", D.exhaust, Lamp.clear, 9800000, 124, 18),
            OneResult(EVERLASTING, D.maximum, Lamp.puc, 10000000, 998, 20),
            OneResult(EVERLASTING, D.maximum, Lamp.puc, 9999999, 999, None),
            OneResult("Verse IV", D.exhaust, Lamp.puc, 10000000, 999, 16),
        ], ["7,GRV,9900000,123,COMP", "8,EXH,9800000,124,COMP"])

    def test_only_ineligible_no_upload_or_history(self):
        self.check_exit([
            OneResult(EVERLASTING, D.maximum, Lamp.puc, 10000000, 998, 20),
            OneResult(EVERLASTING, D.maximum, Lamp.puc, 9999999, 999, None),
            OneResult("Verse IV", D.exhaust, Lamp.puc, 10000000, 999, 16),
        ], [])
