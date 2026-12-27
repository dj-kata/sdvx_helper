"""Generated glowing panels, with a writer faster than recognition."""
from dataclasses import replace
from threading import Event, get_ident
import unittest
from unittest.mock import patch

from tests import test_select_collection_continuous_driver as live
from tests.test_select_collection_occlusion import relief
from tools import select_collection as app
from tools import select_collection_capture as cap
from tools.select_collection_route import Halt


class FastWrite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.ContinuousCollector.setUpClass()

    def drive(self, *, lag=.03, fault=None, cost=.20):
        clock = live.FakeClock()
        owner = get_ident()
        committed = Event()
        working = Event()
        frame, auto, measure = app.Walk.frame, app.run_auto, cap.analyze_images
        polls, charges = [], []
        state = 'settling'

        def step(walk, ob, **kwargs):
            nonlocal state
            save = kwargs['save']

            def write(current):
                nonlocal state
                if state == 'settling':
                    state = 'saving'
                    clock.sleep(.16)
                return save(current)

            frame(walk, ob, **dict(kwargs, save=write))
            if state == 'written':
                # Meet the worker's independent completion time only after
                # the real record call and its trailing poll have returned.
                clock.sleep(max(0, cost-.115))
                state = 'verifying'

        def exercise(source, detector, recorder, win, **kwargs):
            poll, record = source.poll, recorder.record
            pressed, check = win.pressed, win.check

            def receive():
                self.assertEqual(get_ident(), owner)
                sample = poll()
                if source.song:
                    return sample
                if state == 'saving':
                    clock.sleep(lag)
                if state in ('written', 'verifying'):
                    polls.append(sample.at)
                if state == 'written':
                    if fault == 'song':
                        return replace(sample, image=live.frame(1, 0))
                    if fault == 'generation':
                        return replace(sample, generation=91)
                    if fault == 'disconnect':
                        return None
                damaged = state == 'written' and fault == 'cover'
                panel = relief(clock.now < .70, (1, 0, 3, 3, (186,)*3) if damaged else None)
                sample.image.paste(panel, cap.BOXES['levels'])
                return sample

            def recognize(*args, **kw):
                if get_ident() != owner:
                    working.set()
                    self.assertTrue(committed.wait(15))
                elif state in ('written', 'verifying') and not win.taps:
                    # Charge every actual full measurement, including an
                    # incremental check that falls back to normal recognition.
                    charges.append(clock.now)
                    clock.sleep(cost)
                return measure(*args, **kw)

            def store(ob, **kw):
                nonlocal state
                self.assertEqual(get_ident(), owner)
                if state != 'saving':
                    return record(ob, **kw)
                try:
                    self.assertTrue(working.wait(15))
                    if fault == 'storage':
                        raise Halt('storage failed')
                    result = record(ob, **kw)
                    clock.sleep(.115)
                    state = 'written'
                    return result
                finally:
                    committed.set()

            def stop(key):
                return (fault == 'stop' and state == 'verifying' and key == win.F9) or pressed(key)

            def focus():
                if state == 'verifying' and fault == 'focus':
                    raise Halt('focus lost')
                check()

            with patch.object(source, 'poll', receive), patch.object(recorder, 'record', store), \
                    patch.object(cap, 'analyze_images', recognize), patch.object(win, 'pressed', stop), \
                    patch.object(win, 'check', focus):
                return auto(source, detector, recorder, win, **kwargs)

        with patch.object(live, 'FakeClock', lambda: clock), patch.object(app.Walk, 'frame', step), \
                patch.object(app, 'run_auto', exercise):
            result = live.ContinuousCollector().execute('down', 2)
        self.assertTrue(working.is_set())
        return result[:4], polls, charges

    def test_changed_panel_full_cost_and_no_input_from_queue(self):
        for lag in (.03, 0):
            with self.subTest(lag=lag):
                result, polls, charges = self.drive(lag=lag)
                self.assertEqual(result, (2, 0, ['DOWN'], 'count_limit'))
                self.assertGreaterEqual(len(charges), 4)
                self.assertTrue(all(0 < b-a <= .35 for a, b in zip(polls, polls[1:])))
                self.assertGreater(polls[1], charges[0])

    def test_incomplete_or_contradictory_checks_cannot_send(self):
        for fault in ('cover', 'song', 'generation', 'disconnect', 'storage', 'stop', 'focus', 'overload'):
            with self.subTest(fault=fault):
                result, polls, _ = self.drive(fault=fault, cost=.26 if fault == 'overload' else .20)
                self.assertEqual(result[:3], (0 if fault == 'storage' else 1, 0, []), result)
                if fault == 'overload':
                    self.assertGreater(polls[1]-polls[0], .35)
                if fault == 'cover':
                    self.assertIn('digit image changed', result[3])
