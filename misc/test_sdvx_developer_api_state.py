"""APIの例外系と本番リザルト登録経路の回帰。"""
import ast
import asyncio
from contextlib import chdir
import copy
import datetime
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from websockets.asyncio.client import connect

from src.classes import clear_lamp, detect_mode, difficulty
from src.developer_api_state import DeveloperApiState
from src.developer_api_transport import DeveloperApiServer
from src.result import OneResult
from src.result_database import ResultDatabase

ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger(__name__)
NONE_BEST = (None, None, clear_lamp.noplay)


def result(title="Test", mode=detect_mode.result):
    return OneResult(title, difficulty.exhaust, clear_lamp.clear, score=9_876_543, exscore=4321,
                     level=17, timestamp=1797800000, detect_mode=mode)


class Sink:
    def __init__(self):
        self.messages = []

    def submit(self, topic, envelope, **options):
        self.messages.append(envelope)

    def last(self, topic):
        return next(m for m in reversed(self.messages) if m["type"] == topic)

    def confirms(self):
        return [m for m in self.messages if m["type"] == "result" and m["data"]["status"] == "confirmed"]


def saved(state, row=None, added=True):
    state.settled_result(row or result(), added=added, score_display="score",
                         full_recognition=True, previous=NONE_BEST, updated=True)


def tick(state, mode, now, *, handled=False, token=None):
    state.frame(True, token, sampled_at=now, now=now)
    state.transition(mode, handled=handled, now=now)


class DeveloperApiStateTests(unittest.TestCase):
    def setUp(self):
        self.sink = Sink()
        self.state = DeveloperApiState(self.sink)
        self.sink.messages.extend(m for _, m in self.state.initial())

    def test_quick_mode_flicker_and_result_display_switch(self):
        s = self.state
        tick(s, "detect", 0)
        s.selection("Test", difficulty.exhaust, 17, "detect")
        tick(s, "play", .1)
        p = self.sink.last("play")["play_id"]
        tick(s, "init", .2)
        tick(s, "play", .4)
        self.assertEqual(self.sink.last("play")["play_id"], p)
        tick(s, "result", .5)
        tick(s, "result_exscore", .6)
        pending = self.sink.last("result")
        self.assertEqual(self.sink.last("screen")["data"], dict(mode="result", capture_ready=True, score_display="ex_score"))
        self.assertEqual(pending["data"]["status"], "pending")
        self.assertEqual(pending["play_id"], p)
        saved(s)
        first = self.sink.last("result")
        self.assertEqual(first["play_id"], p)
        self.assertEqual(first["data"]["score"], 9_876_543)
        self.assertEqual(first["data"]["ex_score"], 4321)
        self.assertFalse(first["data"]["chart_changed"])
        self.assertIsNone(first["data"]["previous"])
        tick(s, "init", .8)
        tick(s, "result", 1.8, handled=True)
        saved(s)
        again = self.sink.last("result")
        self.assertEqual(first["data"], again["data"])
        self.assertNotEqual(first["sequence"], again["sequence"])
        keys = {(m["session_id"], m["data"]["confirmation_sequence"]) for m in self.sink.confirms()}
        self.assertEqual(len(keys), 1)
        tick(s, "select", 1.9)
        tick(s, "play", 2)
        self.assertNotEqual(self.sink.last("play")["play_id"], p)

    def test_gaps_discard_identity_and_rejected_save_is_not_confirmed(self):
        s = self.state
        tick(s, "play", 0, token=(1, 1))
        old = self.sink.last("play")["play_id"]
        self.assertFalse(s.frame(True, (1, 1), sampled_at=0, now=1))
        self.assertFalse(self.sink.last("screen")["data"]["capture_ready"])
        s.frame(False, now=2)
        tick(s, "result_exscore", 2.1, token=(1, 2))
        self.assertNotEqual(self.sink.last("result")["play_id"], old)
        saved(s, added=False)
        self.assertEqual(self.sink.last("result")["data"]["status"], "unavailable")
        self.assertEqual(self.sink.confirms(), [])

    def test_pending_bridge_boundaries(self):
        for delay, keep in ((10.0, True), (10.001, False)):
            sink = Sink()
            s = DeveloperApiState(sink)
            tick(s, "play", 0)
            old = sink.last("play")["play_id"]
            tick(s, "init", 1)
            for now in range(2, 11):
                tick(s, "init", now)
            tick(s, "result", 1 + delay)
            self.assertEqual(sink.last("result")["play_id"], old if keep else None)

    def test_starting_on_result_never_infers_play_or_replays_old_db(self):
        s = self.state
        tick(s, "result", 0, handled=True)
        self.assertEqual(self.sink.last("result")["data"]["status"], "unavailable")
        saved(s)
        self.assertFalse(self.sink.confirms())
        tick(s, "select", .1)
        tick(s, "result", .2)
        saved(s)
        self.assertIsNone(self.sink.last("result")["play_id"])


def result_hook(source):
    tree = ast.parse(source)
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_process_result")
    from src.funcs import get_title_with_chart
    scope = dict(globals(), get_title_with_chart=get_title_with_chart,
                 SWVER="test", generate_summary=Mock(), post_unknown_result_jacket=Mock())
    exec(compile(ast.Module([node], type_ignores=[]), "sdvx_helper.pyw", "exec"), scope)
    return scope[node.name]


class AppSaveHookTests(unittest.TestCase):
    def run_result(self, enable, *, duplicate=False, fail=False, state=None,
                   stale_at=None, mode=detect_mode.result, retry_after_failure=False,
                   pending_flicker=False, terminal_return=False):
        class FixedDatetime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(1797800123, tz)

        # The real legacy stats payload contains a wall-clock timestamp. Freeze
        # its clock at the producer, then compare the complete payload.
        with (TemporaryDirectory() as tmp, chdir(tmp),
              patch("src.result_database.datetime", NS(datetime=FixedDatetime))):
            db = ResultDatabase()
            db.ws_server = Mock()
            level = NS(get_level=lambda _: 17)
            db.song_database = NS(get_song_info=lambda _: level, _songs={"Test": level})
            original = result(mode=mode)
            if duplicate:
                self.assertTrue(db.add(original))
            w = Mock(result_database=db, song_database=db.song_database, current_mode=mode,
                     config=NS(result_image_cache_enabled=False, autosave_image=False),
                     _result_registered=False, result_data_pre=None, result_timestamp=original.timestamp,
                     _session_result_image_id=None, _unknown_result_discord_sent=True,
                     _portal_pending_results=[], _text_summary_results=[], play_count=0, score_viewer=None,
                     start_time_with_offset=0, _result_image_path=None)
            w._result_data_key.side_effect = lambda data: (data["title"], data["score"], data["detect_mode"])
            w.screen_reader.read_from_result.return_value = dict(
                title=original.title, difficulty=original.difficulty, lamp=original.lamp, score=original.score,
                exscore=original.exscore, detect_mode=original.detect_mode)
            s = state if state is not None else DeveloperApiState(Sink())
            w._developer_api_state = s if enable else None
            if enable:
                if pending_flicker:
                    tick(s, "detect", 0, token=(1, 0))
                    s.selection("Test", difficulty.maximum, 19, "detect")
                    tick(s, "play", .1, token=(1, 1))
                else:
                    tick(s, "play", 0, token=(1, 1))
                if terminal_return:
                    # Simulated independent fresh captures through a blank
                    # play return, not a replay of the user's private pixels.
                    for i in range(1, 100):
                        t = i / 10
                        screen = "play" if t < .644 or t >= 3.276 else "init"
                        tick(s, screen, t, token=(1, i+1))
                    tick(s, mode.name, 9.945, token=(1, 101))
                else:
                    tick(s, mode.name, .25, token=(1, 2))
            hook = result_hook((ROOT/"sdvx_helper.pyw").read_text(encoding="utf-8"))
            try:
                hook(w)
                if pending_flicker:
                    tick(s, "init", .469, token=(1, 3))
                    # The app discards the previous two-frame vote, even
                    # when API pending context remains valid.
                    w.result_data_pre = None
                    tick(s, "init", 1.3, token=(1, 4))
                    tick(s, mode.name, 1.999, token=(1, 5))
                    hook(w)
                    self.assertEqual(len(list(db.db.get_all_personal_results())), 0)
                if stale_at is not None and enable:
                    s.frame(True, (1, 2), sampled_at=.25, now=.25 + stale_at)
                    s.transition(mode.name, now=.25 + stale_at)
                    self.assertEqual(s.capture_ready, stale_at < 1)
                if fail:
                    with patch.object(db, "add", side_effect=OSError("fictional DB error")), self.assertRaises(OSError):
                        hook(w)
                    self.assertFalse(w._result_registered)
                    if enable and state is None:
                        self.assertEqual(s.transport.last("result")["data"]["status"], "pending")
                    if retry_after_failure:
                        hook(w)
                        hook(w)
                else:
                    hook(w)
                    hook(w)
                    if stale_at is not None and enable:
                        for i in range(100):
                            tick(s, mode.name, .26 + stale_at + i / 10, handled=w._result_registered,
                                 token=(1, 3 + i))
                rows = [dict(row) for row in db.db.get_all_personal_results()]
                # Legacy broadcaster still receives the same methods and payloads when API is enabled.
                broadcasts = [(call[0], copy.deepcopy(call.args), copy.deepcopy(call.kwargs))
                              for call in db.ws_server.mock_calls]
                return rows, broadcasts, s.transport.confirms() if state is None else []
            finally:
                db.db.close()

    def test_enabled_and_disabled_preserve_saved_and_obs_values(self):
        off = self.run_result(False)
        on = self.run_result(True)
        self.assertEqual(off[:2], on[:2])
        self.assertEqual(len(on[0]), 1)
        self.assertEqual(len(on[2]), 1)
        self.assertEqual(on[2][0]["data"]["ex_score"], 4321)

    def test_terminal_return_saves_once_and_confirms_original_id(self):
        rows, _, confirmed = self.run_result(True, terminal_return=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(confirmed), 1)
        self.assertTrue(confirmed[0]["play_id"].endswith("-1"))

    def test_duplicate_and_failed_commit_never_confirm(self):
        for opts,n in ((dict(duplicate=True),1), (dict(fail=True),0)):
            with self.subTest(opts=opts):
                rows, _, confirmed = self.run_result(True, **opts)
                self.assertEqual(len(rows), n)
                self.assertEqual(confirmed, [])


    def test_save_exception_can_retry_and_confirm_once(self):
        rows, _, confirmed = self.run_result(True, fail=True, retry_after_failure=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(confirmed), 1)


class LiveSavedResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_confirmed_and_reconnect_have_one_count_key(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        async def read(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 2))
        try:
            async with asyncio.timeout(5):
                while not server.bound_port:
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=result"
                async with connect(url, proxy=None) as peer:
                    self.assertEqual((await read(peer))["data"]["status"], "inactive")
                    tick(state, "play", 0)
                    tick(state, "result_exscore", .1)
                    pending = await read(peer)
                    saved(state)
                    confirmed = await read(peer)
                    self.assertEqual(confirmed["play_id"], pending["play_id"])
                    self.assertIsNotNone(confirmed["play_id"])
                    await peer.send('{"type":"request_snapshot"}')
                    self.assertEqual(await read(peer), confirmed)
                async with connect(url, proxy=None) as peer:
                    self.assertEqual(await read(peer), confirmed)
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
            self.assertIsNone(server.bound_port)


    async def test_pending_flicker_keeps_play_only_after_sqlite_and_title_evidence(self):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())
        try:
            async with asyncio.timeout(6):
                while not server.bound_port:
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=result"
                async with connect(url, proxy=None) as peer:
                    async def receive():
                        return json.loads(await peer.recv())
                    self.assertEqual((await receive())["data"]["status"], "inactive")
                    on = AppSaveHookTests().run_result(True, state=state, pending_flicker=True)
                    self.assertEqual(len(on[0]), 1)
                    first = await receive()
                    self.assertEqual(first["data"]["status"], "pending")
                    self.assertIsNotNone(first["play_id"])
                    self.assertEqual((await receive())["data"]["status"], "inactive")
                    second = await receive()
                    self.assertEqual((second["data"]["status"], second["play_id"]), ("pending", None))
                    final = await receive()
                    self.assertEqual(final["data"]["status"], "confirmed")
                    self.assertEqual(final["play_id"], first["play_id"])
                    self.assertTrue(final["data"]["chart_changed"])
                    self.assertEqual((final["data"]["music"]["difficulty"], final["data"]["score"]),
                                     ("EXH", on[0][0]["score"]))
                async with connect(url, proxy=None) as peer:
                    self.assertEqual(json.loads(await peer.recv()), final)
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))

    async def test_registered_while_capture_stale_matches_sqlite_and_reconnects(self):
        helper = AppSaveHookTests()
        for mode in (detect_mode.result, detect_mode.result_exscore):
            for age, duplicate in ((.99, False), (1., False), (1.1, False), (1.1, True), (2., False)):
                with self.subTest(mode=mode, age=age, duplicate=duplicate):
                    await self.verify_sqlite_case(helper, mode, age, duplicate)

    async def verify_sqlite_case(self, helper, mode, age, duplicate):
        server = DeveloperApiServer(0)
        state = DeveloperApiState(server)
        server.start(state.initial())

        async def receive(peer):
            return json.loads(await asyncio.wait_for(peer.recv(), 2))

        try:
            async with asyncio.timeout(6):
                while not server.bound_port:
                    self.assertFalse(server.start_error, server.start_error)
                    await asyncio.sleep(.01)
                url = f"ws://127.0.0.1:{server.bound_port}/api/v1?topics=result"
                async with connect(url, proxy=None) as peer:
                    self.assertEqual((await receive(peer))["data"]["status"], "inactive")
                    off = helper.run_result(False, duplicate=duplicate, mode=mode)
                    on = helper.run_result(True, duplicate=duplicate, mode=mode, state=state, stale_at=age)
                    self.assertEqual(on[:2], off[:2])
                    self.assertEqual(len(on[0]), 1)
                    pending = await receive(peer)
                    self.assertEqual(pending["data"]["status"], "pending")
                    settled = await receive(peer)
                    if age >= 2:
                        self.assertEqual(settled["data"]["status"], "unavailable")
                        settled = await receive(peer)
                    successful = age < 2 and not duplicate
                    self.assertEqual(settled["data"]["status"], "confirmed" if successful else "unavailable")
                    if successful:
                        self.assertEqual(settled["play_id"], pending["play_id"])
                        self.assertEqual((settled["data"]["score"], settled["data"]["ex_score"]),
                                         (9_876_543, 4321))
                    else:
                        self.assertIsNone(settled["data"]["confirmation_sequence"])
                async with connect(url, proxy=None) as peer:
                    snapshot = await receive(peer)
                    self.assertEqual(snapshot, settled)
                    await peer.send('{"type":"request_snapshot"}')
                    self.assertEqual(await receive(peer), settled)
        finally:
            self.assertTrue(await asyncio.to_thread(server.stop, 3))
