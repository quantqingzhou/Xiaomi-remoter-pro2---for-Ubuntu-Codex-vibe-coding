# SPDX-License-Identifier: GPL-3.0-only
"""用模拟录音流验证 Slack 只收音的按住发言，不发送真实输入。"""
import support
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from evdev import InputEvent, ecodes as E
from key_detection import EventDevice
from slack_audio import slack_capture_from_outputs, SlackCapture
from test_key_relay import m, Keyboard


def capture(binary='slack', app='Slack', **extra):
    return {'properties':{'application.process.binary':binary,'application.name':app},**extra}


class CaptureTests(unittest.TestCase):
    def test_slack_desktop_capture_including_chromium_audio_service(self):
        for props in [capture(),capture(app='Chromium'),capture('/usr/lib/slack/slack',app='Chromium')]:
            self.assertTrue(slack_capture_from_outputs([props]))

    def test_other_chromium_apps_and_merely_open_slack_do_not_count(self):
        self.assertFalse(slack_capture_from_outputs([]))
        for binary in ['chrome','chatgpt','wemeetapp','slack-helper-not-slack']:
            self.assertFalse(slack_capture_from_outputs([capture(binary,'Chromium')]))

    def test_muted_call_does_not_turn_remote_into_dictation_key(self):
        self.assertTrue(slack_capture_from_outputs([capture(mute=True,corked=True)]))

    def test_read_failures_are_unknown_not_no_call(self):
        for result in [SimpleNamespace(returncode=1,stdout=''),SimpleNamespace(returncode=0,stdout='{')]:
            self.assertIsNone(SlackCapture(run=lambda *a,**k:result)())
        with self.assertRaises(ValueError):slack_capture_from_outputs({})

    def test_cache_expires_when_call_closes(self):
        now=[10.0];data=[[capture()]];calls=[]
        def run(*a,**kw):
            calls.append(1)
            return SimpleNamespace(returncode=0,stdout=json.dumps(data[0]))
        check=SlackCapture(run=run,clock=lambda:now[0])
        self.assertTrue(check())
        data[0]=[];now[0]+=.1
        self.assertTrue(check());self.assertEqual(len(calls),1)
        now[0]+=.3
        self.assertFalse(check());self.assertEqual(len(calls),2)


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.keyboard=Keyboard();self.call=True;self.pressed=True
        self.relay=m.KeyRelay(self.keyboard,lambda:'codex',lambda:self.pressed,
                              playback_safe=lambda:True,call_active=lambda:self.call)

    def test_call_press_does_not_start_transcription_or_send(self):
        self.assertIn('Slack',self.relay.apply('start',0))
        self.relay.apply('send',1)
        self.assertEqual(self.keyboard.events,[])
        self.assertTrue(self.relay.wait_for_release)
        self.pressed=False;self.relay.apply('stop',2)
        self.assertFalse(self.relay.wait_for_release)

    def test_call_stays_audio_only_with_no_input_focus_or_in_mouse_mode(self):
        self.relay.focus=lambda:None
        self.relay.navigation_active=lambda:True
        self.assertIn('Slack',self.relay.apply('start',0))
        self.assertEqual(self.keyboard.events,[])

    def test_next_press_after_call_closes_restores_normal_dictation(self):
        self.relay.apply('start',0)
        self.pressed=False;self.relay.apply('stop',1)
        self.call=False;self.pressed=True
        self.relay.apply('start',2)
        self.pressed=False;self.relay.apply('stop',3)
        self.assertEqual(self.keyboard.events,[(E.KEY_F5,1),(E.KEY_F5,0)])

    def test_late_start_with_key_already_released_does_not_latch(self):
        self.pressed=False;self.relay.apply('start',0)
        self.assertFalse(self.relay.wait_for_release)
        self.assertEqual(self.keyboard.events,[])

    def test_missing_stop_recovers_when_physical_key_released(self):
        self.relay.apply('start',0);self.pressed=False
        self.relay.watchdog()
        self.assertFalse(self.relay.wait_for_release)

    def test_unknown_capture_state_does_not_trigger_dictation(self):
        self.call=None
        self.assertIn('无法确认',self.relay.apply('start',0))
        self.assertEqual(self.keyboard.events,[])


class MouseRoutingTests(unittest.TestCase):
    def route(self, active, learning=False):
        current=[active]
        def stream():
            yield InputEvent(0,0,E.EV_KEY,E.KEY_F5,1)
            current[0]=False
            yield InputEvent(0,0,E.EV_KEY,E.KEY_F5,2)
            yield InputEvent(0,0,E.EV_KEY,E.KEY_F5,0)
        keyboard=SimpleNamespace(intercept=lambda e:True)
        mappings=SimpleNamespace(refresh=lambda:None,button=lambda code:'voice')
        dev=EventDevice(SimpleNamespace(read_loop=stream),keyboard,mappings,lambda:None,
                        voice_passthrough=lambda:current[0])
        with patch('key_detection.detecting',return_value=learning),patch('key_detection.write_state'):
            return [e.value for e in dev.read_loop()]

    def test_call_voice_reaches_audio_gate_in_mouse_mode_through_release(self):
        self.assertEqual(self.route(True),[1,2,0])

    def test_ordinary_mouse_mode_and_key_learning_keep_existing_block(self):
        self.assertEqual(self.route(False),[])
        self.assertEqual(self.route(True,learning=True),[])
