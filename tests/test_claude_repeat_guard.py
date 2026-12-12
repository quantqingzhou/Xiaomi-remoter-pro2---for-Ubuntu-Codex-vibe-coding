# SPDX-License-Identifier: GPL-3.0-only
"""Claude 原生长按在按下前暂停系统按键重复，并在任意退出路径恢复原设置。"""
import support
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from evdev import ecodes as E
from claude_repeat_guard import lease

path = Path(os.environ.get('KEY_RELAY_PATH', str(Path(__file__).resolve().parents[1] / 'src/codex-ptt-key.py')))
spec = importlib.util.spec_from_file_location('claude_guard_relay', path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class RelayGuardTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.context = 'claude'
        self.pressed = True
        self.now = 0.0
        events = self.events
        class Keyboard:
            def write(_, kind, code, value): events.append((code, value))
            def syn(_): pass
        class Guard:
            def acquire(_): events.append('suspend')
            def release(_): events.append('restore')
        self.relay = m.KeyRelay(Keyboard(), lambda: self.context,
                               lambda: self.pressed, lambda: self.now,
                               repeat_guard=Guard(), playback_safe=lambda: True)

    def test_native_chord_is_held_with_repeat_disabled_before_press(self):
        self.relay.apply('start', 0)
        self.relay.apply('start', 1)
        self.now = 10.0
        self.assertIsNone(self.relay.watchdog())
        self.pressed = False
        self.relay.apply('stop', 2)
        self.assertEqual(self.events, ['suspend', (E.KEY_LEFTCTRL, 1), (E.KEY_D, 1),
                                      (E.KEY_D, 0), (E.KEY_LEFTCTRL, 0), 'restore'])

    def test_focus_change_releases_chord_before_restoring(self):
        self.relay.apply('start', 0)
        self.context = 'codex'
        self.relay.watchdog()
        self.assertEqual(self.events[-3:], [(E.KEY_D, 0), (E.KEY_LEFTCTRL, 0), 'restore'])
        self.assertTrue(self.relay.wait_for_release)

    def test_disconnection_restores_repeat(self):
        self.relay.apply('start', 0)
        self.pressed = None
        self.relay.watchdog()
        self.now = 2.0
        self.relay.watchdog()
        self.assertEqual(self.events[-1], 'restore')

    def test_press_error_restores_repeat(self):
        with patch.object(self.relay, '_press_voice', side_effect=OSError('device gone')):
            with self.assertRaises(OSError):
                self.relay.apply('start', 0)
        self.assertEqual(self.events, ['suspend', 'restore'])
        self.assertFalse(self.relay.held)

    def test_other_apps_do_not_suspend_repeat(self):
        self.context = 'codex'
        self.relay.apply('start', 0)
        self.assertNotIn('suspend', self.events)

    def test_quick_release_during_guard_start_does_not_start_native_toggle(self):
        def acquire():
            self.events.append('suspend')
            self.pressed = False
        with patch.object(self.relay.repeat_guard, 'acquire', side_effect=acquire):
            self.relay.apply('start', 0)
        self.assertEqual(self.events, ['suspend', 'restore'])
        self.assertFalse(self.relay.held)

    def test_focus_change_during_guard_start_never_sends_ctrl_d_elsewhere(self):
        def acquire():
            self.events.append('suspend')
            self.context = 'codex'
        with patch.object(self.relay.repeat_guard, 'acquire', side_effect=acquire):
            self.relay.apply('start', 0)
        self.assertEqual(self.events, ['suspend', 'restore'])


class FakeGioSettings:
    def __init__(self, value, override):
        self.value, self.override = value, override
    def get_user_value(self, key): return self.override
    def get_boolean(self, key): return self.value
    def set_boolean(self, key, value): self.value = self.override = value; return True
    def set_value(self, key, value): self.value = self.override = value
    def reset(self, key): self.value, self.override = True, None


class LeaseTests(unittest.TestCase):
    def run_lease(self, settings, announce=lambda: None):
        read, write = os.pipe()
        os.close(write)
        try:
            with patch('gi.repository.Gio.Settings.sync'):
                lease(settings, read, announce=announce, settle=0)
        finally:
            os.close(read)

    def test_parent_exit_restores_default_without_creating_override(self):
        s = FakeGioSettings(True, None)
        self.run_lease(s, lambda: self.assertFalse(s.value))
        self.assertTrue(s.value)
        self.assertIsNone(s.override)

    def test_original_disabled_setting_is_preserved(self):
        s = FakeGioSettings(False, False)
        self.run_lease(s)
        self.assertFalse(s.value)
        self.assertIs(s.override, False)

    def test_error_after_suspend_restores_explicit_enabled_setting(self):
        s = FakeGioSettings(True, True)
        def fail(): raise OSError('closed parent pipe')
        with self.assertRaises(OSError):
            self.run_lease(s, fail)
        self.assertTrue(s.value)
        self.assertIs(s.override, True)


if __name__ == '__main__':
    unittest.main()
