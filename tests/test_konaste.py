"""Exact v2 identities, synthetic SQLite history and offline Portal responses."""

from contextlib import chdir, redirect_stdout
from copy import deepcopy
import io
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from misc import manage_db
from src.classes import clear_lamp as Lamp, detect_mode, difficulty as D
from src.konaste import ARTISTS, EVERLASTING, REVISIONS, correct_titles
from src.portal_manager import PortalManager
from src.result import OneResult
from src import summary_generator  # noqa: F401 - open logger before changing cwd
from src.result_database import ResultDatabase

MASTER = Path(__file__).resolve().parents[1] / "resources/musiclistv3.sdvxh"


def music(title, *charts, mid="7"):
    return dict(
        title=title,
        music_id=mid,
        charts=[dict(difficulty=name, level=level, s_tier=name) for name, level in charts],
    )


class Master(unittest.TestCase):
    def test_corrections_are_narrow_and_idempotent(self):
        data = manage_db._load_sdvxh(MASTER)
        titles = data["titles"]
        self.assertEqual(len(REVISIONS), 11)
        old = deepcopy(titles)
        for (title, diff), (before, after) in REVISIONS.items():
            self.assertEqual(titles[title][diff.value + 3], after)
            old[title][diff.value + 3] = before
        for title in ARTISTS:
            self.assertEqual(titles[title][1], "ここなつ")
            old[title][1] = "ここなつ2.0"
        old[EVERLASTING][6] = 20
        for _ in range(2):
            correct_titles(old)
            self.assertEqual(old, titles)
        old["Verse IV"][5] = 16
        correct_titles(old)
        self.assertEqual(old["Verse IV"][5], 16)

    def test_editor_and_portal_generation(self):
        from misc.database_editor import portal_entry_to_title_row, save_sdvxh

        for charts in ((("ULT", 20), ("GRV", 19)), (("GRV", 19), ("ULT", 20))):
            entry = music(EVERLASTING, *charts)
            data = {}
            manage_db.add_portal_song_to_v2(entry, data, "fixture")
            self.assertEqual(data["titles"][EVERLASTING][6], 19)
            self.assertEqual(portal_entry_to_title_row(entry)[6], 19)
        self.assertEqual(portal_entry_to_title_row(music(EVERLASTING, ("ULT", 20)))[6], 0)
        self.assertEqual(portal_entry_to_title_row(music("Other", ("XCD", 18)))[6], 18)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "edited.sdvxh"
            data["titles"][EVERLASTING][6] = 20
            save_sdvxh(data, path)
            self.assertEqual(manage_db._load_sdvxh(path)["titles"][EVERLASTING][6], 19)

    def test_regeneration_preserves_v2_only_data(self):
        with (
            TemporaryDirectory() as tmp,
            chdir(tmp),
            patch.object(manage_db, "Config") as config,
            patch.object(manage_db, "PortalManager") as portal,
            redirect_stdout(io.StringIO()),
        ):
            config.return_value.portal_token = "mock"
            portal.return_value.master_db = [music("Verse IV"), music("new")]
            v1 = {
                "titles": {
                    "Verse IV": ["Verse IV", "", "", 5, 12, 18, 19],
                    "new": ["new", "", "", 3, 8, 13, None],
                },
                "jacket": {},
                "info": {},
            }
            Path("resources").mkdir()
            manage_db._MUSICLIST_V1.write_bytes(pickle.dumps(v1))
            manage_db.run()
            data = manage_db._load_sdvxh(manage_db._MUSICLIST_V3)
            self.assertEqual(data["titles"]["Verse IV"][5], 17)
            data["titles"]["v2 only"] = ["v2 only", "", "", 3, 7, 11, None, "old"]
            data["jacket"]["exh"] = {"Verse IV": "v2"}
            manage_db._save_sdvxh(data, manage_db._MUSICLIST_V3)
            manage_db.run()
            self.assertEqual(manage_db._load_sdvxh(manage_db._MUSICLIST_V3), data)


class Scores(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path("log").mkdir()
        self.enterContext(patch("src.songinfo._MUSICLIST_V3_PATH", MASTER))
        self.db = ResultDatabase(start_services=False)
        self.addCleanup(self.db.shutdown)
        self.portal = PortalManager()
        self.db.portal_manager = self.portal

    def insert(self, title, diff, level, score=9900000, ex=123, lamp=Lamp.clear):
        self.db.db.execute(
            "INSERT INTO personal_results(title,difficulty,level,score,exscore,lamp,timestamp,detect_mode) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (title, diff.value, level, score, ex, lamp.value, 1700000000, detect_mode.result.value),
        )

    def reload(self):
        self.db.db.commit()
        self.db.load()

    def test_mobile_grv_history(self):
        self.insert(EVERLASTING, D.maximum, 19)
        self.insert(EVERLASTING, D.maximum, 20, 10000000)
        self.insert(EVERLASTING, D.maximum, None, 9999999)
        self.insert(EVERLASTING, D.exhaust, 18)
        self.reload()
        detail = self.db.get_mobile_chart_detail_data(self.db.results[0].chart_id)
        self.assertEqual(detail["play_count"], 1)
        self.assertEqual([r["score"] for r in detail["items"]], [9900000])
        self.assertEqual(self.db.get_mobile_history_data()["total"], 4)
        self.assertEqual(len(self.db.get_mobile_chart_detail_data(self.db.results[-1].chart_id)["items"]), 1)

    def test_mobile_pending_only(self):
        for lv in (20, None):
            self.insert(EVERLASTING, D.maximum, lv)
        self.reload()
        detail = self.db.get_mobile_chart_detail_data(self.db.results[0].chart_id)
        if detail is not None:
            self.assertEqual((detail["play_count"], len(detail["items"])), (0, 0))
        self.assertEqual(self.db.get_mobile_history_data()["total"], 2)
        self.assertEqual([r.level for r in self.db.results], [20, None])

    def test_mobile_revisions_and_csv(self):
        for (title, diff), (old, new) in REVISIONS.items():
            for lv in (old, new, None):
                self.insert(title, diff, lv)
        self.insert("Prayer", D.exhaust, 18)
        self.insert(EVERLASTING, D.maximum, 19)
        self.db.db.execute("UPDATE personal_results SET detect_mode=? WHERE title=?",
                           (detect_mode.csv_best.value, EVERLASTING))
        self.reload()
        for result in self.db.results[::3]:
            detail = self.db.get_mobile_chart_detail_data(result.chart_id)
            count = 1 if result.title == "Prayer" else 3
            self.assertEqual((len(detail["items"]), detail["play_count"]), (count, count))
        csv = self.db.get_mobile_chart_detail_data(self.db.results[-1].chart_id)
        self.assertEqual((csv["play_count"], csv["items"]), (0, []))

    def test_distribution_vf(self):
        self.insert("Verse IV", D.exhaust, 18)
        for lv, score in ((19, 9900000), (20, 10000000), (None, 9999999)):
            self.insert(EVERLASTING, D.maximum, lv, score)
        self.reload()
        self.assertEqual([r.vf for r in self.db.get_vf_ranking()], [395, 353])
        self.assertEqual(self.db.get_total_vf(), 748)
        self.assertEqual(len(self.db.db.get_all_personal_results()), 4)

    def test_read_only_report(self):
        from tools.check_konaste_scores import report

        self.insert(EVERLASTING, D.maximum, None)
        self.insert(EVERLASTING, D.maximum, 20)
        self.insert("Verse IV", D.exhaust, 18)
        self.reload()
        path = Path("sdvx_helper.db")
        before = path.read_bytes()
        output = io.StringIO()
        with redirect_stdout(output):
            report(path)
        self.assertEqual(before, path.read_bytes())
        self.assertIn("pending_20 1 pending_unset 1", output.getvalue())
        self.assertIn("Verse IV EXH {18: 1} -> 17", output.getvalue())

    def test_mixed_history_and_cache(self):
        for (title, diff), (old, new) in REVISIONS.items():
            self.insert(title, diff, old)
            self.insert(title, diff, new, 9600000, 321)
            self.insert(title, diff, None, 9700000, 11, Lamp.uc)
        self.insert("Verse IV", D.exhaust, 16, 10000000, 999, Lamp.puc)
        self.reload()
        original = [tuple(r) for r in self.db.db.get_all_personal_results()]
        bests = self.db.get_all_best_results()
        self.assertEqual(len(bests), 11)
        for key, (old, new) in REVISIONS.items():
            best = bests[key]
            self.assertEqual(
                (best.level, best.best_score, best.best_exscore, best.best_lamp, best.play_count),
                (new, 9900000, 321, Lamp.uc, 3),
            )
            rows = self.db.search(title=key[0], diff=key[1])
            self.assertEqual([r.level for r in rows[:3]], [old, new, None])
        self.db.song_database.load()
        self.assertIsNot(self.db.get_all_best_results(), bests)
        self.assertEqual([tuple(r) for r in self.db.db.get_all_personal_results()], original)
        self.assertEqual(len(original), 34)

    def test_vf_stats_websocket_and_hold(self):
        self.insert("Verse IV", D.exhaust, 18)
        self.insert("Black Out", D.maximum, 19)
        self.insert(EVERLASTING, D.maximum, 19)
        for lv in (20, None):
            self.insert(EVERLASTING, D.maximum, lv, 10000000, 999, Lamp.puc)
        self.reload()
        self.assertEqual([b.vf for b in self.db.get_vf_ranking()], [395, 374, 353])
        self.assertEqual([i["vf"] for i in self.db.get_vf_data()["items"]], [395, 374, 353])
        self.assertEqual(self.db.get_total_vf(), 1122)
        stats = self.db.get_stats_data()["lvs"]
        self.assertEqual([stats[n]["played"] for n in range(17, 21)], [1, 1, 1, 0])
        data = self.db.get_cursong_data("Verse IV", D.exhaust)
        self.assertEqual((data["lv"], data["vf"], data["items"][0]["vf"]), ("17", 353, 353))
        data = self.db.get_cursong_data(EVERLASTING, D.maximum)
        self.assertEqual((data["cdiff"], data["play_count"], data["best_ex"]), ("GRV", 1, 123))
        self.assertEqual([r.vf for r in self.db.results[-2:]], [0, 0])
        self.assertEqual(self.db.song_database.get_song_info(EVERLASTING).get_level(D.maximum), 19)
        self.assertEqual(len(self.db.results), 5)

    def test_distinct_titles(self):
        titles = ["Prayer", "Prayer2", "Life is Beautiful", "Life is beautiful"]
        self.portal.master_db = [music(titles[-1], ("EXH", 14), ("MXM", 17))]
        for i, title in enumerate(titles):
            self.insert(title, D.exhaust, [18, 15, 13, 14][i], 9800000 + i)
        self.reload()
        self.assertEqual(len({r.chart_id for r in self.db.results}), 4)
        self.assertEqual(
            [self.db.get_best(title=t, diff=D.exhaust)[0] for t in titles],
            [9800000 + i for i in range(4)],
        )
        self.assertEqual(self.db.get_cursong_data(titles[2], D.exhaust)["S_tier"], "")
        self.assertIsNone(self.db._get_append_cdiff(titles[2], D.maximum, 17))
        self.assertEqual(self.db.song_database.convert_v1_title("Prayer "), "Prayer ")

    def test_unset_is_not_grv_and_top_50(self):
        for lv in (None, 20):
            r = OneResult(
                EVERLASTING,
                D.maximum,
                Lamp.clear,
                9900000,
                level=lv,
                timestamp=1700000000 + (lv or 0),
                detect_mode=detect_mode.result,
            )
            self.assertTrue(self.db.add(r))
            self.assertIsNone(self.db.get_best(title=EVERLASTING, diff=D.maximum)[0])
        self.assertEqual([r["level"] for r in self.db.db.get_all_personal_results()], [None, 20])
        self.insert("Verse IV", D.exhaust, 18)
        for title in [
            t for t, x in self.db.song_database._songs.items() if x.get_level(D.exhaust) == 15
        ][:50]:
            self.insert(title, D.exhaust, 15)
        self.reload()
        ranking = self.db.get_vf_ranking()
        self.assertEqual(len(ranking), 50)
        self.assertEqual(ranking[0].vf, 353)
        self.assertEqual(self.db.get_total_vf(), 353 + 49 * 311)

    def test_csv_identity_and_rival_ult(self):
        from src.official_csv_import import read_score_csv
        from src.rival_data import RivalFetchWorker

        csv = Path("old.csv")
        csv.write_text(
            "title,difficulty,lamp,score,lv,exscore\nPrayer ,EXH,CLEAR,9900000,18,10\n", encoding="utf8"
        )
        self.assertEqual(read_score_csv(str(csv))[0][0].title, "Prayer ")
        for charts in (("GRV", "ULT"), ("ULT", "GRV")):
            (rival,) = RivalFetchWorker._parse_portal_rivals(
                {
                    "test": [
                        {
                            "title": EVERLASTING,
                            "difficulty": name,
                            "score": 9900000 if name == "GRV" else 10000000,
                        }
                        for name in charts
                    ]
                }
            )
            self.assertEqual(rival.scores[EVERLASTING, "MXM"].score, 9900000)

    def test_portal_payload_and_ambiguity(self):
        title = "Chant du Cygne"
        self.insert(title, D.exhaust, 18)
        self.insert(title, D.maximum, 18, 9800000)
        self.insert(EVERLASTING, D.maximum, 19)
        for lv in (20, None):
            self.insert(EVERLASTING, D.maximum, lv, 10000000, 999, Lamp.puc)
        self.reload()
        mng = Mock()
        mng.verified_snapshot.return_value = []
        self.enterContext(patch.object(self.portal, "_request_context", return_value=("mock", mng)))
        self.enterContext(patch("src.portal_manager._signing_key_for_write", return_value="mock"))
        post = self.enterContext(patch("src.portal_manager.requests.post"))
        post.return_value.status_code = 200
        for charts in ((("ULT", 20), ("GRV", 19)), (("GRV", 19), ("ULT", 20))):
            self.portal.master_db = [
                music(EVERLASTING, *charts),
                music(title, ("EXH", 18), ("MXM", 18), mid="8"),
            ]
            self.assertEqual(self.portal.get_tier_map()[EVERLASTING, D.maximum][0], "GRV")
            self.assertIsNone(self.db.get_all_best_results()[title, D.exhaust].display_difficulty)
            for args in (dict(results=self.db.results), dict(start_time=0), dict(upload_all=True)):
                post.reset_mock()
                self.portal.upload_scores(self.db, **args)
                payload = post.call_args.kwargs["files"]["regist_score"][1].decode()
                self.assertEqual(
                    set(payload.splitlines()[1:-1]),
                    {"7,GRV,9900000,123,COMP", "8,EXH,9900000,123,COMP", "8,MXM,9800000,123,COMP"},
                )
        self.portal.master_db.append(music(EVERLASTING, ("GRV", 19), mid="99"))
        post.reset_mock()
        self.portal.upload_scores(self.db, results=self.db.results[2:])
        post.assert_not_called()
