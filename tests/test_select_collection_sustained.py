"""Costly full recognition, measured catch-up work and real sample ordering."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tools import select_collection as app
from tools import select_collection_capture as cap


class SustainedChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()

    def run_loaded(self, mode, index, *, fault=None, incremental=.025, duplicate=False):
        clock = live.FakeClock()
        auto, frame = app.run_auto, app.Walk.frame
        writes, checks, issued, polls = [], [], [], []

        def on_frame(walk, ob, **kw):
            save = kw['save']

            def store(current):
                if len(writes) == index:
                    clock.sleep(.16)
                return save(current)
            return frame(walk, ob, **dict(kw, save=store))

        def drive(source, detector, recorder, keys, **kw):
            poll, tap, record = source.poll, keys.tap, recorder.record
            full, quick = detector.observe, detector.observe_checkpoint

            def busy():
                return len(writes) == index+1 and len(issued) == index

            def commit(ob, **options):
                if duplicate and len(writes) == index:
                    seed = app.Recorder(recorder.catalog, mode, recorder.method, log=lambda _: None)
                    self.assertEqual(seed.record(ob, **options)[0], 'saved')
                result = record(ob, **options)
                if len(writes) == index:
                    clock.sleep(.22)
                writes.append(result[0])
                return result

            def receive():
                if not busy():
                    return poll()
                clock.sleep(.01)
                sample = poll()
                polls.append(sample.at)
                if len(polls) == 3:
                    if fault == 'gap':
                        return None
                    if fault == 'generation':
                        return replace(sample, generation=99)
                    if fault == 'rewind':
                        return replace(sample, at=polls[-2]-.005)
                    if fault == 'text':
                        im = live.picture(0, source.slot, 40, different_artist=True)
                        return replace(sample, image=live.neighbor(im, live.picture(1, 0, 0), 174))
                return sample

            def analyze(image):
                if busy():
                    checks.append('full')
                    clock.sleep(.18)
                return full(image)

            def catch_up(image, reference):
                checks.append('incremental')
                clock.sleep(incremental)
                return quick(image, reference)

            def issue(key):
                issued.append(clock.now)
                tap(key)

            with patch.object(source, 'poll', receive), patch.object(recorder, 'record', commit), \
                    patch.object(detector, 'observe', analyze), patch.object(keys, 'tap', issue), \
                    patch.object(detector, 'observe_checkpoint', catch_up):
                return auto(source, detector, recorder, keys, **kw)

        with patch.object(live, 'FakeClock', lambda: clock), patch.object(app, 'run_auto', drive), \
                patch.object(app.Walk, 'frame', on_frame):
            result = live.ContinuousCollector().execute(mode, 2)
        self.assertGreaterEqual(len(polls), 3, result[:4])
        self.assertEqual(writes[index], 'duplicate' if duplicate else 'saved')
        return result[:4], polls, checks

    def test_continued_work_through_both_final_checks(self):
        result, polls, checks = self.run_loaded('down', 0)
        self.assertEqual(result, (2, 0, ['DOWN'], 'count_limit'))
        self.assertEqual(checks, ['full']*3 + ['incremental'] + ['full']*3)
        self.assertLessEqual(max(b-a for a, b in zip(polls, polls[1:])), .35)

    def test_slow_duplicate_before_return(self):
        result, _, checks = self.run_loaded('all', 3, duplicate=True)
        expected = ['RIGHT']*3 + ['LEFT']*3 + ['DOWN'] + ['RIGHT']*2
        self.assertEqual(result, (6, 1, expected, 'count_limit'))
        self.assertEqual(checks.count('incremental'), 1)

    def test_catch_up_cannot_hide_an_anomaly_or_outlast_budget(self):
        for fault in ('text', 'gap', 'generation', 'rewind', 'overload'):
            with self.subTest(fault=fault):
                result, polls, _ = self.run_loaded('down', 0, fault=fault,
                                                   incremental=.18 if fault == 'overload' else .025)
                self.assertEqual(result[:3], (1, 0, []), result)
                self.assertNotIn(result[3], ('F9 stop', 'count_limit'))
                if fault == 'overload':
                    self.assertGreater(polls[-1]-polls[-2], .35)

    def test_only_exact_panels_can_reuse_measurements(self):
        detector = live.ContinuousCollector.detector
        original = detector.observe(live.picture(0, 0, 0))
        changed = live.picture(0, 0, 24)
        with patch.object(cap, 'analyze_images', wraps=cap.analyze_images) as measure:
            current = detector.observe_checkpoint(changed, original)
            self.assertEqual(current.kind, 'song')
            self.assertNotEqual(current.sig.exact_key, original.sig.exact_key)
            measure.assert_not_called()
            for name in ('difficulty', 'levels'):
                altered = changed.copy()
                point = cap.BOXES[name][:2]
                altered.putpixel(point, tuple(255-v for v in altered.getpixel(point)))
                detector.observe_checkpoint(altered, original)
            self.assertEqual(measure.call_count, 2)
