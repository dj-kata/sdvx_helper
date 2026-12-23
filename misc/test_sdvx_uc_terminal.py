"""A flickering finish is not proof of a completed chain."""
import unittest

from misc.test_sdvx_late_completion import Episode, save_via_app
from misc.test_sdvx_live_api import reading
from src.classes import clear_lamp


class UCTerminalTests(unittest.TestCase):
    def test_flicker_with_or_without_matching_points_never_extends_window(self):
        blank = reading(None, None, None)
        for lamp in (clear_lamp.uc, clear_lamp.puc):
            for delta in (0, 4500):
                e = Episode()
                e.row.lamp = lamp
                e.row.score += delta
                e.go(0, "init")
                for start, end in ((2400, 2510), (2630, 3500), (3610, 3730), (3940, 7990)):
                    e.go(start, "play", blank)
                    e.go(end, "init", fill=blank)
                e.pending(15450)
                note = e.s.result_correlation_evidence(dict(score=e.row.score, exscore=e.row.exscore))
                self.assertEqual(note, dict(elapsed_ms=15450, late_candidate=False,
                                             discarded="incomplete_first_return",
                                             accepted_score_matches=delta == 0, accepted_ex_matches=True))
                e.save(15680)
                self.assertIsNone(e.confirmed()[0]["play_id"])

    def test_uc_requires_both_fields_even_with_good_return(self):
        for delta, finish, linked in ((0, 15000, True), (1, 15000, False), (0, 15001, False)):
            e = Episode()
            e.depart()
            e.row.lamp = clear_lamp.uc
            e.row.score += delta
            e.pending(12000)
            e.save(finish)
            self.assertEqual(e.confirmed()[0]["play_id"], e.pid if linked else None)

    def test_normal_deadline_still_links_ex_after_multiple_flashes(self):
        e = Episode(mode="ex_score")
        blank = reading(None, None, None)
        e.go(0, "init")
        e.go(100, "play", blank)
        e.go(225, "init")
        e.go(330, "play", blank)
        e.go(4400, "init", fill=blank)
        e.pending(5800)
        e.go(6300, "result_exscore")
        off = save_via_app(e, enabled=False)
        on = save_via_app(e, enabled=True)
        self.assertEqual(off, on)
        self.assertEqual(len(on[0]), 1)
        self.assertEqual([m["play_id"] for m in e.confirmed()], [e.pid])
