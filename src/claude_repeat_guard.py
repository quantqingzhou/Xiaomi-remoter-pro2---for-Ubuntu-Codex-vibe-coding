# SPDX-License-Identifier: GPL-3.0-only
"""Suspend compositor repeat before native Claude Ctrl+D / Antigravity Ctrl+M holds.

A pipe lease restores the user's setting even if the parent key relay exits.
No application files, microphone settings, or speech backend are changed.
"""
from pathlib import Path
import select
import signal
import subprocess
import sys
import time


class ClaudeRepeatGuard:
    def __init__(self):
        self.process = None

    def acquire(self):
        if self.process is not None:
            raise OSError('Claude repeat guard already acquired')
        self.process = subprocess.Popen(
            [sys.executable, '-B', str(Path(__file__).resolve()), '--lease'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL)
        try:
            if not select.select([self.process.stdout], [], [], 2)[0]:
                raise OSError('Claude repeat guard did not become ready')
            if self.process.stdout.readline() != b'ready\n':
                raise OSError('Claude repeat guard could not suspend key repeat')
        except BaseException:
            self.release()
            raise

    def release(self):
        child, self.process = self.process, None
        if child is None:
            return
        try:
            child.stdin.close()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.terminate()  # The helper restores settings on SIGTERM.
                child.wait(timeout=1)
        finally:
            child.stdout.close()


def lease(settings, input_fd=0, *, announce=lambda: print('ready', flush=True),
          timeout=95, settle=.08):
    """Restore both the effective value and absence of a user override."""
    from gi.repository import Gio, GLib
    original = settings.get_user_value('repeat')
    changed = settings.get_boolean('repeat')
    try:
        if changed:
            if not settings.set_boolean('repeat', False):
                raise OSError('Keyboard repeat setting is not writable')
            Gio.Settings.sync()
            # Let Mutter consume the setting before the parent injects the chord.
            time.sleep(settle)
        announce()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if select.select([input_fd], [], [], min(.25, max(0, deadline - time.monotonic())))[0]:
                import os
                if not os.read(input_fd, 256):
                    break
    finally:
        if changed:
            context = GLib.MainContext.default()
            while context.pending():
                context.iteration(False)
            # Preserve a deliberate external switch back to enabled.
            if not settings.get_boolean('repeat'):
                if original is None:
                    settings.reset('repeat')
                else:
                    settings.set_value('repeat', original)
                Gio.Settings.sync()


def main():
    from gi.repository import Gio
    def stop(_signum, _frame):
        raise SystemExit(0)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop)
    lease(Gio.Settings.new('org.gnome.desktop.peripherals.keyboard'))


if __name__ == '__main__':
    if sys.argv[1:] != ['--lease']:
        raise SystemExit('Usage: claude_repeat_guard.py --lease')
    main()
