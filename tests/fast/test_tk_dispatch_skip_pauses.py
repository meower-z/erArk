"""
Tk 前端事件分发测试：在独立子进程中验证流事件与附着快照驱动
`InputGate.skip_requested` 开关，以及等待暂停就绪时的左键点击路由。
"""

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
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.surface import TextSurface
from Script.Protocol import AttachmentSnapshot, Pause, SkipPauses, SyncPanel
warmup.warm_up = lambda *args: None
normal_config.config_normal.font = "font"
def frontend(attachment=None):
    front = app.TkFrontend.__new__(app.TkFrontend)
    front.gate, front.sent, front.idle = InputGate(1), [], []
    front._port = NS(submit=lambda response: front.sent.append(response) or True)
    front._attachment, front.init_config = attachment, NS(font_size=12)
    noop = lambda *args: None
    front._overlay = NS(show=noop, destroy=noop, owns=lambda w: False)
    root = NS(after_idle=lambda f, *a: front.idle.append((f, a)), after=noop, bind=noop, mainloop=noop)
    text = NS(mark_set=noop, mark_gravity=noop, winfo_viewable=lambda: 0, compare=lambda *a: True)
    text.get, text.dump = lambda *a: "", lambda *a, **k: []
    front.window = NS(root=root, view="follow", apply_viewport=noop, scrollbar=None, badge=None)
    front.window.textbox, front.window.show_cue = text, noop
    surface = TextSurface(front.window, NS(render=noop, trim=noop), front._settled)
    front.pager = Pager(front.gate, surface, front._port, noop)
    return front
def run(front, *events):
    front.pager.receive((*events, Pause("s", 9, 1, 1)))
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
for on_button in (True, False):
    front = frontend()
    front.renderer = NS(hits_button=lambda x, y: on_button, close=lambda: None, poll_images=lambda: 0)
    front.window.focus_input = lambda: None
    front.pager.receive((Pause("s", 9, 1, 1),))
    [f(*a) for f, a in front.idle]
    front._left_click(NS(x_root=0, y_root=0, widget="entry"))
    print(front.sent)
"""
"""
在无窗口子进程中构造 `TkFrontend`，分发事件、执行 `run` 并模拟等待暂停的
左键点击，打印跳过开关与已发应答的脚本。
"""


class TkSkipPausesDispatchTest(FastTestCase):
    """验证 `TkFrontend` 通过事件分发和附着回放同步驱动唯一跳过开关的测试类。"""

    def test_stream_events_drive_the_single_skip_switch(self) -> None:
        """
        断言 `SkipPauses` 与 `SyncPanel` 按序控制跳过开关及暂停应答，`run` 回放
        后按附着快照恢复跳过开关；并验证等待暂停就绪时左键路由：点中命令按钮
        不发应答（交由按钮自身处理），点在按钮外发送 `Continue`。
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
        clicked = skipped.replace("True", "False")
        self.assertEqual(
            result.stdout.splitlines()[-6:],
            ["False []", f"True [{skipped}]", "False []", "True"]
            + ["[]", f"[{clicked}]"],
        )
