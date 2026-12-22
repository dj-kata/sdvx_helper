import io
import json
import unittest

from misc.verify_r12_live import HandoffCheck, consume


MUSIC = dict(title="Current", difficulty="MXM", level=19, source="detect")


class Timeline:
    def __init__(self):
        self.check = HandoffCheck()
        self.seq = 0

    def at(self, at, kind, *, play_id=None, session="session", snapshot=False, **data):
        self.seq += 1
        event = dict(version=1, type=kind, timestamp_ms=at, session_id=session,
                     sequence=self.seq, play_id=play_id, data=data)
        return self.check.observe(event, snapshot=snapshot)

    def detect(self):
        self.at(10, "screen", mode="detect", capture_ready=True)
        self.at(50, "select", music=MUSIC)

    def loading(self):
        self.at(100, "select", music=None)
        self.at(100, "screen", mode="init", capture_ready=True)

    def play(self, at=4799, music=MUSIC, play_id="one", **extra):
        return self.at(at, "play", play_id=play_id, music=music, active=True, **extra)


class HandoffCheckTests(unittest.TestCase):
    def test_detect_handoff_at_observed_delay_and_later_topics(self):
        t = Timeline()
        t.detect()
        t.loading()
        self.assertEqual(t.play()["verdict"], "pass")
        self.assertTrue(t.check.passed(1))
        self.assertFalse(t.check.passed(2))
        self.assertIsNone(t.play(at=4800, music=None))
        t.at(4800, "screen", mode="play", capture_ready=True)
        self.assertIsNone(t.at(9000, "result", status="confirmed"))
        self.assertEqual(len(t.check.results), 1)

    def test_null_wrong_song_difficulty_level_or_source_fails(self):
        for value in (None, dict(MUSIC, title="Other"), dict(MUSIC, difficulty="EXH"),
                      dict(MUSIC, level=18), dict(MUSIC, source="select")):
            with self.subTest(value=value):
                t = Timeline()
                t.detect()
                t.loading()
                self.assertEqual(t.play(music=value)["verdict"], "fail")
                self.assertFalse(t.check.passed(1))

    def test_direct_detect_to_play_tolerates_public_select_clear(self):
        t = Timeline()
        t.detect()
        t.at(100, "select", music=None)
        self.assertEqual(t.play(at=100)["verdict"], "pass")

    def test_no_valid_detect_is_inconclusive_and_ordinary_select_is_not_detect(self):
        t = Timeline()
        t.at(10, "screen", mode="select", capture_ready=True)
        t.at(50, "select", music=dict(MUSIC, source="select"))
        self.assertEqual(t.play(music=None)["verdict"], "inconclusive")
        self.assertFalse(t.check.passed(1))

    def test_boundaries_do_not_renew_on_init_and_return_to_select_cancels(self):
        for ms, verdict in ((8099, "pass"), (8100, "inconclusive"), (9000, "inconclusive")):
            with self.subTest(ms=ms):
                t = Timeline()
                t.detect()
                t.loading()
                t.at(4000, "screen", mode="init", capture_ready=True)
                self.assertEqual(t.play(at=ms)["verdict"], verdict)
        t = Timeline()
        t.detect()
        t.loading()
        t.at(400, "screen", mode="select", capture_ready=True)
        self.assertEqual(t.play()["verdict"], "inconclusive")

    def test_capture_outage_retires_observed_detect_even_if_capture_resumes(self):
        t = Timeline()
        t.detect()
        t.loading()
        t.at(200, "screen", mode="init", capture_ready=False)
        t.at(2200, "screen", mode="init", capture_ready=True)
        self.assertEqual(t.play()["verdict"], "inconclusive")

    def test_snapshots_and_session_switch_do_not_create_handoff_evidence(self):
        t = Timeline()
        t.detect()
        t.check.new_connection()
        self.assertEqual(t.play(snapshot=True)["verdict"], "inconclusive")
        self.assertIsNone(t.play())
        t = Timeline()
        t.detect()
        self.assertEqual(t.play(session="new")["verdict"], "inconclusive")
        t = Timeline()
        t.at(10, "screen", mode="detect", capture_ready=True, snapshot=True)
        t.at(50, "select", music=MUSIC, snapshot=True)
        self.assertEqual(t.play()["verdict"], "inconclusive")

    def test_short_unavailable_result_during_load_does_not_renew_candidate(self):
        for play_at, verdict in ((5614, "pass"), (8100, "inconclusive")):
            with self.subTest(play_at=play_at):
                t = Timeline()
                t.detect()
                t.loading()
                t.at(1957, "result", status="unavailable")
                t.at(1957, "screen", mode="result", capture_ready=True)
                t.at(2064, "screen", mode="init", capture_ready=True)
                self.assertEqual(t.play(at=play_at)["verdict"], verdict)

    def test_actual_result_settlement_retires_load_candidate(self):
        t = Timeline()
        t.detect()
        t.loading()
        t.at(1957, "screen", mode="result", capture_ready=True)
        t.at(1980, "result", status="confirmed", confirmation_sequence=1)
        t.at(2064, "screen", mode="init", capture_ready=True)
        self.assertEqual(t.play()["verdict"], "inconclusive")

    def test_handoff_pass_can_be_wrong_and_unlinked_result_does_not_prove_handoff(self):
        t = Timeline()
        t.detect()
        t.loading()
        self.assertEqual(t.play()["verdict"], "pass")
        correct = dict(MUSIC, difficulty="EXH", level=15, source="result")
        t.at(8000, "result", play_id="one", status="confirmed", confirmation_sequence=1,
             music=correct, chart_changed=True)
        t.at(8100, "result", status="confirmed", confirmation_sequence=2, music=correct)
        t.at(8200, "result", status="confirmed", confirmation_sequence=2, music=correct)
        linked, unlinked = t.check.chart_report("EXH")
        self.assertEqual(linked["detect_vs_confirmed"], "mismatch")
        self.assertEqual(linked["play_vs_expected_difficulty"], "mismatch")
        self.assertEqual(linked["result_vs_expected_difficulty"], "match")
        self.assertEqual(unlinked["play_vs_confirmed"], "unknown")
        self.assertFalse(unlinked["link_observed"])

    def test_logs_raw_event_and_outcome_separately(self):
        out = io.StringIO()
        event = dict(version=1, type="play", timestamp_ms=100, session_id="ID",
                     sequence=1, play_id="play", data={"active": True, "music": None})
        consume(out, HandoffCheck(), event)
        events = list(map(json.loads, out.getvalue().splitlines()))
        self.assertEqual([line["kind"] for line in events], ["api", "handoff"])
        self.assertEqual(events[0]["event"], event)
        self.assertEqual(events[1]["outcome"]["verdict"], "inconclusive")


class IdentityCheckTests(unittest.TestCase):
    def terminal(self, gap, split=False, confirmed=True):
        t = Timeline()
        t.at(0, "screen", mode="select", capture_ready=True)
        t.play(at=100, music=None, ex_score=4300, ex_score_valid=True)
        t.at(744, "play", play_id="one", music=None, active=False)
        t.at(744, "screen", mode="init", capture_ready=True)
        t.play(at=744+gap, music=None, play_id="two" if split else "one")
        t.at(744+gap, "screen", mode="play", capture_ready=True)
        t.at(10045, "result", status="pending", play_id="two" if split else "one")
        if confirmed:
            t.at(10786, "result", status="confirmed", confirmation_sequence=1,
                 play_id="two" if split else "one")
        return t.check.identity_report(1)

    def test_end_split_detected_even_without_chart_or_confirmation(self):
        for gap in (2632, 2636):
            for confirmed in (True, False):
                with self.subTest(gap=gap, confirmed=confirmed):
                    self.assertEqual(self.terminal(gap, True, confirmed)["verdict"], "fail")

    def test_same_id_and_null_music_are_independent_of_r12(self):
        for gap in (321, 436, 2632):
            self.assertEqual(self.terminal(gap)["verdict"], "pass")

    def test_new_valid_play_and_selection_not_inferred_as_split(self):
        for boundary, valid in (("select", False), ("detect", False), (None, True)):
            t = Timeline()
            t.play(at=100, music=None, ex_score=4300, ex_score_valid=True)
            if boundary:
                t.at(200, "screen", mode=boundary, capture_ready=True)
            t.play(at=500, play_id="two", music=None, ex_score=5 if valid else None,
                   ex_score_valid=valid)
            t.at(900, "result", status="confirmed", confirmation_sequence=1, play_id="two")
            self.assertEqual(t.check.identity_report(1)["verdict"], "pass")

    def test_startup_and_reconnect_do_not_prove_link(self):
        t = Timeline()
        t.at(0, "result", status="confirmed", confirmation_sequence=1, play_id=None)
        t.play(at=100, music=None, snapshot=True)
        t.at(600, "result", status="confirmed", confirmation_sequence=2, play_id="one")
        self.assertEqual(t.check.identity_report(1)["verdict"], "inconclusive")

    def test_duplicate_confirmation_distinct_sequence_is_failure(self):
        t = Timeline()
        t.play(at=100, music=None)
        for seq in (1, 1, 2):
            t.at(500 + seq, "result", status="confirmed", confirmation_sequence=seq, play_id="one")
        self.assertEqual(t.check.identity_report(1)["verdict"], "fail")


if __name__ == "__main__":
    unittest.main()
