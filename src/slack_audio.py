# SPDX-License-Identifier: GPL-3.0-only
"""仅通过 PulseAudio 元数据识别 Slack 桌面录音流。"""
import json
from pathlib import PurePosixPath
import subprocess
import threading
import time


def slack_capture_from_outputs(outputs):
    if not isinstance(outputs, list):
        raise ValueError('需要 PulseAudio 录音流列表')
    for item in outputs:
        if not isinstance(item, dict):
            continue
        props = item.get('properties') or {}
        if not isinstance(props, dict):
            continue
        binary = PurePosixPath(str(props.get('application.process.binary', ''))).name.lower()
        app = str(props.get('application.name', '')).strip().lower()
        if binary == 'slack' or app == 'slack':
            # 抱团静音或暂停时，同样不能误触发文字听写。
            return True
    return False


class SlackCapture:
    def __init__(self, *, run=subprocess.run, clock=time.monotonic):
        self.run, self.clock = run, clock
        self.lock = threading.Lock()
        self.checked = None
        self.state = None

    def __call__(self):
        with self.lock:
            now = self.clock()
            if self.checked is not None and 0 <= now - self.checked < .25:
                return self.state
            try:
                result = self.run(['pactl', '-f', 'json', 'list', 'source-outputs'],
                                  capture_output=True, text=True, timeout=.5)
                if result.returncode:
                    raise OSError('无法查询录音流')
                state = slack_capture_from_outputs(json.loads(result.stdout))
            except (OSError, ValueError, subprocess.SubprocessError):
                state = None
            self.checked, self.state = now, state
            return state


slack_capture_active = SlackCapture()
