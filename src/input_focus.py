# SPDX-License-Identifier: GPL-3.0-only
"""读取 Fcitx 输入焦点元数据，不读取输入正文。"""
import re

try:
    from gi.repository import Gio, GLib
except ImportError:
    Gio = GLib = None

_connection = None
# Fcitx 能力标记：密码、敏感内容、禁用输入法。
_NO_DICTATION = (1 << 3) | (1 << 36) | (1 << 40)
_CONTEXT = re.compile(
    r'^\s*IC \[([0-9a-fA-F]{32})\] program:(.*?) '
    r'frontend:\S+ cap:([0-9a-fA-F]+) focus:([01])\s*$')


def context_from_debug_info(info, program_routes=None):
    focused = []
    for line in info.splitlines():
        match = _CONTEXT.fullmatch(line)
        if match and match[4] == '1':
            focused.append(match)
    if not focused:
        return None
    if len(focused) != 1:
        return 'blocked'
    context_id, program, caps, _ = focused[0].groups()
    program = program.lower()
    if int(caps, 16) & _NO_DICTATION:
        return 'blocked'
    if not program or program in {'gnome-shell', 'ibus', 'fcitx5'}:
        return 'blocked'
    route = (program_routes or {}).get(program)
    if route in {'codex', 'wechat', 'claude', 'antigravity'}:
        return route
    return 'vinput:ic:' + context_id.lower()


def focused_input_context(program_routes=None):
    global _connection
    if Gio is None:
        return None
    try:
        if _connection is None or _connection.is_closed():
            _connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = _connection.call_sync(
            'org.fcitx.Fcitx5', '/controller',
            'org.fcitx.Fcitx.Controller1', 'DebugInfo', None,
            GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NO_AUTO_START,
            250, None)
        return context_from_debug_info(reply.unpack()[0], program_routes)
    except GLib.Error:
        return None
