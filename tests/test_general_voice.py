# SPDX-License-Identifier: GPL-3.0-only
"""普通应用语音路由与焦点、松键回归；不发送真实输入。"""
import support
import unittest
from unittest.mock import patch
from remote_config import Settings
from test_key_relay import m, Keyboard

E = m.evdev.ecodes


class FocusTests(unittest.TestCase):
    def setUp(self):
        config_patch = patch.object(m, 'load_config', return_value=Settings(
            'aa:bb:cc:dd:ee:ff', wechat_wm_classes=('wechat', 'weixin'),
            claude_wm_classes=('com.anthropic.claude',), general_vinput=True))
        config_patch.start(); self.addCleanup(config_patch.stop)
        fallback = patch.object(m, 'focused_input_context', return_value=None)
        fallback.start()
        self.addCleanup(fallback.stop)

    def detect(self, classes, kind='NORMAL', window='0x120004'):
        props = f'WM_CLASS(STRING) = {classes}\n_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_{kind}\n'
        with patch.object(m.subprocess, 'check_output', side_effect=[
                '_NET_ACTIVE_WINDOW(WINDOW): window id # ' + window, props]):
            return m.focused_window_context()

    def test_obsidian_and_browser_use_separate_window_routes(self):
        self.assertEqual(self.detect('"obsidian", "obsidian"'), 'vinput:0x120004')
        self.assertEqual(self.detect('"chrome", "Google-chrome"', window='0x220004'), 'vinput:0x220004')

    def test_existing_routes_are_preserved(self):
        for classes, expected in [('"chatgpt", "Chatgpt"', 'codex'),
                                  ('"wechat", "WeChat"', 'wechat'),
                                  ('"com.anthropic.claude", "com.anthropic.Claude"', 'claude')]:
            with self.subTest(expected=expected):
                self.assertEqual(self.detect(classes), expected)

    def test_non_application_surfaces_are_not_voice_targets(self):
        for kind in ['DESKTOP', 'DOCK', 'NOTIFICATION', 'MENU', 'TOOLTIP', 'POPUP_MENU']:
            with self.subTest(kind=kind):
                self.assertIsNone(self.detect('"shell", "shell"', kind))

    def test_missing_class_is_not_a_target(self):
        self.assertIsNone(self.detect(''))

    def test_no_x11_focus_does_not_guess_a_native_window(self):
        with patch.object(m.subprocess, 'check_output', return_value='_NET_ACTIVE_WINDOW(WINDOW): window id # 0x0') as call:
            self.assertIsNone(m.focused_window_context())
            self.assertEqual(call.call_count, 1)

    def test_query_failure_does_not_inject(self):
        with patch.object(m.subprocess, 'check_output', side_effect=OSError('display unavailable')):
            self.assertIsNone(m.focused_window_context())


class GeneralVoiceTests(unittest.TestCase):
    def setUp(self):
        config_patch = patch.object(m, 'load_config', return_value=Settings(
            'aa:bb:cc:dd:ee:ff', wechat_wm_classes=('wechat', 'weixin'),
            claude_wm_classes=('com.anthropic.claude',), general_vinput=True))
        config_patch.start(); self.addCleanup(config_patch.stop)
        self.keyboard = Keyboard()
        self.context = 'vinput:0x120004'
        self.pressed = True
        self.now = 0.0
        self.relay = m.KeyRelay(self.keyboard, lambda: self.context,
                               lambda: self.pressed, lambda: self.now,
                               playback_safe=lambda: False)

    def start(self):
        self.relay.apply('start', 0)
        self.assertTrue(self.relay.held)

    def test_generic_hold_release_without_codex_protection(self):
        self.start()
        self.pressed = False
        self.relay.apply('stop', 1)
        self.assertEqual(self.keyboard.events, [(E.KEY_RIGHTALT, 1), (E.KEY_RIGHTALT, 0)])

    def test_switching_between_generic_windows_releases_and_requires_keyup(self):
        self.start()
        self.context = 'vinput:0x220004'
        self.relay.watchdog()
        self.assertFalse(self.relay.held)
        self.assertTrue(self.relay.wait_for_release)
        self.relay.apply('start', 1)
        self.assertFalse(self.relay.held)
        self.pressed = False
        self.relay.apply('stop', 2)
        self.pressed = True
        self.start()
        self.assertEqual(self.keyboard.events, [(E.KEY_RIGHTALT, 1), (E.KEY_RIGHTALT, 0), (E.KEY_RIGHTALT, 1)])

    def test_switching_to_codex_releases_alt(self):
        self.start()
        self.context = 'codex'
        self.relay.watchdog()
        self.assertEqual(self.keyboard.events, [(E.KEY_RIGHTALT, 1), (E.KEY_RIGHTALT, 0)])

    def test_disconnect_and_missing_stop_release(self):
        self.start()
        self.pressed = None
        self.relay.watchdog()
        self.now = 1.6
        self.relay.watchdog()
        self.assertFalse(self.relay.held)
        self.assertEqual(self.keyboard.events[-1], (E.KEY_RIGHTALT, 0))

    def test_generic_confirm_never_defaults_to_enter(self):
        self.relay.apply('send', 0)
        self.assertEqual(self.keyboard.events, [])
        mappings = m.MappingStore()
        self.assertEqual(mappings.codes('confirm', self.context), ())
        self.relay.mappings = mappings
        self.relay.apply('send', 1)
        self.assertEqual(self.keyboard.events, [])

    def test_overview_and_mouse_mode_block_voice(self):
        self.relay.overview_active = lambda: True
        self.relay.apply('start', 0)
        self.assertEqual(self.keyboard.events, [])
        self.relay.overview_active = lambda: False
        self.relay.navigation_active = lambda: True
        self.relay.apply('start', 1)
        self.assertEqual(self.keyboard.events, [])

    def test_generic_quick_tap_has_no_late_keydown(self):
        self.pressed = False
        self.relay.apply('start', 0)
        self.assertEqual(self.keyboard.events, [])

    def test_wechat_and_claude_shortcuts_are_unchanged(self):
        for context, codes in [('wechat', [E.KEY_RIGHTALT]), ('claude', [E.KEY_LEFTCTRL, E.KEY_D])]:
            with self.subTest(context=context):
                self.keyboard.events.clear()
                self.context = context
                self.pressed = True
                self.start()
                self.pressed = False
                self.relay.apply('stop', 1)
                self.assertEqual(self.keyboard.events, [(c, 1) for c in codes] + [(c, 0) for c in reversed(codes)])


if __name__ == '__main__':
    unittest.main()
