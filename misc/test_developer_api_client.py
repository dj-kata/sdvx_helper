"""Consumer-side replay and live-expiry checks using synthetic v1 messages."""

import unittest

from misc.developer_api_client import View


class DeveloperApiClientTest(unittest.TestCase):
    def setUp(self):
        self.view = View()
        self.seen = set()

    def event(self, topic, sequence, play_id, data, *, session="first", now=0, wall_ms=1234):
        return self.view.update({
            "version": 1, "type": topic, "session_id": session, "play_id": play_id,
            "sequence": sequence, "timestamp_ms": wall_ms, "data": data,
        }, self.seen, now=now, wall_ms=wall_ms)

    def test_redisplayed_confirmation_and_reconnect_do_not_count_twice(self):
        data = {"status": "confirmed", "confirmation_sequence": 1}
        self.assertEqual(self.event("result", 1, "a", data), "confirmed")
        self.assertIsNone(self.event("result", 1, "a", data))
        self.assertEqual(self.event("result", 4, "a", data), "confirmed snapshot (not counted again)")
        self.seen.clear()
        self.assertEqual(self.event("result", 4, "a", data), "confirmed snapshot (not counted again)")
        self.assertEqual(self.event("result", 1, "a", data, session="second"), "confirmed")

    def test_save_for_another_play_does_not_replace_live_score(self):
        live = {
            "active": True, "observed_at_ms": 1234, "score_valid": True, "score": 0,
            "ex_score_valid": False, "ex_score": None,
        }
        self.event("play", 1, "live", live)
        self.assertEqual(self.view.live, {"score": 0})
        confirmed = {"status": "confirmed", "confirmation_sequence": 1}
        self.event("result", 1, "other", confirmed)
        self.event("result", 2, None, {**confirmed, "confirmation_sequence": 2})
        self.assertEqual(self.view.live, {"score": 0})
        self.event("result", 3, "live", {**confirmed, "confirmation_sequence": 3})
        self.assertFalse(self.view.live)
        self.event("play", 2, "live", live)
        self.assertFalse(self.view.live)

    def test_heartbeat_does_not_extend_old_observation(self):
        live = {
            "active": True, "observed_at_ms": 1234, "score_valid": False, "score": None,
            "ex_score_valid": True, "ex_score": 40,
        }
        self.event("play", 1, "a", live)
        self.event("play", 2, "a", live, now=4, wall_ms=5234)
        self.assertEqual(self.view.live, {"ex_score": 40})
        self.assertTrue(self.view.expire(5))
