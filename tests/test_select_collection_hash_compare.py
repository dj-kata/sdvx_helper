"""Generated publications only. No game, route, real clock or key adapter."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import ImageFilter

from tests.select_collection_test_support import neighbor
from tests.test_select_collection_e import move_strip
from tests.test_select_collection_quality import artwork, low, with_center
from tests.test_select_collection_r47 import chart
from tools import demo_select_propose as demo, select_collection_capture as cap
from tools.select_collection_hash_compare import compare_rows, compare_stream, horizontal_evidence
from tools.select_collection_e import inspect_frame


class HashComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.calibration(root)
            cls.cal = cap.load_calibration(root / 'calibration.json')
        cls.art = artwork(697)
        cls.nov = with_center(chart(0, 0, 51), cls.art)
        cls.adv = with_center(chart(0, 1, 51), cls.art)
        cls.a, cls.b, cls.c = chart(0, 0, 91), chart(0, 0, 791), chart(0, 1, 531)
        cls.before = neighbor(neighbor(cls.a, cls.b, 174), cls.c, 348)
        cls.after = neighbor(neighbor(cls.b, cls.a, -174), cls.c, 174)

    def replay(self, source, frames, key='RIGHT', *, passive=False, update=None, incomplete=False,
               calibration=None, report=False):
        def publications():
            for n, image in enumerate(frames, 1):
                frame = image.copy()
                frame.putpixel((0, 0), (n, n, n))
                facts = dict(generation=1, sequence=n, at=n*.16, now=n*.16,
                             sender_new=True, gap_verified=True)
                if update and n == len(frames):
                    facts.update(update)
                yield frame, facts
        result = compare_stream(cap.Detector(calibration or self.cal), source, publications(), key=key,
                                generation=1, sequence=0, at=0., t_up=None if passive else .01,
                                passive=passive, incomplete=incomplete)
        for profile in result['profiles'].values():
            self.assertEqual(profile['next_key_permission'], 'not_authorized')
            self.assertEqual(profile['linkage'], 'manual_only')
        return result if report else result['profiles']['E400_300']

    def test_equal_levels_down_and_horizontal_intruder(self):
        before, after = self.before, self.after
        self.assertEqual(compare_rows(before, after)['outcome'], 'one_row')
        p = self.replay(before, [after]*3, 'DOWN', passive=True)
        self.assertTrue(p['e_movement'] and p['hash_movement'])
        self.assertIsNone(p['quality_comparison'])
        self.assertFalse(p['hash_review'] or p['e_candidate'])
        for bad in (chart(0, 1, 901), chart(1, 1, 51)):
            p = self.replay(self.nov, [bad]*3)
            self.assertFalse(p['e_movement'] or p['hash_movement'])

    def test_horizontal_controls_and_variant_scope(self):
        altered = self.adv.copy()
        for box in ((12, 810, 480, 888), (160, 980, 500, 1030)):
            altered.paste('red', box)
        for dest in (self.adv, altered):
            p = self.replay(self.nov, [dest]*3)
            self.assertTrue(p['e_candidate'] and p['hash_review'])
        self.assertTrue(self.replay(self.adv, [self.nov]*3, 'LEFT')['hash_review'])
        d = cap.Detector(self.cal)
        a, b = (inspect_frame(d, chart(0, slot, seed)) for slot, seed in ((2, 91), (3, 731)))
        self.assertEqual(horizontal_evidence(a, b, 1), 'manual_variant_review')
        for extra in ({'variant_approved': True}, {'sender_new': None}):
            with self.assertRaises(ValueError):
                self.replay(self.nov, [self.adv]*3, update=extra)

    def test_stable_hash_is_not_an_approval(self):
        coarse = with_center(self.adv, low(self.art))
        p = self.replay(self.nov, [coarse]*3)
        self.assertTrue(p['hash_movement'])
        self.assertEqual(p['quality_comparison'], dict(current=False, relaxed=False))
        self.assertFalse(p['hash_review'] or p['e_candidate'])
        # A smooth, stationary blur can fool even the screened comparison.
        blurred = with_center(self.adv, self.art.filter(ImageFilter.GaussianBlur(1.4)))
        p = self.replay(self.nov, [blurred]*3)
        self.assertFalse(p['e_candidate'])
        self.assertEqual(p['quality_comparison'], dict(current=False, relaxed=True))
        self.assertTrue(p['hash_review'])
        self.assertEqual(p['linkage'], 'manual_only')
        self.assertFalse(self.replay(self.nov, [coarse]*2 + [self.adv]*2)['hash_review'])
        refined = self.replay(self.nov, [coarse]*2 + [self.adv]*3)
        self.assertEqual(refined['quality_comparison'], dict(current=True, relaxed=True))
        self.assertTrue(refined['hash_review'])
        self.assertFalse(self.replay(self.nov, [self.adv]*3 + [coarse])['hash_review'])

    def test_replay_rejects_incomplete_mixed_and_stale(self):
        for update in (dict(sequence=2, at=.32), dict(generation=2), dict(now=.84),
                       dict(sender_new=False), dict(gap_verified=False), dict(at=.73, now=.73)):
            with self.subTest(update=update):
                self.assertFalse(self.replay(self.nov, [self.adv]*3, update=update)['hash_review'])
        self.assertFalse(self.replay(self.nov, [self.adv]*3, incomplete=True)['hash_review'])
        mixed = self.adv.copy()
        mixed.paste(chart(1, 0, 72).crop(cap.BOXES['jacket']), cap.BOXES['jacket'])
        blank = self.adv.copy()
        blank.paste('black', cap.BOXES['difficulty'])
        for bad in (mixed, blank, move_strip(self.adv, 3)):
            self.assertFalse(self.replay(self.nov, [bad]*3)['hash_review'])
        for bad in (self.before, move_strip(self.after, 3), neighbor(self.c, self.b, -174)):
            self.assertFalse(self.replay(self.before, [bad]*3, 'DOWN', passive=True)['hash_movement'])

    def test_distance_and_legacy_rank_are_not_song_identity(self):
        from tools.select_collection_hash_compare import jacket_hashes
        from tools.select_propose_match import _ranking

        # Same levels, same thumbnail, different fixed titles. Conversely
        # one song can switch artwork in place without changing its text.
        other = with_center(chart(0, 1, 731), self.art)
        alternate = with_center(self.adv, artwork(421))

        def distance(dest):
            return compare_rows(self.nov, dest)['pairs']['selected']['fixed']['hamming']

        self.assertEqual(distance(other), 0)
        self.assertGreater(distance(alternate), distance(other))
        self.assertFalse(self.replay(self.nov, [other]*3)['hash_movement'])
        self.assertTrue(self.replay(self.nov, [alternate]*3)['hash_movement'])

        # A stable readout can still disagree with an obsolete reference.
        old, _ = jacket_hashes(self.adv.crop(cap.BOXES['jacket']))
        index = {'adv': [('target', 'a', old ^ 0xffff), ('other', 'b', old ^ 7)]}
        self.assertEqual(_ranking(index, 'adv', old)[0]['song'], 'other')
        self.assertTrue(self.replay(self.nov, [self.adv]*3)['hash_review'])

    def test_badge_gaps_and_conflicts_are_not_quality_failures(self):
        from tools.select_propose_image import _right_feature

        reduced = dict(self.cal, right={k: v for k, v in self.cal['right'].items() if k[1] != 8})
        reduced['right']['adv', 11] = [_right_feature(demo.difficulty_image('adv', 11))]
        conflict = self.adv.copy()
        conflict.paste(self.nov.crop(cap.BOXES['difficulty']), cap.BOXES['difficulty'])
        for cal, adv, status, reason in (
                (reduced, self.adv, 'unverified', 'outside_calibration'),
                (self.cal, conflict, 'conflict', 'right_conflict'),
                (self.cal, self.adv, 'match', None)):
            d = cap.Detector(cal)
            a, b = (inspect_frame(d, im) for im in (self.nov, adv))
            back = self.replay(adv, [self.nov]*3, 'LEFT', calibration=cal, report=True)
            out = self.replay(self.nov, [adv]*3, calibration=cal, report=True)
            for badge in (back['source_badge'], out['frames'][-1]['badge_evidence']):
                self.assertEqual((badge['status'], badge['reason']), (status, reason))
            if reason:
                self.assertEqual(back['profiles'], {})
                self.assertEqual(back['veto'], horizontal_evidence(b, a, -1))
                self.assertEqual(horizontal_evidence(a, b, 1), 'destination_badge_' + reason)
                self.assertIsNone(out['profiles']['E400_300']['quality_comparison'])
                if status == 'unverified':
                    self.assertEqual(back['source_badge']['coverage']['slot'], 'covered')
                    self.assertTrue(out['profiles']['E400_300']['e_candidate'])
                    self.assertFalse(out['profiles']['E400_300']['hash_movement'])
            else:
                for result in (back, out):
                    p = result['profiles']['E400_300']
                    self.assertTrue(p['e_candidate'] and p['hash_review'])
                    self.assertEqual(p['quality_comparison'], dict(current=True, relaxed=True))

    def test_registered_and_fixed_distances_have_separate_coordinates(self):
        for dy, expected in ((0, 'one_row'), (5, 'transition')):
            after = move_strip(self.after, dy) if dy else self.after
            r = compare_rows(self.before, after)
            self.assertEqual((r['offset'], r['outcome']), (dy, expected))
            pair = r['pairs']['expected']
            self.assertEqual((pair['source_row'], pair['current_row']), (1, 0))
            self.assertEqual(pair['registered'], dict(hamming=0, rgb_mae=0, art='match'))
            self.assertEqual(pair['fixed']['hamming'], 60 if dy else 0)
            self.assertAlmostEqual(pair['fixed']['rgb_mae'], 32.0078125 if dy else 0)

    def test_blur_changes_hash_without_changing_synthetic_proposal(self):
        from tests.test_select_propose_match import master, propose
        from tools.select_collection_hash_compare import jacket_hashes
        from tools.select_propose_image import analyze_images

        # Freeze the evidence and legacy references before perturbing only the hashes.
        images = {k + '.png': v for k, v in cap.crops(self.adv).items()}
        original = analyze_images(images, self.cal)
        original['digest'] = cap.crop_digest(cap.crops(self.adv)).hex()
        m = master()
        m['jacket']['adv'] = {'A': original['hash8'], 'B': demo.old_hash(demo.jacket(48))}
        base = jacket_hashes(images['jacket.png'])
        for art, distances in ((self.art, (0, 0)), (self.art.filter(ImageFilter.GaussianBlur(1.4)), (0, 1)),
                               (low(self.art), (0, 2))):
            im = with_center(self.adv, art)
            hashes = jacket_hashes(im.crop(cap.BOXES['jacket']))
            self.assertEqual(tuple((a ^ b).bit_count() for a, b in zip(base, hashes)), distances)
            row = dict(original, source='fixture', hash8=f'{hashes[0]:016x}', hash16=f'{hashes[1]:064x}')
            result = propose([row], m)['fixture']
            self.assertEqual(result['candidates'][0]['distance'], 0)
            self.assertEqual(result['candidate_gap'], 27)
            self.assertEqual((result['proposal_song'], result['status']), ('A', 'direct'))
