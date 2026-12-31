"""Entry-point-like simulation of a traversal; no Windows injection."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools.select_collection_route import Halt, Win


class WindowsKeyContract(unittest.TestCase):
    @staticmethod
    def fake():
        win = object.__new__(Win)
        win.target = (1, 2)
        win._image_path = "C:/game/sv6c.exe"
        win.foreground = Mock(return_value=win.target)
        win.process_path = Mock(return_value=win._image_path)
        win.pressed = lambda _: False
        win.Input = lambda: SimpleNamespace(data=SimpleNamespace(ki=SimpleNamespace()))
        win.c = SimpleNamespace(byref=lambda x: x, sizeof=lambda _: 40)
        win.u = Mock()
        win.u.SendInput.return_value = 1
        return win

    @patch("tools.select_collection_route.time.sleep")
    def test_paired_arrow_events(self, sleep):
        win = self.fake()
        for key, scan in (("DOWN", 80), ("LEFT", 75), ("RIGHT", 77)):
            win.u.reset_mock()
            win.tap(key)
            events = [c.args[1].data.ki for c in win.u.SendInput.call_args_list]
            self.assertEqual([(e.scan, e.flags) for e in events], [(scan, 9), (scan, 11)])
        self.assertEqual(sleep.call_count, 3)

    def test_focus_f9_modifier_and_executable_rechecked(self):
        for kind in ("focus", "f9", "modifier", "exe", "held_f8", "unsupported"):
            win = self.fake()
            if kind == "focus":
                win.foreground.return_value = (3, 4)
            elif kind == "f9":
                win.pressed = lambda k: k == win.F9
            elif kind == "modifier":
                win.pressed = lambda k: k == 0x11
            elif kind == "held_f8":
                win.pressed = lambda k: k == win.F8
            elif kind == "exe":
                win.process_path.return_value = "C:/other/sv6c.exe"
            with self.assertRaises(Halt):
                win.tap("ENTER" if kind == "unsupported" else "DOWN")
            win.u.SendInput.assert_not_called()

    def test_arm_requires_explicit_f8_and_correct_process(self):
        win = self.fake()
        win.disarm()
        with self.assertRaises(Halt):
            win.arm()
        win.pressed = lambda k: k == win.F8
        win.process_path.return_value = "C:/other.exe"
        with self.assertRaises(Halt):
            win.arm()
        win.process_path.return_value = "C:/game/sv6c.exe"
        win.arm()
        with self.assertRaises(Halt):
            win.tap("DOWN")
        win.u.SendInput.assert_not_called()

    def test_press_exception_still_releases(self):
        win = self.fake()
        win.u.SendInput.side_effect = [KeyboardInterrupt(), 1]
        with self.assertRaises(KeyboardInterrupt):
            win.tap("DOWN")
        self.assertEqual(win.u.SendInput.call_args_list[-1].args[1].data.ki.flags, 11)

    @patch("tools.select_collection_route.time.sleep", side_effect=KeyboardInterrupt)
    def test_hold_interrupted_still_releases(self, _sleep):
        win = self.fake()
        with self.assertRaises(KeyboardInterrupt):
            win.tap("LEFT")
        self.assertEqual([c.args[1].data.ki.flags for c in win.u.SendInput.call_args_list],
                         [9, 11])

    @patch("tools.select_collection_route.time.sleep")
    def test_release_failure_retries_release_only(self, _sleep):
        win = self.fake()
        win.u.SendInput.side_effect = [1, 0, 1]
        win.tap("RIGHT")
        self.assertEqual([c.args[1].data.ki.flags for c in win.u.SendInput.call_args_list],
                         [9, 11, 11])


if __name__ == "__main__":
    unittest.main()
