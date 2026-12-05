# SPDX-License-Identifier: GPL-3.0-only
"""可选扩展必须显式启用；旧配置、安装预览和应用专用保护保持有效。"""
import support
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from remote_config import Settings
import manage
from test_key_relay import m
import input_focus


class OptionalAppsTests(unittest.TestCase):
    def test_old_configs_keep_both_extensions_disabled(self):
        config=Settings.from_dict({'remote_address':'AA:BB:CC:DD:EE:FF'})
        self.assertFalse(config.general_vinput)
        self.assertFalse(config.slack_huddles)
        self.assertEqual(Settings.from_dict(config.to_dict()),config)

    def test_boolean_options_reject_truthy_strings_and_numbers(self):
        for key in ('general_vinput','slack_huddles'):
            for value in ('false',1,None,[]):
                with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                    Settings.from_dict({'remote_address':'AA:BB:CC:DD:EE:FF',key:value})

    def test_disabled_general_extension_does_not_read_fcitx(self):
        with patch.object(m,'load_config',return_value=Settings('aa:bb:cc:dd:ee:ff')), \
             patch.object(m,'x11_window_context',return_value=None), \
             patch.object(m,'focused_input_context') as query:
            self.assertIsNone(m.focused_window_context())
            self.assertIsNone(m.focused_editing_context())
            query.assert_not_called()

    def test_native_codex_obeys_configured_route(self):
        text='IC ['+'a'*32+'] program:chatgpt frontend:dbus cap:0 focus:1'
        self.assertEqual(input_focus.context_from_debug_info(text,{'chatgpt':'codex'}),'codex')
        self.assertEqual(input_focus.context_from_debug_info(text,{}),'vinput:ic:'+'a'*32)

    def test_preview_includes_modules_and_flags_without_touching_input_method(self):
        with tempfile.TemporaryDirectory() as temp:
            layout=manage.Layout(Path(temp)/'data',Path(temp)/'config',Path(temp)/'state')
            settings=Settings('aa:bb:cc:dd:ee:ff',general_vinput=True,slack_huddles=True)
            files,_=manage.build_plan(layout,settings)
            config=json.loads(files[layout.config/manage.NAME/'config.json'])
            self.assertTrue(config['general_vinput']);self.assertTrue(config['slack_huddles'])
            app=layout.data/manage.NAME
            self.assertIn(app/'input_focus.py',files);self.assertIn(app/'slack_audio.py',files)
            self.assertFalse(any('fcitx5' in str(path) for path in files))
            self.assertFalse(layout.data.exists())

    def test_cli_options_are_explicit_and_preview_only(self):
        with tempfile.TemporaryDirectory() as temp:
            layout=manage.Layout(Path(temp)/'data',Path(temp)/'config',Path(temp)/'state')
            args=['manage.py','install','--address','AA:BB:CC:DD:EE:FF','--general-vinput','--slack-huddles']
            output=io.StringIO()
            with patch.object(manage.sys,'argv',args),patch.object(manage.Layout,'for_user',return_value=layout), \
                 patch.object(manage,'is_protected',return_value=True),contextlib.redirect_stdout(output):
                self.assertEqual(manage.main(),0)
            self.assertIn('普通输入框扩展：启用',output.getvalue())
            self.assertIn('Slack 抱团适配：启用',output.getvalue())
            self.assertFalse(layout.config.exists())
