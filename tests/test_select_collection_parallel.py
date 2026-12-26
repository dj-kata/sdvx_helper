"""Independent capture/storage and recognition timelines for tracked writes."""
from dataclasses import replace
import json
from threading import Barrier, get_ident
import unittest
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tools import select_collection as app
from tools.select_collection_route import Halt


class ParallelSave(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()

    def drive(self, fault=None, *, mode='down', index=0, duplicate=False, sustained=False):
        main = get_ident()
        clock, cpu = live.FakeClock(), live.FakeClock()
        together = Barrier(2, timeout=15)
        auto, frame = app.run_auto, app.Walk.frame
        steps, writes, finished = [], [], []

        def now():
            return clock() if get_ident() == main else cpu()

        def on_frame(walk, ob, **kw):
            save = kw['save']

            def store(current):
                if len(writes) == index:
                    clock.sleep(.17)
                    steps.append('before')
                return save(current)
            return frame(walk, ob, **dict(kw, save=store))

        def drive_auto(source, detector, recorder, keys, **options):
            poll, observe, record = source.poll, detector.observe, recorder.record
            pressed, check, tap = keys.pressed, keys.check, keys.tap

            def receive():
                self.assertEqual(get_ident(), main)
                sample = poll()
                if steps == ['before']:
                    clock.sleep(.065)
                    cpu.now = clock.now
                    steps.append('write')
                    if fault == 'song':
                        return replace(sample, image=live.frame(1, 0))
                elif steps == ['before', 'write', 'after']:
                    steps.append('end')
                    clock.sleep(.36 if fault == 'expired' else .02)
                    if fault == 'unconfirmed':
                        return replace(sample, sender_new=False)
                return sample

            def analyze(image):
                if get_ident() == main:
                    if sustained and 'end' in steps and len(keys.taps) == index:
                        clock.sleep(.185)
                    return observe(image)
                # Neither side can finish before the other actually enters.
                together.wait()
                cpu.sleep(.145)
                try:
                    return observe(image)
                finally:
                    finished.append(cpu.now)

            def store(ob, **kw):
                self.assertEqual(get_ident(), main)
                if len(writes) == index:
                    together.wait()
                    clock.sleep(.31 if fault == 'gap' else .28)
                    if fault == 'write':
                        raise Halt('storage failure')
                    if duplicate:
                        seed = app.Recorder(recorder.catalog, mode, recorder.method, log=lambda _: None)
                        self.assertEqual(seed.record(ob, **kw)[0], 'saved')
                    steps.append('after')
                result = record(ob, **kw)
                writes.append(result[0])
                return result

            def stop(key):
                self.assertEqual(get_ident(), main)
                return (fault == 'stop' and key == keys.F9 and bool(writes)) or pressed(key)

            def focus():
                self.assertEqual(get_ident(), main)
                if fault == 'focus' and writes:
                    raise Halt('focus lost')
                check()

            def issue(key):
                self.assertEqual(get_ident(), main)
                if len(writes) > index:
                    self.assertTrue(finished)
                    self.assertEqual(steps[-1], 'end')
                tap(key)

            with patch.object(source, 'poll', receive), patch.object(detector, 'observe', analyze), \
                    patch.object(recorder, 'record', store), patch.object(keys, 'tap', issue), \
                    patch.object(keys, 'check', focus), patch.object(keys, 'pressed', stop):
                return auto(source, detector, recorder, keys, **dict(options, clock=now))

        with patch.object(live, 'FakeClock', lambda: clock), patch.object(app.Walk, 'frame', on_frame), \
                patch.object(app, 'run_auto', drive_auto):
            result = live.ContinuousCollector().execute(mode, 2)
        self.assertEqual(len(finished), 1)
        rows = [json.loads(line.removeprefix('[START_TRACE] ')) for line in result[-1]
                if line.startswith('[START_TRACE] ')]
        return result[:4], [r for r in rows if r['stage'] == 'save_checkpoint']

    def test_admission_and_delivery_have_separate_clocks(self):
        result, rows = self.drive()
        self.assertEqual(result, (2, 0, ['DOWN'], 'count_limit'))
        self.assertEqual(len(rows), 2)
        first, second = rows
        self.assertEqual((first['age_ms'], first['processing_age_ms'], first['queue_wait_ms']), (65, 65, 0))
        self.assertEqual(second['interval_ms'], 345)
        self.assertLess(first['times']['selection_end'], second['acquired'])

    def test_single_new_title_step_after_return_cannot_send(self):
        # In this phase the next song's left title starts moving just
        # after its NOV save. One step cannot establish a moving track.
        result, _ = self.drive(mode='all', index=3, duplicate=True)
        keys = ['RIGHT']*3 + ['LEFT']*3 + ['DOWN']
        self.assertEqual(result, (4, 1, keys, 'initial reference moved after save; no arrow'))

    def test_sustained_checks_through_duplicate_and_return(self):
        result, _ = self.drive(mode='all', index=3, duplicate=True, sustained=True)
        keys = ['RIGHT']*3 + ['LEFT']*3 + ['DOWN'] + ['RIGHT']*2
        self.assertEqual(result, (6, 1, keys, 'count_limit'))

    def test_faults_never_allow_input_and_worker_is_joined(self):
        for fault in ('write', 'song', 'expired', 'unconfirmed', 'gap', 'stop', 'focus'):
            with self.subTest(fault=fault):
                result, rows = self.drive(fault)
                self.assertEqual(result[:3], (0 if fault == 'write' else 1, 0, []), result)
                expected = {'expired': 'stale_frame', 'unconfirmed': 'sender_unconfirmed',
                            'gap': 'acquisition_gap'}
                if fault in expected:
                    self.assertEqual(rows[-1]['reason_code'], expected[fault])
                if fault in ('stop', 'focus', 'write'):
                    self.assertEqual(result[3], {'stop': 'F9 stop', 'focus': 'focus lost',
                                                 'write': 'storage failure'}[fault])
