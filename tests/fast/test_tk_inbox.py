"""Tk 前端事件队列与尺寸未知状态单元测试，在独立子进程中用替身控件验证排队、拦截与恢复。"""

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
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.presenter import INBOX_LIMIT, Presenter
from Script.Frontend.Tk.window import Window
from Script.Protocol import *
warmup.warm_up = lambda *args: None
normal_config.config_normal.font = "font"
class Text:
    def __init__(s): s.bottom, s.moves, s.mapped = 1.0, 0, 1
    def winfo_ismapped(s): return s.mapped
    def yview(s): return (s.bottom - 0.2, s.bottom)
    def yview_moveto(s, fraction): s.moves, s.bottom = s.moves + 1, fraction
    def yview_scroll(s, n, what): s.bottom = min(1.0, round(s.bottom + 0.3 * n, 2))
class Badge:
    shown = False
    def grid(s, **kw): s.shown = True
    def grid_remove(s): s.shown = False
class Var:
    value = ""
    def get(s): return s.value
    def set(s, value): s.value = value
class Rig:
    def __init__(s, attachment=None):
        s.text, s.sent, s.queue, s.drained, s.shown = Text(), [], [], [], []
        s.exit, s.destroyed = None, False
        w = s.window = Window.__new__(Window)
        w.textbox, w.badge, w.view, w.scrollbar, w.order = s.text, Badge(), "follow", object(), Var()
        w.focus_input, w.on_follow = lambda: None, lambda: None
        w.root = NS(after_idle=lambda f: f(), after_cancel=lambda i: None, after=lambda *a: None,
                    destroy=s.destroy, bind=lambda *a: None, mainloop=lambda: None)
        f = s.front = app.TkFrontend.__new__(app.TkFrontend)
        f.window, f.gate, f._arm_id, f._epoch, f._sized = w, InputGate(1), None, 1, False
        f._tooltip, f._attachment, f.init_config = NS(hide=lambda: None), attachment, NS(font_size=12)
        f.history = InputHistory()
        f._port = NS(submit=lambda r: s.sent.append(r) or True, drain=s.drain, pending_exit=lambda e: s.exit)
        f.renderer = NS(render=lambda op: s.shown.append(op.text), clear_screen=s.shown.clear,
                        hits_button=lambda x, y: False)
        f.presenter, w.ready = Presenter(f.gate, f._dispatch), lambda: f.gate.ready
    def destroy(s): s.destroyed = True
    def drain(s, epoch, limit):
        s.drained.append(limit)
        events, s.queue = s.queue[:limit], s.queue[limit:]
        return events
    def arrive(s, *events):
        s.queue.extend(events)
        s.front._pump()
    def resize(s, width, height): s.front._resized(NS(width=width, height=height))
    def map(s, mapped):
        s.text.mapped = mapped
        s.front._geometry(NS())
    def state(s): return s.window.view, s.window.badge.shown
def check(label, ok, rig):
    print("ok" if ok else "BAD", label, rig.shown[-3:], rig.sent, rig.front.attention)
def chunk(seq, text=None): return RenderChunk("s", seq, (TextOp(text or f"line {seq}"),))
choose, pause = Choose("s", 9, 1, 1, ("1", "2")), Pause("s", 9, 1, 1)
rig = Rig()
start = rig.front.attention
rig.arrive(chunk(1), SkipPauses("s", 2, True), Clear("s", 3, "screen"), chunk(4), choose)
check("output, skip, clear and request wait", rig.shown == [] and rig.front.attention is start
      and start.attention == "not_ready" and not rig.front.gate.skip_requested, rig)
rig.window.order.set("1")
rig.front._enter()
rig.front._right_click(NS(x_root=0, y_root=0, widget=None))
rig.front._left_click(NS(x_root=0, y_root=0, widget=None))
check("input ignored", rig.sent == [] and rig.window.order.get() == "1" and rig.front.attention is start, rig)
for bottom in (0.6, 1.0, 0.4):
    rig.text.bottom = bottom
    rig.window.player_scrolled()
rig.window._page(-1)
check("scroll keeps follow", rig.state() == ("follow", False) and rig.front.attention is start, rig)
rig.resize(1, 600)
check("still unknown", rig.front.attention is start, rig)
rig.resize(800, 600)
now = rig.front.attention
check("known geometry drains in order", rig.shown == ["line 4"] and now.request_kind == "choose"
      and now.version == start.version + 2 and rig.front.gate.skip_requested is False, rig)
rig.text.bottom = 0.6
rig.window.player_scrolled()
rig.text.moves = 0
before = rig.front.attention
rig.resize(800, 1)
now = rig.front.attention
check("collapse disarms and resets follow", now.attention == "not_ready" and now.version == before.version + 1
      and rig.front.gate.request is choose and rig.state() == ("follow", False) and rig.text.moves == 0, rig)
rig.resize(640, 480)
check("geometry back re-arms", rig.front.attention.request_kind == "choose" and rig.text.moves == 1, rig)
rig = Rig()
rig.resize(800, 600)
rig.arrive(chunk(1), choose, chunk(2), SkipPauses("s", 3, True), pause)
armed = rig.front.attention
rig.arrive(chunk(4))
check("events behind request wait", rig.shown == ["line 1"] and rig.front.attention is armed, rig)
rig.window.order.set("2")
rig.front._enter()
check("answer releases in order", rig.shown == ["line 1", "line 2", "line 4"]
      and rig.front.attention.request_kind is None and rig.queue == []
      and rig.sent == [SubmitChoice(1, 1, "2"), Continue(1, 1, skip_pauses=True)], rig)
rig = Rig()
rig.arrive(*[chunk(n) for n in range(INBOX_LIMIT + 50)])
rig.front._pump()
check("inbox bounded", rig.drained == [INBOX_LIMIT] and len(rig.queue) == 50 and rig.shown == [], rig)
rig.resize(800, 600)
rig.front._pump()
check("bounded inbox drains", len(rig.shown) == INBOX_LIMIT + 50 and rig.queue == [], rig)
rig = Rig()
rig.resize(800, 600)
rig.arrive(pause)
rig.resize(1, 1)
rig.front._right_click(NS(x_root=0, y_root=0, widget=None))
check("player skip recorded", rig.front.gate.skip_requested and rig.sent == [], rig)
rig.resize(800, 600)
check("skip answers on known geometry", rig.sent == [Continue(1, 1, skip_pauses=True)], rig)
rig = Rig()
rig.arrive(*[chunk(n) for n in range(INBOX_LIMIT + 5)])
before = rig.front.attention
rig.exit = Exit("s", 999, "normal")
rig.front._pump()
check("exit while unknown", rig.destroyed and rig.front.attention.attention == "closed"
      and rig.front.attention.version == before.version + 1 and rig.shown == [], rig)
rig = Rig()
rig.resize(800, 600)
rig.arrive(pause, SkipPauses("s", 2, False))
rig.text.moves = 0
rig.front._left_click(NS(x_root=0, y_root=0, widget=None))
check("continue without output keeps view", rig.sent == [Continue(1, 1)] and rig.text.moves == 0, rig)
rig.arrive(Pause("s", 3, 1, 2), chunk(4))
rig.text.moves = 0
rig.front._left_click(NS(x_root=0, y_root=0, widget=None))
check("continue releasing output follows", rig.shown == ["line 4"] and rig.text.moves == 1
      and rig.sent[-1] == Continue(1, 2) and rig.state() == ("follow", False), rig)
replay = AttachmentSnapshot("s", 1, 5, (chunk(1, "old"), SyncPanel("s", 2, 1, "pick")), choose, True)
rig = Rig(replay)
rig.front.run()
check("replay committed, request waits", rig.shown == ["old"] and rig.front.attention.attention == "not_ready"
      and rig.front.gate.request is None and rig.front.gate.skip_requested, rig)
rig.resize(800, 600)
check("replayed request armed", rig.front.attention.request_kind == "choose", rig)
rig = Rig()
rig.resize(800, 600)
rig.arrive(chunk(1))
rig.text.bottom = 0.6
rig.window.player_scrolled()
before, rig.text.moves = rig.front.attention, 0
rig.map(0)
rig.arrive(chunk(2), choose, chunk(3))
rig.resize(900, 700)
now = rig.front.attention
check("unmap holds and resets follow", now.attention == "not_ready" and now.version == before.version + 1
      and rig.shown == ["line 1"] and rig.state() == ("follow", False) and rig.text.moves == 0, rig)
rig.map(1)
check("remap releases and re-arms", rig.shown == ["line 1", "line 2"] and rig.text.moves == 1
      and rig.front.attention.request_kind == "choose" and rig.queue == [], rig)
rig = Rig()
rig.resize(800, 600)
rig.map(0)
rig.arrive(chunk(1), choose)
rig.exit = Exit("s", 999, "normal")
rig.map(1)
check("exit wins over remap", rig.destroyed and rig.front.attention.attention == "closed" and rig.shown == [], rig)
rig = Rig()
rig.resize(800, 600)
rig.arrive(pause, chunk(2))
rig.exit = Exit("s", 999, "normal")
rig.front._left_click(NS(x_root=0, y_root=0, widget=None))
check("exit wins over answer", rig.sent == [Continue(1, 1)] and rig.destroyed and rig.shown == []
      and rig.front.attention.attention == "closed", rig)
"""
"""在无窗口子进程中用替身控件驱动 TkFrontend，验证事件队列、尺寸未知状态与请求阻塞并打印结果的脚本。"""


class TkInboxTest(FastTestCase):
    """验证 Tk 前端在文本区不可显示、挂起请求等待与附着回放场景下事件排队和状态切换的单元测试类。"""

    def test_inbox_waits_for_geometry_and_requests(self) -> None:
        """
        断言子进程中的 22 项事件队列与文本区不可显示检查全部通过。
        检查覆盖文本区不可显示（尺寸不足或未映射）时暂存事件、忽略键鼠输入、退出浏览态，
        以及恢复可显示后按序排空并就绪（含未映射期间收到有效尺寸仍保持不可显示）。
        同时覆盖请求后事件等待应答释放、256 上限拉取、右键跳过暂存、继续暂停后的视口行为、
        附着回放挂起请求等待，以及端口退出在不可显示、重映射与应答后均优先关窗而不提交队列事件。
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
        self.assertEqual(len(checks), 22, result.stdout)
