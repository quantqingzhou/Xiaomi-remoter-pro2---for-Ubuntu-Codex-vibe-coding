#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""持续运行的 uinput 键盘：Codex F5、微信右 Alt、Claude Ctrl+D、Antigravity Ctrl+M。"""
from __future__ import annotations
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
import evdev
from remote_config import load_config, normalize_address
from playback_protection import is_protected
from keymap_config import MappingStore, OUTPUT_CODES
from key_detection import mouse_mode_active
from input_focus import focused_input_context
from slack_audio import slack_capture_active
from claude_repeat_guard import ClaudeRepeatGuard

RELEASE_GRACE_SECONDS = 1.5
MAX_HOLD_SECONDS = 90
# 此 Python 版本中的 evdev 可能在设备文件描述符失效时抛出 SystemError。
DEVICE_READ_ERRORS = (OSError, SystemError)
RUNTIME = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')) / 'xiaomi-codex-remote'
SOCKET = RUNTIME / 'keys.sock'


def x11_window_context():
    """精确匹配已配置的窗口类名；微信扩展默认关闭。"""
    try:
        active = subprocess.check_output(['xprop', '-root', '_NET_ACTIVE_WINDOW'], text=True, timeout=1)
        match = re.search(r'# (0x[0-9a-fA-F]+)', active)
        if not match or int(match.group(1), 16) == 0:
            return None
        wm_class = subprocess.check_output(['xprop', '-id', match.group(1), 'WM_CLASS', '_NET_WM_WINDOW_TYPE'], text=True, timeout=1)
        classes = [value.lower() for value in re.findall(r'"([^"\n]*)"', wm_class)]
        config = load_config()
        if any(value in config.codex_wm_classes for value in classes):
            return 'codex'
        if any(value in config.wechat_wm_classes for value in classes):
            return 'wechat'
        if any(value in getattr(config, 'claude_wm_classes', ()) for value in classes):
            return 'claude'
        kinds = set(re.findall(r'_NET_WM_WINDOW_TYPE_[A-Z_]+', wm_class))
        allowed = {'_NET_WM_WINDOW_TYPE_NORMAL', '_NET_WM_WINDOW_TYPE_DIALOG'}
        if classes and (not kinds or kinds <= allowed):
            if any(value in getattr(config, 'antigravity_wm_classes', ()) for value in classes):
                return 'antigravity:' + match.group(1).lower()
            if getattr(config, 'general_vinput', False):
                return 'vinput:' + match.group(1).lower()
        return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _is_antigravity(value):
    return isinstance(value, str) and (value == 'antigravity' or value.startswith('antigravity:'))


def _input_context_if_enabled():
    try:
        config = load_config()
        has_antigravity = bool(getattr(config, 'antigravity_wm_classes', ()))
        if not getattr(config, 'general_vinput', False) and not has_antigravity:
            return None
        routes = {name: app for app, names in [
            ('codex', config.codex_wm_classes), ('wechat', config.wechat_wm_classes),
            ('claude', getattr(config, 'claude_wm_classes', ())),
            ('antigravity', getattr(config, 'antigravity_wm_classes', ()))] for name in names}
        result = focused_input_context(routes)
        if not getattr(config, 'general_vinput', False) and result != 'blocked' and result != 'antigravity':
            return None
        return result
    except ValueError:
        return None


def focused_window_context():
    """语音用稳定窗口 ID，避免编辑器懒创建输入法上下文时提前松键。"""
    window = x11_window_context()
    if window in {'codex', 'wechat', 'claude'}:
        return window
    field = _input_context_if_enabled()
    if field == 'blocked':
        return None
    if _is_antigravity(window):
        return window
    return window or (None if field == 'antigravity' else field)


def focused_editing_context():
    """专用应用直接启用发送与退格；普通软件编辑按键仍需真实输入框。"""
    window = x11_window_context()
    if window in {'codex', 'wechat', 'claude'}:
        return window
    if _is_antigravity(window):
        return 'antigravity'
    field = _input_context_if_enabled()
    return None if field in ('blocked', 'antigravity') else field or window


def gnome_overview_active():
    """只读查询总览状态；无 GNOME、命令缺失或超时均不扩大确认键权限。"""
    try:
        result = subprocess.check_output([
            'gdbus', 'call', '--session', '--dest', 'org.gnome.Shell',
            '--object-path', '/org/gnome/Shell', '--method',
            'org.freedesktop.DBus.Properties.Get', 'org.gnome.Shell', 'OverviewActive'
        ], text=True, timeout=0.3, stderr=subprocess.DEVNULL)
        return result.strip() == '(<true>,)'
    except (OSError, subprocess.SubprocessError):
        return False


def focused_window_is_codex():
    # 保留单独判断 Codex 的接口；应用专用按键映射使用完整上下文。
    return focused_window_context() == 'codex'


class RemoteState:
    def __init__(self, list_devices=evdev.list_devices, open_device=evdev.InputDevice,
                 *, address, vendor=0x2717, product=0x32B8):
        self.address = normalize_address(address)
        self.vendor, self.product = vendor, product
        self.device = None
        self.list_devices = list_devices
        self.open_device = open_device

    def _find_keyboard(self):
        for path in self.list_devices():
            dev = None
            try:
                dev = self.open_device(path)
                if (dev.uniq.lower() == self.address
                        and dev.info.vendor == self.vendor and dev.info.product == self.product
                        and evdev.ecodes.KEY_F5 in dev.capabilities().get(evdev.ecodes.EV_KEY, [])):
                    self.device = dev
                    return
            except DEVICE_READ_ERRORS:
                # 查找设备期间，其他输入节点可能断开或无法访问。
                pass
            finally:
                if dev is not None and dev is not self.device:
                    try:
                        dev.close()
                    except DEVICE_READ_ERRORS:
                        pass

    def pressed(self):
        """True/False 表示实际读取到的按键状态；None 表示暂时无法读取。"""
        for _ in range(2):
            try:
                if self.device is None:
                    self._find_keyboard()
                if self.device is None:
                    return None
                return evdev.ecodes.KEY_F5 in self.device.active_keys()
            except DEVICE_READ_ERRORS:
                # 立即重新打开设备，让重连后的第一次按键即可生效。
                self.close()
        return None

    def close(self):
        if self.device is not None:
            try:
                self.device.close()
            except DEVICE_READ_ERRORS:
                pass
            finally:
                self.device = None


class KeyRelay:
    def __init__(self, keyboard, focus, remote_pressed, clock=time.monotonic, *, playback_safe=None, mappings=None,
                 navigation_active=lambda: False, overview_active=lambda: False,
                 editing_focus=None, call_active=lambda: False, repeat_guard=None):
        self.keyboard, self.focus, self.remote_pressed, self.clock = keyboard, focus, remote_pressed, clock
        # 未明确确认保护有效时，不触发可能压低其他软件声音的客户端听写。
        self.playback_safe = playback_safe if playback_safe is not None else lambda: False
        self.held = False
        self.mappings = mappings
        self.navigation_active = navigation_active
        self.overview_active = overview_active
        self.editing_focus = editing_focus
        self.call_active = call_active
        self.repeat_guard = repeat_guard
        self.held_code = None
        self.held_codes = ()
        self.held_toggle = ()
        self.held_context = None
        self.started_at = 0.0
        self.deadline = 0.0
        self.release_pending_since = None
        self.wait_for_release = False

    def key(self, code, down):
        self.keyboard.write(evdev.ecodes.EV_KEY, code, int(down))
        self.keyboard.syn()

    def _focus_context(self, *, editing=False):
        value = (self.editing_focus if editing and self.editing_focus is not None else self.focus)()
        # 保持与原先提供布尔值的 Codex 焦点回调兼容。
        if value is True:
            return 'codex'
        if isinstance(value, str) and re.fullmatch(
                r'(?:vinput:(?:0x[0-9a-f]+|ic:[0-9a-f]{32})|antigravity(?::0x[0-9a-f]+)?)', value):
            return value
        return value if isinstance(value, str) and value in {'codex', 'wechat', 'claude'} else None

    def _held_key_name(self):
        if self.held_context == 'claude':
            return 'Ctrl+D'
        if _is_antigravity(self.held_context):
            return 'Ctrl+M'
        return 'F5' if self.held_code == evdev.ecodes.KEY_F5 else '右 Alt'

    def _press_voice(self, codes):
        pressed = []
        try:
            for code in codes:
                pressed.append(code)
                self.key(code, True)
        except Exception:
            for code in reversed(pressed):
                try:
                    self.key(code, False)
                except Exception:
                    pass
            raise
        self.held_codes = codes

    def _tap_chord(self, codes):
        pressed = []
        error = None
        try:
            for code in codes:
                self.key(code, True)
                pressed.append(code)
        except Exception as exc:
            error = exc
        finally:
            for code in reversed(pressed):
                try:
                    self.key(code, False)
                except Exception as exc:
                    error = error or exc
        if error:
            raise error

    def _release_voice(self):
        error = None
        for code in reversed(self.held_codes or (self.held_code,)):
            try:
                self.key(code, False)
            except Exception as exc:
                error = error or exc
        self.held_codes = ()
        if error:
            raise error

    def release(self, *, allow_toggle_stop=True):
        self.release_pending_since = None
        if self.held:
            name = self._held_key_name()
            toggle = self.held_toggle
            target_context = self.held_context
            started_at = self.started_at
            try:
                if toggle:
                    if (allow_toggle_stop and not self.overview_active()
                            and self._focus_context() == target_context):
                        elapsed = self.clock() - started_at
                        if 0 <= elapsed < 0.06 and self.clock is time.monotonic:
                            time.sleep(0.06 - elapsed)
                        self._tap_chord(toggle)
                else:
                    self._release_voice()
            finally:
                self.held = False
                self.held_code = None
                self.held_codes = ()
                self.held_toggle = ()
                self.held_context = None
                self.started_at = 0.0
                if not toggle and self.repeat_guard is not None:
                    self.repeat_guard.release()
            return f'{name} 已松开'
        return '听写键已处于松开状态'

    def apply(self, action, stamp):
        # 客户端时间戳反映子进程调度时间，不能代表 HID 事件的先后顺序。
        # 根据物理按键状态判断是否忽略迟到的开始或停止命令。
        # SayAll 已打开遥控器音频；Slack 抱团或麦克风检测只需收音。
        if action == 'start':
            call = self.call_active()
            if call is not False:
                self.release()
                self.wait_for_release = self.remote_pressed() is True
                return ('Slack 正在使用麦克风：按住发言、松开停止，不触发听写' if call is True
                        else '无法确认通话状态：本次只提供麦克风，不触发听写')
        if action in ('start', 'send') and self.navigation_active():
            if action == 'start':
                self.wait_for_release = True
            return '鼠标模式下不触发听写或发送，请先退出鼠标模式'
        if action == 'stop':
            if self.remote_pressed() is False:
                self.wait_for_release = False
            if self.held and self.remote_pressed() is True:
                return '忽略迟到的停止命令：遥控器按键仍按住'
            return self.release()
        if action in ('start', 'send') and self.overview_active():
            if action == 'start':
                self.wait_for_release = True
                return '跳过听写：系统活动概览正在显示'
            if self.held or self.wait_for_release:
                return '跳过确认键：请先松开语音键'
            try:
                self.key(evdev.ecodes.KEY_ENTER, True)
            finally:
                self.key(evdev.ecodes.KEY_ENTER, False)
            return '活动概览：Enter 已发送'
        if action == 'start':
            if self.wait_for_release:
                if self.remote_pressed() is False:
                    self.wait_for_release = False
                return '请先松开遥控器语音键，再开始下一次听写'
            if self.held:
                return f'{self._held_key_name()} 已处于按住状态'
            context = self._focus_context()
            if context is None:
                return '跳过听写键：当前窗口未启用遥控器听写'
            # 快速点按可能在开始命令对应的子进程运行前就已结束。
            if self.remote_pressed() is not True:
                return '跳过听写键：遥控器按键已松开或暂时无法读取'
            if context == 'codex' and not self.playback_safe():
                return '跳过 F5：客户端播放保护未生效或已被更新覆盖，请先运行诊断并恢复保护'
            if _is_antigravity(context):
                # Antigravity 的 Ctrl+M 为开关式：按下触发一次开始录音，松开再次触发停止录音。
                codes = (evdev.ecodes.KEY_LEFTCTRL, evdev.ecodes.KEY_M)
                self._tap_chord(codes)
                self.held_code, self.held_toggle, self.held_context = codes[-1], codes, context
                self.started_at = self.clock()
                self.held, self.deadline = True, self.started_at + MAX_HOLD_SECONDS
                self.release_pending_since = None
                return 'Ctrl+M 已按下'
            codes = ((evdev.ecodes.KEY_LEFTCTRL, evdev.ecodes.KEY_D) if context == 'claude' else
                     (evdev.ecodes.KEY_F5,) if context == 'codex' else (evdev.ecodes.KEY_RIGHTALT,))
            if context == 'claude' and self.repeat_guard is not None:
                self.repeat_guard.acquire()
                if self.remote_pressed() is not True or self._focus_context() != context:
                    self.repeat_guard.release()
                    return '跳过 Claude：准备听写期间按键已松开或焦点已切换'
            try:
                self._press_voice(codes)
            except BaseException:
                if self.repeat_guard is not None:
                    self.repeat_guard.release()
                raise
            code = codes[-1]
            self.held_code, self.held_context = code, context
            self.held, self.deadline = True, self.clock() + MAX_HOLD_SECONDS
            self.release_pending_since = None
            return f'{self._held_key_name()} 已按下'
        if action == 'send' and self.mappings is not None:
            if self.held or self.wait_for_release:
                return '跳过确认键：听写键仍按住'
            self.mappings.refresh()
            context = self._focus_context(editing=True)
            codes = ((evdev.ecodes.KEY_ENTER,) if context == 'claude' or _is_antigravity(context)
                     else self.mappings.codes('confirm', context))
            pressed = []
            try:
                for code in codes:
                    self.key(code, True)
                    pressed.append(code)
            finally:
                for code in reversed(pressed):
                    self.key(code, False)
            return '确认键动作已发送' if codes else '当前应用未启用确认键动作'
        if action == 'send':
            if self.held or self.wait_for_release:
                return '跳过 Enter：听写键仍按住'
            edit_ctx = self._focus_context(editing=True)
            if edit_ctx not in {'codex', 'wechat', 'claude'} and not _is_antigravity(edit_ctx):
                return '跳过 Enter：当前窗口未启用遥控器发送'
            self.key(evdev.ecodes.KEY_ENTER, True)
            self.key(evdev.ecodes.KEY_ENTER, False)
            return 'Enter 已发送'
        raise ValueError('未知按键命令')

    def watchdog(self):
        if not self.held:
            self.release_pending_since = None
            if self.wait_for_release and self.remote_pressed() is False:
                self.wait_for_release = False
            return None
        if self.navigation_active():
            self.wait_for_release = True
            return self.release() + '（鼠标模式已启用）'
        if self._focus_context() != self.held_context:
            self.wait_for_release = True
            return self.release(allow_toggle_stop=False) + '（已切换应用，请松开语音键后再录音）'
        if self.held_context == 'codex' and not self.playback_safe():
            return self.release() + '（客户端播放保护失效，已停止触发听写）'
        now = self.clock()
        if now >= self.deadline:
            return self.release() + '（超时保护触发）'
        if self.remote_pressed() is True:
            self.release_pending_since = None
        elif self.release_pending_since is None:
            self.release_pending_since = now
        elif now - self.release_pending_since >= RELEASE_GRACE_SECONDS:
            return self.release() + '（未收到停止命令，遥控器已松开或暂时不可用）'
        return None


def serve():
    config = load_config()
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUNTIME / 'keys.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # SayAll 会排除此设备名称；不要将虚拟键盘标识伪装成小米设备。
        with evdev.UInput({evdev.ecodes.EV_KEY: [evdev.ecodes.KEY_F5, evdev.ecodes.KEY_ENTER,
                                               evdev.ecodes.KEY_RIGHTALT] + OUTPUT_CODES},
                          name='SayAll Codex Keys', vendor=1, product=1, version=1) as keyboard:
            remote = RemoteState(address=config.remote_address, vendor=config.vendor_id,
                                 product=config.product_id)
            relay = KeyRelay(keyboard, focused_window_context, remote.pressed,
                             playback_safe=lambda: is_protected(Path(config.dictation_helper)), mappings=MappingStore(),
                             navigation_active=mouse_mode_active, overview_active=gnome_overview_active,
                             editing_focus=focused_editing_context,
                             call_active=slack_capture_active if config.slack_huddles else lambda: False,
                             repeat_guard=ClaudeRepeatGuard())
            running = True

            def shutdown(_signum, _frame):
                nonlocal running
                running = False

            signal.signal(signal.SIGTERM, shutdown)
            signal.signal(signal.SIGINT, shutdown)
            SOCKET.unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(str(SOCKET))
                os.chmod(SOCKET, 0o600)
                server.listen(8)
                server.settimeout(0.2)
                print('已就绪：持续运行的 uinput 键盘（F5、右 Alt 和 Enter）', flush=True)
                try:
                    while running:
                        watchdog = relay.watchdog()
                        if watchdog:
                            print(watchdog, flush=True)
                        try:
                            connection, _ = server.accept()
                        except socket.timeout:
                            continue
                        with connection:
                            connection.settimeout(0.5)
                            try:
                                request = json.loads(connection.recv(2048))
                                action = request['action']
                                if action == 'status':
                                    result = {'ready': True, 'voice_key_held': relay.held,
                                              'f5_held': relay.held_code == evdev.ecodes.KEY_F5,
                                              'held_context': relay.held_context,
                                              'wechat_enabled': bool(config.wechat_wm_classes),
                                              'playback_protected': relay.playback_safe()}
                                else:
                                    result = relay.apply(action, int(request['stamp']))
                                    print(result, flush=True)
                                connection.sendall(json.dumps(result).encode())
                            except (OSError, ValueError, KeyError, TypeError) as exc:
                                print(f'命令执行失败：{exc}', flush=True)
                finally:
                    print(relay.release(), flush=True)
                    remote.close()
                    SOCKET.unlink(missing_ok=True)
    return 0


def client(action):
    request = {'action': action, 'stamp': time.monotonic_ns()}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(str(SOCKET))
            connection.sendall(json.dumps(request).encode())
            print(json.loads(connection.recv(2048)), flush=True)
        return 0
    except (OSError, ValueError) as exc:
        print(f'Codex 按键服务不可用：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in {'serve', 'start', 'stop', 'send', 'status'}:
        raise SystemExit('用法：codex-ptt-key.py serve|start|stop|send|status')
    raise SystemExit(serve() if sys.argv[1] == 'serve' else client(sys.argv[1]))
