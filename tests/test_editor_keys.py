# SPDX-License-Identifier: GPL-3.0-only
"""用模拟设备验证完整按键序列、模式切换与焦点变化。"""
import support
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from remote_config import Settings
from types import SimpleNamespace
from evdev import ecodes as E
import keymap_config as C
from mapping_keyboard import MappingKeyboard
from mouse_navigation import MouseNavigation
from test_key_relay import m, Keyboard

FIELD = 'vinput:ic:' + 'a' * 32
OTHER_FIELD = 'vinput:ic:' + 'b' * 32


class Indicator:
    def update(self, *args): return True
    def close(self): pass


class Device(Keyboard):
    def write_event(self, event): self.write(event.type, event.code, event.value)
    def close(self): pass


class EditingTests(unittest.TestCase):
    def setUp(self):
        config_patch = patch.object(m, 'load_config', return_value=Settings(
            'aa:bb:cc:dd:ee:ff', wechat_wm_classes=('wechat', 'weixin'),
            claude_wm_classes=('com.anthropic.claude',), general_vinput=True))
        config_patch.start(); self.addCleanup(config_patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = C.MappingStore(Path(self.tmp.name) / 'keys.json')
        self.store.data['extra_buttons'] = {'menu': E.KEY_MENU, 'home': E.KEY_HOMEPAGE}
        self.store.data['navigation'] = {'enabled': True}
        self.store.refresh = lambda: 1
        self.context = FIELD
        self.keyboard = Device()
        self.mouse = Device()
        self.now = 0.0
        self.router = MappingKeyboard(
            self.keyboard, lambda: self.context, self.store, monitor=False,
            navigation_factory=lambda mappings, tap, release, **kw: MouseNavigation(
                mappings, tap, release, mouse_factory=lambda: self.mouse,
                indicator=Indicator(), clock=lambda: self.now, log=lambda _: None))
        self.addCleanup(self.router.close)

    def event(self, code, value):
        event = SimpleNamespace(type=E.EV_KEY, code=code, value=value)
        if not self.router.intercept(event): self.router.write_event(event)

    def test_edit_defaults_and_non_editor_defaults(self):
        self.assertEqual(self.store.codes('back', FIELD, E.KEY_BACK), (E.KEY_BACKSPACE,))
        self.assertEqual(self.store.codes('confirm', FIELD), (E.KEY_ENTER,))
        self.assertEqual(self.store.codes('menu', FIELD, E.KEY_MENU), (E.KEY_LEFTSHIFT, E.KEY_F10))
        self.assertEqual(self.store.codes('back', 'other', E.KEY_BACK), (E.KEY_BACK,))
        self.assertEqual(self.store.codes('confirm', 'vinput:0x1234'), ())

    def test_user_overrides_still_take_priority(self):
        self.store.data['profiles']['other']['back'] = 'disabled'
        self.assertEqual(self.store.codes('back', FIELD, E.KEY_BACK), ())
        self.store.data['profiles']['other']['menu'] = 'Ctrl+Z'
        self.assertEqual(self.store.codes('menu', FIELD), (E.KEY_LEFTCTRL, E.KEY_Z))

    def test_normal_backspace_preserves_repeat_and_release(self):
        for value in [1, 2, 2, 0]: self.event(E.KEY_BACK, value)
        self.assertEqual(self.keyboard.events, [(E.KEY_BACKSPACE, value) for value in [1, 2, 2, 0]])

    def test_field_change_stops_held_backspace(self):
        self.event(E.KEY_BACK, 1)
        self.context = OTHER_FIELD
        self.router.check_focus()
        self.event(E.KEY_BACK, 2)
        self.event(E.KEY_BACK, 0)
        self.assertEqual(self.keyboard.events, [(E.KEY_BACKSPACE, 1), (E.KEY_BACKSPACE, 0)])

    def test_normal_menu_emits_one_context_menu_chord(self):
        for value in [1, 2, 0]: self.event(E.KEY_MENU, value)
        self.assertEqual(self.keyboard.events, [(E.KEY_LEFTSHIFT, 1), (E.KEY_F10, 1), (E.KEY_F10, 0), (E.KEY_LEFTSHIFT, 0)])

    def test_confirm_in_editor_uses_enter_and_is_blocked_while_dictating(self):
        relay = m.KeyRelay(self.keyboard, lambda: FIELD, lambda: True, mappings=self.store)
        relay.apply('send', 0)
        self.assertEqual(self.keyboard.events, [(E.KEY_ENTER, 1), (E.KEY_ENTER, 0)])
        relay.apply('start', 1)
        before = list(self.keyboard.events)
        relay.apply('send', 2)
        self.assertEqual(self.keyboard.events, before)
        relay.release()

    def test_confirm_uses_editor_focus_while_voice_keeps_stable_window(self):
        relay = m.KeyRelay(self.keyboard, lambda: 'vinput:0x4600004', lambda: False,
                           mappings=self.store, editing_focus=lambda: FIELD)
        relay.apply('send', 0)
        self.assertEqual(self.keyboard.events, [(E.KEY_ENTER, 1), (E.KEY_ENTER, 0)])

    def test_mouse_menu_is_right_click_and_backspace_remains_editable(self):
        self.router.navigation._toggle(FIELD)
        self.event(E.KEY_MENU, 1)
        self.event(E.KEY_MENU, 0)
        self.assertEqual(self.mouse.events, [(E.BTN_RIGHT, 1), (E.BTN_RIGHT, 0)])
        self.event(E.KEY_BACK, 1)
        self.event(E.KEY_BACK, 2)
        self.event(E.KEY_BACK, 0)
        self.assertEqual(self.keyboard.events, [(E.KEY_BACKSPACE, 1), (E.KEY_BACKSPACE, 2), (E.KEY_BACKSPACE, 0)])

    def test_mouse_confirm_stays_left_click_not_enter(self):
        self.router.navigation._toggle(FIELD)
        self.event(E.KEY_ENTER, 1)
        self.event(E.KEY_ENTER, 0)
        self.assertEqual(self.mouse.events, [(E.BTN_LEFT, 1), (E.BTN_LEFT, 0)])
        self.assertEqual(self.keyboard.events, [])

    def test_mouse_long_confirm_is_one_right_click(self):
        self.router.navigation._toggle(FIELD)
        self.event(E.KEY_ENTER, 1)
        self.now = .7
        self.event(E.KEY_ENTER, 0)
        self.assertEqual(self.mouse.events, [(E.BTN_RIGHT, 1), (E.BTN_RIGHT, 0)])

    def test_mouse_back_outside_field_stays_escape(self):
        self.context = 'other'
        self.router.navigation._toggle('other')
        self.event(E.KEY_BACK, 1)
        self.event(E.KEY_BACK, 0)
        self.assertEqual(self.keyboard.events, [(E.KEY_ESC, 1), (E.KEY_ESC, 0)])

    def test_voice_route_does_not_change_when_obsidian_creates_input_context(self):
        field = [None]
        with patch.object(m, 'x11_window_context', return_value='vinput:0x4600004'), patch.object(m, 'focused_input_context', side_effect=lambda *_: field[0]):
            relay = m.KeyRelay(self.keyboard, m.focused_window_context, lambda: True)
            relay.apply('start', 0)
            field[0] = FIELD
            self.assertEqual(m.focused_editing_context(), FIELD)
            self.assertIsNone(relay.watchdog())
            self.assertTrue(relay.held)
            relay.release()
            self.assertEqual(self.keyboard.events, [(E.KEY_RIGHTALT, 1), (E.KEY_RIGHTALT, 0)])

    def test_actual_window_switch_still_stops_voice(self):
        window = ['vinput:0x1000']
        with patch.object(m, 'x11_window_context', side_effect=lambda: window[0]), patch.object(m, 'focused_input_context', return_value=FIELD):
            relay = m.KeyRelay(self.keyboard, m.focused_window_context, lambda: True)
            relay.apply('start', 0)
            window[0] = 'vinput:0x2000'
            relay.watchdog()
            self.assertFalse(relay.held)
            self.assertTrue(relay.wait_for_release)


if __name__ == '__main__': unittest.main()
