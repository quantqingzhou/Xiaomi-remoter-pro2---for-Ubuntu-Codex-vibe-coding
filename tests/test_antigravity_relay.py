# SPDX-License-Identifier: GPL-3.0-only
"""Antigravity 将原生 Ctrl+M 开关转为按住说话（松开即停），并提供专用发送与退格。"""
import support
import importlib.util
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from evdev import ecodes as E
from keymap_config import MappingStore
from mapping_keyboard import MappingKeyboard
from mouse_navigation import MouseNavigation
from remote_config import Settings

path = Path(os.environ.get('KEY_RELAY_PATH', str(Path(__file__).resolve().parents[1] / 'src/codex-ptt-key.py')))
spec = importlib.util.spec_from_file_location('antigravity_key_relay', path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

WINDOW = 'antigravity:0x2c00004'
TOGGLE_TAP = [(E.KEY_LEFTCTRL, 1), (E.KEY_M, 1), (E.KEY_M, 0), (E.KEY_LEFTCTRL, 0)]


class Keyboard:
    def __init__(self):
        self.events = []
        self.fail = None
    def write(self, kind, code, value):
        if (code, value) == self.fail:
            raise OSError('模拟设备写入失败')
        self.events.append((code, value))
    def syn(self):
        pass
    def close(self):
        pass


class AntigravityRelayTests(unittest.TestCase):
    def setUp(self):
        self.keyboard = Keyboard()
        self.context = WINDOW
        self.pressed = True
        self.now = 100.0
        self.relay = m.KeyRelay(self.keyboard, lambda: self.context, lambda: self.pressed,
                               clock=lambda: self.now, playback_safe=lambda: False,
                               editing_focus=lambda: 'antigravity')

    def test_press_starts_toggle_and_release_stops_toggle_without_duplicate_start(self):
        self.assertIn('Ctrl+M', self.relay.apply('start', 1))
        self.relay.apply('start', 2)
        self.assertEqual(self.keyboard.events, TOGGLE_TAP)
        self.now += 4.0
        self.assertIsNone(self.relay.watchdog())
        self.assertIn('仍按住', self.relay.apply('stop', 3))
        self.assertEqual(self.keyboard.events, TOGGLE_TAP)
        self.pressed = False
        self.relay.apply('stop', 4)
        self.relay.apply('stop', 5)
        self.assertEqual(self.keyboard.events, TOGGLE_TAP + TOGGLE_TAP)
        self.assertFalse(self.relay.held)

    def test_confirm_is_enter_and_blocked_while_recording(self):
        self.relay.apply('start', 1)
        self.relay.apply('send', 2)
        self.assertNotIn((E.KEY_ENTER, 1), self.keyboard.events)
        self.pressed = False
        self.relay.apply('stop', 3)
        self.relay.mappings = SimpleNamespace(refresh=lambda: None,
            codes=lambda *args: (_ for _ in ()).throw(AssertionError('不能借用其他软件的确认映射')))
        self.relay.apply('send', 4)
        self.assertEqual(self.keyboard.events[-2:], [(E.KEY_ENTER, 1), (E.KEY_ENTER, 0)])

    def test_focus_change_does_not_inject_ctrl_m_into_other_window(self):
        self.relay.apply('start', 1)
        self.context = 'codex'
        self.relay.watchdog()
        self.assertEqual(self.keyboard.events, TOGGLE_TAP)
        self.assertTrue(self.relay.wait_for_release)

    def test_disconnect_while_focused_stops_recording(self):
        self.relay.apply('start', 1)
        self.pressed = None
        self.relay.watchdog()
        self.now += m.RELEASE_GRACE_SECONDS + 0.1
        self.relay.watchdog()
        self.assertFalse(self.relay.held)
        self.assertEqual(self.keyboard.events, TOGGLE_TAP + TOGGLE_TAP)

    def test_backspace_works_in_normal_and_mouse_mode_without_overwriting_other(self):
        with tempfile.TemporaryDirectory() as folder:
            store = MappingStore(Path(folder) / 'keymap.json')
            store.refresh()
            store.data['profiles']['other']['back'] = 'Ctrl+Z'
            self.assertEqual(store.codes('back', 'antigravity', E.KEY_BACK), (E.KEY_BACKSPACE,))
            self.assertEqual(store.codes('back', 'other', E.KEY_BACK), (E.KEY_LEFTCTRL, E.KEY_Z))
            self.assertEqual(MappingKeyboard.context(SimpleNamespace(focus=lambda: 'antigravity')), 'antigravity')
            nav = MouseNavigation(store, lambda _: None, lambda: None,
                                  mouse_factory=lambda: SimpleNamespace(write=lambda *_: None, syn=lambda: None, close=lambda: None),
                                  indicator=SimpleNamespace(update=lambda *_: True, close=lambda: None),
                                  log=lambda _: None)
            nav.active = True
            self.assertFalse(nav.handle(SimpleNamespace(type=E.EV_KEY, code=E.KEY_BACK, value=1), 'antigravity'))


class AntigravityConfigurationTests(unittest.TestCase):
    def test_optional_and_normalized_but_distinct_from_other_apps(self):
        data = {'remote_address': 'aa:bb:cc:dd:ee:ff'}
        self.assertEqual(Settings.from_dict(data).antigravity_wm_classes, ())
        cfg = Settings.from_dict({**data, 'antigravity_wm_classes': [' Antigravity ']})
        self.assertEqual(cfg.to_dict()['antigravity_wm_classes'], ['antigravity'])
        for value in ('Antigravity', [None], [''], ['chatgpt']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings.from_dict({**data, 'antigravity_wm_classes': value})
        with self.assertRaises(ValueError):
            Settings.from_dict({**data, 'claude_wm_classes': ['ag'], 'antigravity_wm_classes': ['AG']})

    def test_focus_exact_match_and_sensitive_field_blocked(self):
        config = SimpleNamespace(codex_wm_classes=('chatgpt',), wechat_wm_classes=(),
                                 claude_wm_classes=('com.anthropic.claude',),
                                 antigravity_wm_classes=('antigravity',),
                                 general_vinput=False)
        with patch.object(m, 'load_config', return_value=config):
            with patch.object(m.subprocess, 'check_output', side_effect=[
                    '_NET_ACTIVE_WINDOW(WINDOW): window id # 0x2c00004',
                    'WM_CLASS(STRING) = "antigravity", "Antigravity"\n_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_NORMAL']), \
                    patch.object(m, 'focused_input_context', return_value=None):
                self.assertEqual(m.focused_window_context(), WINDOW)
            with patch.object(m.subprocess, 'check_output', side_effect=[
                    '_NET_ACTIVE_WINDOW(WINDOW): window id # 0x2c00004',
                    'WM_CLASS(STRING) = "antigravity", "Antigravity"\n_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_NORMAL']), \
                    patch.object(m, 'focused_input_context', return_value='blocked'):
                self.assertIsNone(m.focused_window_context())
            with patch.object(m.subprocess, 'check_output', side_effect=[
                    '_NET_ACTIVE_WINDOW(WINDOW): window id # 0x2c00004',
                    'WM_CLASS(STRING) = "antigravity", "Antigravity"\n_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_MENU']), \
                    patch.object(m, 'focused_input_context', return_value=None):
                self.assertIsNone(m.focused_window_context())


if __name__ == '__main__':
    unittest.main()
