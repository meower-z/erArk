"""Tk 前端事件分发测试，在独立子进程中验证流事件与附着快照驱动 `InputGate.skip_requested` 开关。"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

CHILD = """
from types import SimpleNamespace as NS
from Script.Config import normal_config
from Script.Frontend.Tk import app, warmup
from Script.Frontend.Tk.gate import InputGate
from Script.Protocol import AttachmentSnapshot, Pause, SkipPauses, SyncPanel
warmup.warm_up = lambda *args: None
normal_config.config_normal.font = "font"
def frontend(attachment=None):
    front = app.TkFrontend.__new__(app.TkFrontend)
    front.gate, front._arm_id, front._closed = InputGate(1), None, False
    front.sent = []
    front._port = NS(submit=lambda response: front.sent.append(response) or True)
    front._attachment, front.init_config = attachment, NS(font_size=12)
    noop = lambda *args: None
    root = NS(after_idle=noop, after_cancel=noop, after=noop, bind=noop, mainloop=noop)
    front.window = NS(root=root)
    return front
def run(front, *events):
    for event in events:
        front._dispatch(event)
    front._dispatch(Pause("s", 9, 1, 1))
    print(front.gate.skip_requested, front.sent)
front = frontend()
front.gate.right_click()
run(front, SkipPauses("s", 1, False))
run(frontend(), SkipPauses("s", 1, True))
front = frontend()
front.gate.right_click()
run(front, SyncPanel("s", 1, 1, "pick"))
replayed = (SyncPanel("s", 1, 1, "pick"),)
front = frontend(AttachmentSnapshot("s", 1, 1, replayed, None, True))
front.run()
print(front.gate.skip_requested)
"""
"""在无窗口子进程中构造 `TkFrontend` 并分发事件与执行 `run` 后打印跳过开关与已发应答的脚本。"""


class TkSkipPausesDispatchTest(FastTestCase):
    """验证 `TkFrontend` 通过事件分发和附着回放同步驱动唯一跳过开关的测试类。"""

    def test_stream_events_drive_the_single_skip_switch(self) -> None:
        """
        断言子进程中 `SkipPauses` 与 `SyncPanel` 事件按顺序控制跳过开关及暂停应答，
        且 `run` 在回放含 `SyncPanel` 的投影后按附着快照恢复跳过开关。
        """
        result = subprocess.run(
            [sys.executable, "-c", CHILD],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=300,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        skipped = "Continue(controller_epoch=1, request_id=1, skip_pauses=True)"
        self.assertEqual(
            result.stdout.splitlines()[-4:],
            ["False []", f"True [{skipped}]", "False []", "True"],
        )
