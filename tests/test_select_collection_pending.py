"""Virtual publications during non-initial writes and costly verification."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tools import select_collection as app
from tools.select_collection_route import Halt


class PendingPublications(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()

    def drive(self, mode, count, target, *, duplicate=False, fault=None, cost=0):
        clock = live.FakeClock()
        collector = live.ContinuousCollector()
        frame = app.Walk.frame
        run = app.run_auto
        records = []
        checks = []
        taps = []

        def timed_frame(walk, ob, **kw):
            save = kw['save']

            def timed_save(current):
                if len(records) == target:
                    clock.sleep(.15)
                return save(current)

            return frame(walk, ob, **dict(kw, save=timed_save))

        def exercise(source, detector, recorder, win, **kw):
            record, observe, tap, poll = recorder.record, detector.observe, win.tap, source.poll

            def write(ob, **options):
                delayed = len(records) == target
                if delayed and duplicate:
                    # Prepopulate the real local catalog without crediting Walk.
                    seed = app.Recorder(recorder.catalog, mode, recorder.method, log=lambda _: None)
                    self.assertEqual(seed.record(ob, **options)[0], 'saved')
                if delayed and fault == 'write':
                    raise Halt('write failed')
                result = record(ob, **options)
                if delayed:
                    clock.sleep(.21)
                records.append((clock.now, result[0]))
                return result

            def receive():
                sample = poll()
                if len(records) == target+1 and len(checks) == 1:
                    if fault == 'generation':
                        return replace(sample, generation=77)
                    if fault == 'regression':
                        return replace(sample, at=records[-1][0]-.01)
                    if fault == 'stale':
                        return replace(sample, at=clock.now-.5)
                return sample

            def analyze(image):
                if len(records) == target+1:
                    checks.append(clock.now)
                    if len(checks) <= 2:
                        clock.sleep(cost)
                    if fault == 'conflict' and len(checks) == 3:
                        return observe(live.frame(1, 0))
                return observe(image)

            pressed, check = win.pressed, win.check

            def stop(key):
                return (fault == 'stop' and len(checks) == 2 and key == win.F9) or pressed(key)

            def focus():
                if fault == 'focus' and len(checks) == 2:
                    raise Halt('focus lost')
                check()

            def issue(key):
                taps.append((clock.now, key))
                tap(key)

            with patch.object(recorder, 'record', write), patch.object(detector, 'observe', analyze), \
                    patch.object(win, 'pressed', stop), patch.object(win, 'check', focus), \
                    patch.object(source, 'poll', receive), patch.object(win, 'tap', issue):
                return run(source, detector, recorder, win, **kw)

        with patch.object(live, 'FakeClock', lambda: clock), patch.object(app.Walk, 'frame', timed_frame), \
                patch.object(app, 'run_auto', exercise):
            result = collector.execute(mode, count)
        self.assertGreaterEqual(len(records), target if fault == 'write' else target+1)
        return result[:4], records, taps, checks

    def test_return_then_next_song_with_slow_duplicate(self):
        result, records, taps, _ = self.drive('all', 2, 3, duplicate=True)
        self.assertEqual(records[3][1], 'duplicate')
        expected = ['RIGHT']*3 + ['LEFT']*3 + ['DOWN'] + ['RIGHT']*2
        self.assertEqual(result, (6, 1, expected, 'count_limit'))
        self.assertGreater(taps[3][0], records[3][0])

    def test_later_down_save_and_folder(self):
        result, records, taps, _ = self.drive('down', 3, 1)
        self.assertEqual(result, (2, 0, ['DOWN', 'DOWN'], 'folder_boundary'))
        self.assertGreater(taps[1][0], records[1][0])

    def test_bounded_lookahead_keeps_order_and_waits_for_fresh_input(self):
        result, records, taps, checks = self.drive('down', 2, 0, cost=.19)
        self.assertEqual(result, (2, 0, ['DOWN'], 'count_limit'))
        self.assertGreaterEqual(len(checks), 4)
        self.assertGreater(taps[0][0], records[0][0])
        self.assertGreaterEqual(taps[0][0], checks[3])

    def test_no_second_arrow_on_failed_save_or_bad_lookahead(self):
        for fault in ('write', 'conflict', 'generation', 'regression', 'stale', 'stop', 'focus'):
            with self.subTest(fault=fault):
                result, _, _, _ = self.drive('all', 1, 1, cost=.19, fault=fault)
                self.assertEqual(result[:3], (1 if fault == 'write' else 2, 0, ['RIGHT']), result)
                self.assertNotEqual(result[3], 'count_limit')
                if fault in ('stop', 'focus'):
                    self.assertEqual(result[3], 'F9 stop' if fault == 'stop' else 'focus lost')
