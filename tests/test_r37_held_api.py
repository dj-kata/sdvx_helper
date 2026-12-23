"""R37: real held-chart classification, UI handlers and periodic API dispatch.

The existing fixtures supply only synthetic pixels and mocked external capture/UI.
Use the actual MainWindow methods and DeveloperApiState through both routes.
"""
from functools import partial
import json
import unittest

from misc import test_result_capture_identity as capture_fixture
from src.classes import detect_mode as Mode, difficulty
from tests import test_pr64_review as held_fixture


class R37HeldAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capture_fixture.ResultCaptureIdentityTests.setUpClass()

    def prepare(self, *, api_on=True):
        held = self.held = held_fixture.HeldCases()
        self.addCleanup(held.doCleanups)
        held.setUp()
        cap = self.cap = capture_fixture.ResultCaptureIdentityTests()
        self.addCleanup(cap.doCleanups)
        cap.start(api_on=api_on)
        cap.reader.select_held = False
        cap.tick(Mode.select)
        self.api = cap.app._developer_api_state
        if self.api is not None:
            self.api.selection("C", difficulty.novice, 7)
            self.assertEqual(self.last_select()["title"], "C")
        cap.app.current_title = "C"
        cap.app.current_diff = difficulty.novice
        cap.app._last_select_cursong_key = ("C", difficulty.novice)
        cap.app.score_viewer = held.view
        for name in ("_hold_select", "_process_select", "register_select_score_from_hotkey"):
            setattr(cap.app, name, partial(getattr(cap.window, name), cap.app))

        def read_select():
            data = held.sr.read_from_select()
            cap.reader.select_held = held.sr.select_held
            cap.reader.select_edit_token = held.sr.select_edit_token
            return data

        cap.reader.read_from_select.side_effect = read_select
        self.offset = len(cap.sink.events)

    def last_select(self):
        return next(e["data"]["music"] for e in reversed(self.cap.sink.events)
                    if e["type"] == "select")

    def hold(self, route):
        if route == "f7":
            self.cap.app.register_select_score_from_hotkey()
        else:
            self.cap.tick(Mode.select)
        self.assertTrue(self.held.sr.select_held)
        self.assertIsNone(self.cap.app.current_title)
        self.held.view._try_auto_register()
        self.held.view._do_register.assert_not_called()

    def check_route(self, route, *, decide=False):
        self.prepare()
        self.hold(route)
        selected = self.last_select()
        # Repeated F7 or timer holds must not emit a second null selection.
        self.hold(route)
        if decide:
            self.cap.decide("D")
        self.cap.tick(Mode.play)
        playing = self.cap.sink.last_play()["data"]["music"]
        observed = {"route": route, "decide": decide, "select": selected, "play": playing}
        print("R37 observed:", json.dumps(observed, ensure_ascii=False), flush=True)
        # Record *both* before assertion, so baseline failures expose play too.
        self.assertIsNone(selected)
        if decide:
            self.assertEqual(playing["title"], "D")
            self.assertEqual(playing["source"], "detect")
        else:
            self.assertIsNone(playing)
        events = self.cap.sink.events[self.offset:]
        cleared = [e for e in events if e["type"] == "select" and e["data"]["music"] is None]
        self.assertEqual(len(cleared), 2 if decide else 1)
        self.assertFalse(any((e["data"].get("music") or {}).get("title") == "C"
                             for e in events if e["type"] in ("select", "play")))
        self.assertEqual(len([e for e in events if e["type"] == "play" and e["data"]["active"]]), 1)
        self.assertEqual(self.cap.rows(), [])

    def test_f7_direct_play(self):
        self.check_route("f7")

    def test_periodic_direct_play(self):
        self.check_route("periodic")

    def test_f7_then_decided_chart(self):
        self.check_route("f7", decide=True)

    def test_periodic_then_decided_chart(self):
        self.check_route("periodic", decide=True)

    def test_api_off_and_manual_correction(self):
        self.prepare(api_on=False)
        self.hold("f7")
        self.hold("periodic")
        self.held.sel.append(held_fixture.SimpleNamespace(text=lambda: "A"))
        self.held.view._edit_lamp_user_selected = True
        self.held.view._on_edit_add_clicked()
        self.held.view._do_register.assert_called_once()
        self.assertEqual(self.held.view._do_register.call_args.args[0], "A")
        self.cap.tick(Mode.play)
        self.assertEqual(self.cap.sink.events, [])
        self.assertEqual(self.cap.rows(), [])
