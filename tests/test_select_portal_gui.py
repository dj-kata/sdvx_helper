"""Run from repository root. Pure view tests, no Qt, Portal connection, DB or private captures."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path.cwd()))
from src.select_addon import catalog
from tools.select_review_ui import chart_label, chart_search, group_label

RAW = '&#8364;omet popcorn'
VISIBLE = '€omet popcorn'
KEY = 'd35da44d79f84be9f57b0c05886ed9b8b2b1e217f3f2a11a2307d7555d58fd48'

def fixture(name, artist='Artist', alias=None):
    row = [name, artist, '', 0, 0, 0, 18]
    if alias is not None:
        row.append(alias)
    master = {'titles': {name: row}}
    charts = catalog(master['titles'])
    return master, charts, next(iter(charts))

class PortalText(unittest.TestCase):
    def test_canonical_key_must_not_change(self):
        master, charts, key = fixture(RAW, alias=VISIBLE)
        self.assertEqual(KEY, key)
        self.assertEqual(charts[key]['song'].encode('utf8'), RAW.encode('utf8'))
        self.assertEqual(charts[key]['title'], RAW)
        self.assertNotEqual(key, sha256((VISIBLE+'maximum').encode()).hexdigest())
        self.assertNotEqual(master['titles'][RAW][0].encode(), master['titles'][RAW][7].encode())

    def test_label_from_v2_not_old_alias(self):
        master, charts, key = fixture(RAW, 'X&#9825;Y', alias='old spelling only')
        label = chart_label(charts, key, master)
        self.assertIn(VISIBLE, label)
        self.assertIn('X♡Y', label)
        self.assertNotIn('old spelling only', label)

    def test_group_label_without_alias(self):
        master, charts, key = fixture(RAW)
        session = SimpleNamespace(inputs=SimpleNamespace(charts=charts,master=master),
                                  effective_key=lambda _:key, warnings=lambda _:[])
        label = group_label([{'source':'chart_a','right_check':{}}], session)
        self.assertIn(VISIBLE, label)

    def test_raw_label_artist_and_key_search(self):
        m,c,k = fixture(RAW,'X&#9825;Y')
        for q in (RAW, VISIBLE, 'X♡Y', 'X&#9825;Y', '€omet X♡Y', k):
            with self.subTest(q=q):
                self.assertEqual(chart_search(c,q,'APPEND',m),[k])

    def test_distinct_keys_can_have_identical_display(self):
        m,c,k = fixture(RAW)
        m['titles'][VISIBLE] = [VISIBLE,'Artist','',0,0,0,18]
        c = catalog(m['titles'])
        self.assertEqual(len(c),2)
        self.assertEqual(set(chart_search(c,VISIBLE,'APPEND',m)),set(c))
        for each in c:
            self.assertEqual(chart_search(c,each,'APPEND',m),[each])
            self.assertEqual(c[each]['song'].encode('utf8'),c[each]['title'].encode('utf8'))
        self.assertEqual(c[k]['song'],RAW)

    def test_complete_references_once_only(self):
        for raw, wanted in [('A&#x20AC;B','A€B'),('A&amp;B','A&B'),
                            ('X&amp;#8364;Y','X&#8364;Y'),('A & B','A & B'),
                            ('A&notit;B','A&notit;B'),('A&#8364B','A&#8364B')]:
            with self.subTest(raw=raw):
                m,c,k=fixture(raw)
                label=chart_label(c,k,m)
                self.assertIn(wanted,label)
                if raw=='X&amp;#8364;Y':
                    self.assertNotIn('X€Y',label)

    def test_no_mutation_or_alias_substitution(self):
        # Decomposed v1 alias must not replace the v2 display; no accent normalization.
        m,c,k=fixture('Appliqu&#233;',alias='Applique\u0301')
        before=deepcopy((m,c))
        label=chart_label(c,k,m)
        for q in ('Appliqué','Appliqu&#233;',k):
            chart_search(c,q,master=m)
        self.assertEqual(before,(m,c))
        self.assertIn('Appliqué',label)
        self.assertNotIn('Applique\u0301',label)

if __name__=='__main__':
    unittest.main(verbosity=2)
