# SPDX-License-Identifier: GPL-3.0-only
"""原生输入框与 X11 窗口共用按住和松开生命周期。"""
import support
import unittest
from unittest.mock import patch
from remote_config import Settings
import input_focus
from test_key_relay import m, Keyboard

IC_A = '0123456789abcdef0123456789abcdef'
IC_B = 'fedcba9876543210fedcba9876543210'


def info(program='org.gnome.TextEditor', focus=1, caps='e001000032', ident=IC_A):
    return f'  IC [{ident}] program:{program} frontend:dbus cap:{caps} focus:{focus}\n'


class InputContextTests(unittest.TestCase):
    def setUp(self):
        config_patch = patch.object(m, 'load_config', return_value=Settings('aa:bb:cc:dd:ee:ff', general_vinput=True))
        config_patch.start(); self.addCleanup(config_patch.stop)

    def test_native_editor_and_wps_have_voice_routes(self):
        for program in ['org.gnome.TextEditor', 'gnome-text-editor', 'wps', 'wpsoffice', 'org.gnome.Terminal']:
            with self.subTest(program=program):
                self.assertEqual(input_focus.context_from_debug_info(info(program)), 'vinput:ic:' + IC_A)

    def test_special_apps_keep_their_shortcuts(self):
        for program, route in [('ChatGPT', 'codex'), ('claude-desktop', 'claude'), ('wechat', 'wechat')]:
            self.assertEqual(input_focus.context_from_debug_info(info(program), {program.lower(): route}), route)

    def test_only_focused_context_is_used(self):
        text = info('old-app', focus=0, ident=IC_B) + info()
        self.assertEqual(input_focus.context_from_debug_info(text), 'vinput:ic:' + IC_A)
        self.assertIsNone(input_focus.context_from_debug_info(info(focus=0)))

    def test_password_sensitive_and_disabled_fields_are_blocked(self):
        for flag in [1 << 3, 1 << 36, 1 << 40]:
            self.assertEqual(input_focus.context_from_debug_info(info(caps=f'{flag:x}')), 'blocked')

    def test_shell_and_ambiguous_focus_are_blocked(self):
        self.assertEqual(input_focus.context_from_debug_info(info('gnome-shell')), 'blocked')
        self.assertEqual(input_focus.context_from_debug_info(info() + info(ident=IC_B)), 'blocked')

    def test_empty_or_unrecognized_output_is_not_guessed(self):
        for text in ['', 'Input Context without group', info().replace('focus:1', 'active=yes')]:
            self.assertIsNone(input_focus.context_from_debug_info(text))

    def test_native_field_routes_when_x11_has_no_window(self):
        with patch.object(m, 'x11_window_context', return_value=None), patch.object(m, 'focused_input_context', return_value='vinput:ic:' + IC_A):
            self.assertEqual(m.focused_window_context(), 'vinput:ic:' + IC_A)

    def test_known_x11_apps_do_not_depend_on_fcitx(self):
        for context in ['codex', 'wechat', 'claude']:
            with patch.object(m, 'x11_window_context', return_value=context), patch.object(m, 'focused_input_context') as query:
                self.assertEqual(m.focused_window_context(), context)
                query.assert_not_called()

    def test_disabled_context_blocks_generic_window_fallback(self):
        with patch.object(m, 'x11_window_context', return_value='vinput:0x1234'), patch.object(m, 'focused_input_context', return_value='blocked'):
            self.assertIsNone(m.focused_window_context())

    def test_legacy_x11_route_survives_missing_fcitx_focus(self):
        with patch.object(m, 'x11_window_context', return_value='vinput:0x1234'), patch.object(m, 'focused_input_context', return_value=None):
            self.assertEqual(m.focused_window_context(), 'vinput:0x1234')

    def test_native_focus_change_releases_alt_and_waits_for_physical_release(self):
        keyboard = Keyboard()
        context = ['vinput:ic:' + IC_A]
        pressed = [True]
        relay = m.KeyRelay(keyboard, lambda: context[0], lambda: pressed[0])
        relay.apply('start', 0)
        self.assertTrue(relay.held)
        context[0] = 'vinput:ic:' + IC_B
        relay.watchdog()
        self.assertFalse(relay.held)
        self.assertTrue(relay.wait_for_release)
        self.assertEqual(keyboard.events, [(m.evdev.ecodes.KEY_RIGHTALT, 1), (m.evdev.ecodes.KEY_RIGHTALT, 0)])

    def test_native_field_does_not_enable_enter(self):
        keyboard = Keyboard()
        relay = m.KeyRelay(keyboard, lambda: 'vinput:ic:' + IC_A, lambda: False)
        relay.apply('send', 0)
        self.assertEqual(keyboard.events, [])


if __name__ == '__main__':
    unittest.main()
