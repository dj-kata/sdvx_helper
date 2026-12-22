"""R34: a bounded, confirmed-only link for a continuous completion-like return.

Timings are reduced from two physical observations, but all chart metadata and
scores here are synthetic. No game images or received records are included.
"""
import asyncio
import copy
from contextlib import chdir
import datetime
from tempfile import TemporaryDirectory
from unittest.mock import Mock
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from misc.test_sdvx_live_api import DemandSink, reading
from misc.test_sdvx_developer_api_state import NONE_BEST, ROOT, result, result_hook
from src.classes import clear_lamp, detect_mode, difficulty
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer
from src.result_database import ResultDatabase
from websockets.asyncio.client import connect


class Episode:
    def __init__(self, sink=None, *, mode="score", chart=True, direct=True, state=None):
        self.sink = sink or DemandSink()
        if sink is None:
            self.sink.generation = 1
        self.s = state or DeveloperApiState(self.sink)
        self.mode = mode
        self.direct = direct
        self.token_gen = 1
        self.time = -2000
        self.screen = "init"
        self.row = result("Synthetic", mode=detect_mode.result if mode == "score"
                          else detect_mode.result_exscore)
        self.row.score = 9_800_000
        self.row.exscore = 4200
        self.row.lamp = clear_lamp.exc
        self.go(-1800, "detect")
        if chart:
            self.s.selection(self.row.title, self.row.difficulty, self.row.level, "detect")
        self.go(-1500, "play")
        self.pid = self.s._play_id
        self.go(-950, "play", reading(mode, self.row.score if mode == "score" else None,
                                      self.row.exscore))
        # The final HUD becomes unreadable before the first screen departure.
        self.go(-700, "play", reading(None,None,None))
        self.go(-400, "play", reading(None,None,None))
        self.go(-100, "play", reading(None,None,None))

    def step(self, ms, screen, sample=None):
        self.s.frame(True, None if self.direct else (self.token_gen, ms),
                     sampled_at=ms/1000, now=ms/1000)
        self.s.transition(screen, now=ms/1000)
        if sample is not None:
            self.s.observe_live(sample, 100_000+ms, self.sink.play_generation(),
                                sampled_at=ms/1000, now=ms/1000)
        self.time, self.screen = ms, screen

    def go(self, ms, screen, sample=None, *, fill=None):
        for at in range(self.time+100, ms, 100):
            self.step(at, self.screen, fill)
        self.step(ms, screen, sample)

    def depart(self, *, return_ms=319, second_init=4457, sample=None, skip_return=False):
        self.go(0, "init")
        if not skip_return:
            sample = reading(None,None,None) if sample is None else sample
            self.go(return_ms, "play", sample)
            self.go(second_init, "init", fill=sample)

    def retry_and_finish(self):
        self.go(0,"init")
        self.go(4620,"play",reading("ex_score",None,0))
        self.go(8724,"play",reading("ex_score",None,4),fill=reading("ex_score",None,0))
        self.go(8824,"play",reading("ex_score",None,8))
        new=self.s._play_id
        for n in range(1,43):
            self.go(8824+n*200,"play",reading("ex_score",None,min(4200,8+n*100)))
        self.go(self.time+100,"play",reading("ex_score",None,4200))
        first=self.time+600
        self.go(first,"init")
        self.go(first+114,"play",reading(None,None,None))
        self.go(first+4373,"init",fill=reading(None,None,None))
        self.go(first+11632,"result_exscore")
        return new,first+12079

    def pending(self, ms=11730):
        self.go(ms, self.row.detect_mode.name)

    def save(self, ms=12230, *, full=True, added=True):
        if ms > self.time:
            self.go(ms, self.row.detect_mode.name)
        with patch("src.developer_api_state.monotonic", return_value=ms/1000):
            self.s.settled_result(self.row, added=added, score_display=self.mode, full_recognition=full,
                                  previous=NONE_BEST, updated=True)

    def confirmed(self):
        return [e for e in self.sink.messages if e["type"]=="result" and e["data"]["status"]=="confirmed"]


class LateCompletionTests(unittest.TestCase):
    def test_both_observed_timings_confirm_once_only_after_save(self):
        for mode,ret,second,pending,done in (("score",319,4457,11730,12230),
                                          ("ex_score",114,4373,11632,12079)):
            with self.subTest(mode=mode):
                e = Episode(mode=mode)
                e.depart(return_ms=ret,second_init=second)
                e.pending(pending)
                self.assertIsNone(e.sink.last("result")["play_id"])
                e.save(done)
                e.save(done)
                self.assertEqual([m["play_id"] for m in e.confirmed()], [e.pid])
                self.assertFalse(e.confirmed()[0]["data"]["chart_changed"])
                after_depart = [m for m in e.sink.messages if m["type"]=="play"]
                self.assertEqual({m["play_id"] for m in after_depart if m["data"]["active"]}, {e.pid})
                self.assertFalse(e.sink.last("play")["data"]["active"])
                self.assertIsNone(e.sink.last("play")["data"]["ex_score"])

    def test_original_10s_pending_boundary_and_fixed_15s_confirm_boundary(self):
        for at,link in ((9999,True),(10000,True),(10001,False)):
            e=Episode(); e.depart(); e.pending(at)
            self.assertEqual(e.sink.last("result")["play_id"],e.pid if link else None)
        for at,link in ((14999,True),(15000,True),(15001,False)):
            e=Episode(); e.depart(); e.pending(11730); e.save(at)
            self.assertEqual(e.confirmed()[0]["play_id"],e.pid if link else None)

    def test_no_chart_no_return_plateau_or_rejected_high_cannot_link(self):
        cases=(
            (False,False,None), (True,True,None),
            (True,False,reading("score",9_800_000,4200)),
            (True,False,reading("score",9_800_000,99_999)),
        )
        for chart,skip,reading_ in cases:
            with self.subTest(chart=chart,skip=skip,reading=reading_):
                e=Episode(chart=chart); e.depart(skip_return=skip,sample=reading_)
                e.pending(); e.save()
                self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_result_requires_independent_matching_chart_clear_and_scores(self):
        for field,value,full in (("title","Different",True),("difficulty",difficulty.maximum,True),
                                 ("level",19,True),("score",9_700_000,True),("exscore",4201,True),
                                 ("lamp",clear_lamp.played,True),("title","Synthetic",False)):
            with self.subTest(field=field,value=value,full=full):
                e=Episode(); e.depart(); e.pending(); setattr(e.row,field,value); e.save(full=full)
                self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_ex_mode_does_not_compare_normal_score(self):
        e=Episode(mode="ex_score"); e.depart(); e.pending()
        e.row.score=9_600_001; e.save()
        self.assertEqual(e.confirmed()[0]["play_id"],e.pid)

    def test_reconnect_input_gap_and_select_retire_candidate(self):
        for kind in ("generation","source","gap","select","detect","extra_return","unready","empty_observations"):
            with self.subTest(kind=kind):
                e=Episode(direct=(kind!="source"))
                e.depart()
                if kind=="generation":
                    e.sink.generation=2
                elif kind=="source":
                    e.token_gen+=1; e.go(4700,"init")
                elif kind=="gap":
                    e.step(6500,"init")
                elif kind in ("select","detect"):
                    e.go(4700,kind); e.go(4800,"init")
                elif kind=="extra_return":
                    e.go(4700,"play",reading(None,None,None)); e.go(8000,"init",fill=reading(None,None,None))
                elif kind=="unready":
                    e.s.frame(False,now=4.6); e.go(4700,"init")
                else:
                    # A play classification without fresh unreadable OCR is
                    # not evidence of the finite completion sequence.
                    e=Episode(); e.go(0,"init"); e.go(319,"play")
                    e.go(4457,"init")
                e.pending(); e.save()
                self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_retry_retires_old_id_and_keeps_only_internal_decision_for_validation(self):
        e=Episode(mode="ex_score")
        old=e.pid
        new,done=e.retry_and_finish()
        self.assertNotEqual(new,old)
        self.assertTrue(all(m["data"]["music"] is None for m in e.sink.messages
                            if m["type"]=="play" and m["play_id"]==new))
        e.save(done)
        self.assertEqual([m["play_id"] for m in e.confirmed()],[new])

    def test_failed_save_never_confirms(self):
        e=Episode(); e.depart(); e.pending(); e.save(added=False)
        self.assertEqual(e.confirmed(), [])
        self.assertEqual(e.sink.last("result")["data"]["status"],"unavailable")


    def test_result_fingerprint_mismatch_at_settlement_remains_unlinked(self):
        e=Episode(); e.depart(); e.pending()
        e.s.observe_result_identity("Other",e.row.difficulty,e.row.score,e.row.lamp)
        e.save()
        self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_result_flicker_or_generation_change_after_pending_retires_candidate(self):
        for change in ("flicker", "subscription", "source", "gap"):
            with self.subTest(change=change):
                e=Episode(direct=(change!="source")); e.depart(); e.pending()
                if change=="flicker":
                    e.go(11830,"init"); e.go(11930,e.row.detect_mode.name)
                elif change=="subscription":
                    e.sink.generation=2; e.go(11830,e.row.detect_mode.name)
                elif change=="source":
                    e.token_gen+=1; e.go(11830,e.row.detect_mode.name)
                else:
                    e.s.frame(False,now=11.8); e.go(11830,e.row.detect_mode.name)
                e.save()
                self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_same_chart_same_score_after_explicit_next_decision_is_new_play(self):
        e=Episode(); e.depart()
        e.go(5000,"select"); e.s.selection(e.row.title,e.row.difficulty,e.row.level,"select")
        e.go(6000,"detect"); e.s.selection(e.row.title,e.row.difficulty,e.row.level,"detect")
        e.go(7000,"play"); new=e.s._play_id
        self.assertNotEqual(new,e.pid)
        e.go(7100,"play",reading("score",e.row.score,e.row.exscore))
        e.go(7200,"result"); e.save(7300)
        self.assertEqual([m["play_id"] for m in e.confirmed()],[new])

    def test_one_blank_or_reused_blank_is_not_evidence(self):
        e=Episode(); e.go(0,"init"); e.go(319,"play",reading(None,None,None))
        for n in range(4,43):
            e.step(n*100,"play")
            # The app skips cached tokens; even if called, a repeated sample
            # cannot meet the fresh contiguous observation requirement.
            e.s.observe_live(reading(None,None,None),100319,1,now=n/10,sampled_at=.319)
        e.go(4457,"init"); e.pending(); e.save()
        self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_late_pending_never_links_if_result_itself_begins_after_deadline(self):
        e=Episode(); e.depart(); e.pending(15001); e.save(15100)
        self.assertIsNone(e.confirmed()[0]["play_id"])


def save_via_app(e, *, enabled):
    # The actual result handler and actual temporary SQLite are used; only
    # the OCR values, notifications and wall-clock are fixed, not the insert.
    class FixedDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(1797800123,tz)

    # Preload the real summary constants while the committed resources are
    # available; point the catalog read at those resources in the temp cwd.
    import src.summary_generator
    row=e.row
    mode=row.detect_mode
    with (TemporaryDirectory() as tmp, chdir(tmp),
          patch("src.result_database.datetime",NS(datetime=FixedDatetime)),
          patch("src.songinfo._MUSICLIST_V2_PATH",ROOT/"resources/musiclistv2.sdvxh")):
        db=ResultDatabase()
        try:
            db.ws_server=Mock()
            level=NS(get_level=lambda _: row.level)
            db.song_database=NS(get_song_info=lambda _: level,_songs={row.title:level})
            w=Mock(result_database=db,song_database=db.song_database,current_mode=mode,
                   config=NS(result_image_cache_enabled=False,autosave_image=False),
                   _result_registered=False,result_data_pre=None,result_timestamp=row.timestamp,
                   _session_result_image_id=None,_unknown_result_discord_sent=True,
                   _portal_pending_results=[],_text_summary_results=[],play_count=0,score_viewer=None,
                   start_time_with_offset=0,_result_image_path=None)
            w._result_data_key.side_effect=lambda data:(data["title"],data["score"],data["detect_mode"])
            w.screen_reader.read_from_result.return_value=dict(title=row.title,difficulty=row.difficulty,
                lamp=row.lamp,score=row.score,exscore=row.exscore,detect_mode=mode)
            w._developer_api_state=e.s if enabled else None
            hook=result_hook((ROOT/"sdvx_helper.pyw").read_text(encoding="utf-8"))
            with patch("src.developer_api_state.monotonic",return_value=e.time/1000):
                hook(w)
                hook(w)
                hook(w)
            rows=[dict(row) for row in db.db.get_all_personal_results()]
            broadcasts=[(call[0],copy.deepcopy(call.args),copy.deepcopy(call.kwargs))
                         for call in db.ws_server.mock_calls]
            return rows,broadcasts
        finally:
            db.db.close()


class LateCompletionWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_then_delayed_result_with_real_websocket_and_database(self):
        server=DeveloperApiServer(0)
        state=DeveloperApiState(server)
        server.start(state.initial())
        try:
            async with asyncio.timeout(8):
                while not server.bound_port:
                    await asyncio.sleep(.01)
                url=f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play,result"
                async with connect(url,proxy=None) as peer:
                    for _ in range(2):
                        await peer.recv()
                    e=Episode(server,state=state,mode="ex_score")
                    first=e.pid
                    new,done=e.retry_and_finish()
                    self.assertNotEqual(first,new)
                    observed=[]
                    while True:
                        obj=json.loads(await peer.recv())
                        observed.append(obj)
                        if obj["type"]=="result" and obj["data"]["status"]=="pending":
                            break
                    self.assertIsNone(observed[-1]["play_id"])
                    self.assertFalse(any(o["type"]=="result" and o["data"]["status"]=="confirmed"
                                         for o in observed))
                    # No active old-play value after its invalidation; revised
                    # score guard semantics remain covered by the R31 suite.
                    retired=False
                    for o in observed:
                        if o["type"]=="play" and o["play_id"]==first:
                            if not o["data"]["active"]:
                                retired=True
                            elif retired:
                                self.fail("aborted episode was revived")
                    e.go(done,e.row.detect_mode.name)
                    off=save_via_app(e,enabled=False)
                    on=save_via_app(e,enabled=True)
                    self.assertEqual(off,on)
                    self.assertEqual(len(on[0]),1)
                    while True:
                        final=json.loads(await peer.recv())
                        if final["type"]=="result" and final["data"]["status"]=="confirmed":
                            break
                    self.assertEqual(final["play_id"],new)
                    self.assertNotEqual(final["play_id"],first)
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop,3))

    async def test_sqlite_api_on_off_and_real_websocket_confirmed_only(self):
        for mode,ret,second,pending,done in (("score",319,4457,11730,12230),
                                             ("ex_score",114,4373,11632,12079)):
            with self.subTest(mode=mode):
                server=DeveloperApiServer(0)
                state=DeveloperApiState(server)
                server.start(state.initial())
                try:
                    async with asyncio.timeout(8):
                        while not server.bound_port:
                            await asyncio.sleep(.01)
                        url=f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=play,result"
                        async with connect(url,proxy=None) as peer:
                            for _ in range(2):
                                await peer.recv()
                            e=Episode(server,state=state,mode=mode)
                            async def until(predicate):
                                seen=[]
                                while True:
                                    obj=json.loads(await peer.recv())
                                    seen.append(obj)
                                    if predicate(obj):
                                        return seen
                            # Give worker a chance to publish initial play;
                            # avoid flooding its ingress with synthetic frames.
                            await until(lambda o:o["type"]=="play" and o["data"]["active"])
                            e.depart(return_ms=ret,second_init=second)
                            e.pending(pending)
                            observed=await until(lambda o:o["type"]=="result" and o["data"]["status"]=="pending")
                            self.assertIsNone(observed[-1]["play_id"])
                            e.go(done,e.row.detect_mode.name)
                            off=save_via_app(e,enabled=False)
                            on=save_via_app(e,enabled=True)
                            self.assertEqual(off,on)
                            self.assertEqual(len(on[0]),1)
                            seen=await until(lambda o:o["type"]=="result" and o["data"]["status"]=="confirmed")
                            final=seen[-1]
                            self.assertEqual(final["play_id"],e.pid)
                            self.assertTrue(all(not o["data"]["active"] for o in seen if o["type"]=="play"))
                            self.assertFalse(final["data"]["chart_changed"])
                            # An extra subscriber requests a snapshot, not a
                            # second unique confirmation or revived play.
                            async with connect(url,proxy=None) as other:
                                snapshots=[json.loads(await other.recv()) for _ in range(2)]
                                self.assertEqual([o for o in snapshots if o["type"]=="result"],[final])
                                self.assertFalse(next(o for o in snapshots if o["type"]=="play")["data"]["active"])
                finally:
                    self.assertTrue(await asyncio.to_thread(server.stop,3))


if __name__=="__main__":
    unittest.main()
