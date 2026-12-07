"""
Tk 前端重绘门控、统一关闭与输入框文本保留单元测试。
在独立子进程中以替身窗口与端口驱动 `TkFrontend`，验证等待重绘、接管关闭与草稿保留规则。
"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

CHILD = """
from types import SimpleNamespace as NS
from Script.Frontend.Tk.app import TkFrontend
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.window import Window
from Script.Protocol import *
class Var:
    value = ""
    def get(s): return s.value
    def set(s, value): s.value = value
class Rig:
    def __init__(s, request=None, armed=True):
        s.sent, s.queue, s.idle, s.focused, s.detached, s.drawn = [], [], [], [], [], []
        s.accept, s.owner, s.destroyed = True, True, 0
        w = s.window = Window.__new__(Window)
        w.view, w.scrollbar, w.badge, w.order = "follow", object(), object(), Var()
        w.top, w.cue, w._cue_text = None, NS(configure=lambda **k: None), ""
        w.textbox = NS(yview_moveto=lambda f: None, mark_set=lambda *a: None, mark_gravity=lambda *a: None,
                       winfo_viewable=lambda: 0, compare=lambda *a: True, get=lambda *a: "", dump=lambda *a, **k: [])
        w.focus_input = lambda: s.focused.append(1)
        w.root = NS(after_idle=lambda f, *a: s.idle.append((f, a)), after=lambda *a: None, destroy=s.destroy)
        f = s.front = TkFrontend.__new__(TkFrontend)
        f.window, f.gate, f._epoch, f._tooltip, f.history = w, InputGate(1), 1, NS(hide=lambda: None), InputHistory()
        f._overlay = NS(show=lambda n: None, destroy=lambda: None, owns=lambda w: False)
        f._port = NS(submit=s.submit, drain=s.drain, drain_diagnostics=lambda e, limit=64: [], controls=lambda e: s.owner, detach=s.detached.append)
        f.renderer = NS(render=s.drawn.append, clear_screen=lambda: None, hits_button=lambda x, y: False, close=lambda: None, poll_images=lambda: 0)
        f.pager = Pager(f.gate, TextSurface(w, f.renderer, f._settled), f._port, f._teardown)
        if request is not None:
            s.arrive(request)
            if armed:
                s.settle()
    def destroy(s): s.destroyed += 1
    def submit(s, r):
        s.sent.append(r)
        return s.accept
    def drain(s, epoch, limit):
        events, s.queue = s.queue, []
        return events
    def arrive(s, *events):
        s.queue.extend(events)
        s.front._pump()
    def fire(s, i):
        call, s.idle[i] = s.idle[i], None
        if call is not None:
            call[0](*call[1])
    def settle(s):
        for i in range(len(s.idle)):
            s.fire(i)
    def click(s): s.front._left_click(NS(x_root=0, y_root=0, widget=None))
    def right_click(s): s.front._right_click(NS(x_root=0, y_root=0, widget=None))
    def enter(s, text=""):
        s.window.order.set(text)
        s.front._enter()
    def press(s, command_id): s.front._press(command_id)
    def draft(s): return s.window.order.get()
def check(label, ok, rig):
    print("ok" if ok else "BAD", label, rig.sent, rig.draft(), rig.destroyed, rig.front.attention)
chunk = RenderChunk("s", 1, (TextOp("line"),))
pause, choose, text = Pause("s", 2, 1, 1), Choose("s", 2, 1, 1, ("1", "2")), InputText("s", 2, 1, 1, 8)
for request, act, sent in (
    (pause, Rig.click, [Continue(1, 1)]),
    (pause, Rig.enter, [Continue(1, 1)]),
    (choose, lambda r: r.press("1"), [SubmitChoice(1, 1, "1", "button")]),
    (text, lambda r: r.enter("abc"), [SubmitText(1, 1, "abc")]),
):
    rig = Rig(request, armed=False)
    act(rig)
    check("input before repaint dropped", rig.sent == [] and rig.front.attention.attention == "flowing", rig)
    rig.settle()
    act(rig)
    check("input after repaint answered", rig.sent == sent, rig)
rig = Rig(pause, armed=False)
rig.arrive(chunk)
flowing = rig.front.attention.attention == "flowing"
check("output while settling waits in queue", rig.sent == [] and rig.drawn == [] and flowing, rig)
rig.fire(0)
rig.click()
check("settling repaint arms past queued output", rig.sent == [Continue(1, 1)] and rig.drawn == list(chunk.ops), rig)
rig = Rig(pause)
before = rig.front.attention
rig.arrive(chunk)
check("output while armed waits in queue", rig.drawn == [] and rig.front.attention is before, rig)
rig.click()
check("answer then draws queued output", rig.sent == [Continue(1, 1)] and rig.drawn == list(chunk.ops), rig)
rig = Rig(pause, armed=False)
rig.right_click()
skipped = rig.front.attention
check("skip while settling answers at once", rig.sent == [Continue(1, 1, True)] and skipped.seq == 1, rig)
rig.settle()
check("skip retires the repaint", rig.sent == [Continue(1, 1, True)] and rig.front.attention is skipped, rig)
rig = Rig(choose, armed=False)
rig.front.close()
closed = rig.front.attention
rig.settle()
rig.front.close()
ok = rig.sent == [Cancel(1, "window closed")] and rig.detached == [1] and rig.destroyed == 1
check("window close shuts down once", ok and closed.attention == "closed" and rig.front.attention is closed, rig)
rig = Rig(pause)
rig.arrive(Exit("s", 3, "normal"))
rig.front.close()
check("exit shuts down once", rig.sent == [] and rig.detached == [1] and rig.destroyed == 1, rig)
rig = Rig(pause)
before = rig.front.attention
rig.owner = False
rig.front._pump()
rig.front._pump()
now = rig.front.attention
ok = rig.sent == [] and rig.destroyed == 1 and now.attention == "closed" and now.version == before.version + 1
check("takeover closes in pump", ok, rig)
for request, act in (
    (pause, Rig.click),
    (pause, Rig.right_click),
    (pause, Rig.enter),
    (choose, lambda r: r.press("1")),
    (text, lambda r: r.enter("abc")),
):
    rig = Rig(request)
    rig.owner, rig.accept = False, False
    act(rig)
    check("takeover closes on input", rig.destroyed == 1 and rig.front.attention.attention == "closed", rig)
rig = Rig(text)
rig.accept = False
rig.enter("abc")
ok = rig.destroyed == 0 and rig.front.attention.attention == "flowing" and rig.draft() == "abc"
check("stale answer keeps window and draft", ok and rig.front.history.entries == [], rig)
for request, act, draft, sent, kept in (
    (pause, Rig.click, "abc", [Continue(1, 1)], "abc"),
    (pause, lambda r: r.enter("abc"), "abc", [], "abc"),
    (choose, Rig.click, "1", [], "1"),
    (choose, Rig.right_click, "1", [], "1"),
    (choose, lambda r: r.enter("1"), "1", [SubmitChoice(1, 1, "1")], ""),
    (choose, lambda r: r.press("2"), "zz", [SubmitChoice(1, 1, "2", "button")], ""),
    (text, lambda r: r.enter("123456789"), "123456789", [], "123456789"),
):
    rig = Rig(request)
    rig.window.order.set(draft)
    act(rig)
    remembered = [answer.raw_value for answer in sent if isinstance(answer, SubmitChoice)]
    ok = rig.sent == sent and rig.draft() == kept and rig.front.history.entries == remembered
    check(f"draft {type(request).__name__}", ok, rig)
"""
"""在无窗口子进程中以替身对象驱动 `TkFrontend`，验证重绘等待、统一关闭与输入框文本保留并打印结果的脚本。"""


class TkSettlingAndShutdownTest(FastTestCase):
    """验证 Tk 前端重绘门控、单一关闭流程与输入框草稿保留规则的单元测试类。"""

    def test_settling_shutdown_and_draft_rules(self) -> None:
        """
        断言子进程中的 30 项检查全部通过。
        前 14 项覆盖重绘前丢弃输入、重绘后应答、等待与就绪期新输出入队后按序绘制及等待期右键跳过。
        中间 9 项覆盖窗口关闭、后端退出与控制权被接管时的统一关闭，以及控制权仍在时应答被拒的保窗留字。
        最后 7 项验证点击阅读区、无效回车、合法提交与命令按钮下的输入框文本和历史记录规则。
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
        checks = [
            line
            for line in result.stdout.splitlines()
            if line.startswith(("ok ", "BAD "))
        ]
        self.assertEqual([c for c in checks if c.startswith("BAD ")], [])
        self.assertEqual(len(checks), 30, result.stdout)
