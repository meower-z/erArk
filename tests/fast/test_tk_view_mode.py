"""Tk 前端视口模式单元测试：在独立子进程中用替身控件验证跟随与浏览模式的切换及输入路由。"""

import os
import subprocess
import sys

from tests.fast.base import FastTestCase
from tests.world import ROOT

CHILD = """
from types import SimpleNamespace as NS
from Script.Frontend.Tk.app import TkFrontend
from Script.Frontend.Tk.gate import InputGate
from Script.Config import normal_config
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.render import Renderer
from Script.Frontend.Tk.spans import SpanIndex
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.window import Window
from Script.Protocol import *
class Text:
    def __init__(s): s.bottom, s.moves = 1.0, 0
    def yview(s): return (s.bottom - 0.2, s.bottom)
    def yview_moveto(s, fraction): s.moves, s.bottom = s.moves + 1, fraction
    def yview_scroll(s, n, what): s.bottom = min(1.0, round(s.bottom + 0.3 * n, 2))
    def mark_set(s, *a): pass
    def mark_gravity(s, *a): pass
    def winfo_viewable(s): return 0
    def compare(s, *a): return True
    def get(s, *a): return ""
    def dump(s, *a, **k): return []
class Cue:
    text = ""
    def configure(s, text): s.text = text
class Badge:
    def __init__(s):
        s.text, s.foreground, s.background, s.cursor = "", "#c8c8c8", "#000", ""
    def configure(s, **kw):
        for k, v in kw.items(): setattr(s, k, v)
    @property
    def shown(s):
        return (s.text, s.foreground, s.background, s.cursor) == ("↓最新", "#000", "#c8c8c8", "hand2")
    @property
    def idle(s):
        return (s.text, s.foreground, s.background, s.cursor) == ("", "#c8c8c8", "#000", "")
class Var:
    value = ""
    def get(s): return s.value
    def set(s, value): s.value = value
class Rig:
    def __init__(s, request=None):
        s.text, s.sent, s.queue, s.on_button = Text(), [], [], False
        s.focused, s.trims = [], []
        w = s.window = Window.__new__(Window)
        w.textbox, w.badge, w.view, w.scrollbar, w.order = s.text, Badge(), "follow", object(), Var()
        w._badge_text, w._badge_fg, w._badge_bg = "↓最新", "#c8c8c8", "#000"
        w.top, w.cue, w._cue_text = None, Cue(), "cue"
        w.focus_input = lambda: s.focused.append(1)
        w.on_follow = lambda: s.trims.append(1)
        w.root = NS(after_idle=lambda f, *a: f(*a), after=lambda *a: None, destroy=lambda: None)
        f = s.front = TkFrontend.__new__(TkFrontend)
        f.window, f.gate, f._epoch, f._tooltip = w, InputGate(1), 1, NS(hide=lambda: None)
        f._overlay = NS(show=lambda n: None, destroy=lambda: None, owns=lambda w: False)
        f.history = InputHistory()
        f._port = NS(submit=lambda r: s.sent.append(r) or True, drain=s.drain, drain_diagnostics=lambda e, limit=64: [])
        f._port.controls, f._port.detach = lambda e: True, lambda e: None
        f.renderer = NS(render=s.grow, clear_screen=s.clear, hits_button=lambda x, y: s.on_button, close=lambda: None, poll_images=lambda: 0)
        f.pager = Pager(f.gate, TextSurface(w, f.renderer, f._settled), f._port, f._teardown)
        if request is not None:
            s.arrive(request)
    def drain(s, epoch, limit):
        events, s.queue = s.queue, []
        return events
    def grow(s, op): s.text.bottom = min(s.text.bottom, 0.5)
    def clear(s): s.text.bottom = 1.0
    def arrive(s, *events):
        s.queue.extend(events)
        s.front._pump()
    def scroll(s, bottom):
        s.text.bottom, s.text.moves = bottom, 0
        s.window.player_scrolled()
    def browse(s):
        s.scroll(0.6)
        s.text.moves = 0
        return s.front.attention
    def click(s, widget=None): s.front._left_click(NS(x_root=0, y_root=0, widget=widget))
    def right_click(s): s.front._right_click(NS(x_root=0, y_root=0, widget=None))
    def enter(s, text=""):
        s.window.order.set(text)
        s.front._enter()
    def state(s):
        badge = "shown" if s.window.badge.shown else ("idle" if s.window.badge.idle else "corrupt")
        return s.window.view, badge, s.text.moves
FOLLOWED, KEPT = ("follow", "idle", 1), ("browsing", "shown", 0)
def check(label, rig, view, sent=(), before=None, **attention):
    now = rig.front.attention
    same = now is before if before is not None and not attention else True
    fields = all(getattr(now, k) == v for k, v in attention.items())
    ok = rig.state() == view and rig.sent == list(sent) and same and fields
    print("ok" if ok else "BAD", label, rig.state(), rig.sent, now)
chunk = RenderChunk("s", 1, (TextOp("line"),))
choose, text, pause = Choose("s", 2, 1, 1, ("1", "2")), InputText("s", 2, 1, 1, 8), Pause("s", 2, 1, 1)
rig = Rig()
rig.arrive(chunk)
check("follow output", rig, FOLLOWED)
rig = Rig()
rig.arrive(pause)
check("follow no output", rig, ("follow", "idle", 0), attention="awaiting_backend")
for request in (None, pause):
    rig = Rig(request)
    before = rig.front.attention
    rig.scroll(1.0)
    check("follow scroll back", rig, FOLLOWED, before=before)
    rig.scroll(0.6)
    check("follow scroll away", rig, KEPT, before=before)
    rig.scroll(0.8)
    check("browsing scroll away", rig, KEPT, before=before)
    rig.scroll(1.0)
    check("browsing scroll back", rig, FOLLOWED, before=before)
    rig.text.moves = 0
    rig.window._page(-1)
    check("page up", rig, KEPT, before=before)
    rig.window._page(1)
    check("page down", rig, FOLLOWED, before=before)
rig = Rig()
before = rig.browse()
rig.arrive(chunk)
check("browsing output", rig, KEPT, before=before)
rig.arrive(SkipPauses("s", 3, True), SkipPauses("s", 4, False))
check("browsing skip events", rig, KEPT, before=before)
rig.enter("abc")
check("browsing answer while flowing", rig, KEPT, before=before)
print("ok" if rig.window.order.get() == "abc" else "BAD", "entry kept")
rig.enter()
check("browsing enter empty", rig, FOLLOWED, before=before)
rig.browse()
rig.click()
check("browsing click while flowing", rig, FOLLOWED, before=before)
rig.browse()
rig.right_click()
check("browsing right click while flowing", rig, FOLLOWED, before=before)
print("ok" if rig.front.gate.skip_requested else "BAD", "skip on")
rig = Rig()
before = rig.browse()
rig.arrive(choose)
check("browsing request", rig, KEPT, attention="awaiting_backend", version=before.version + 1)
rig = Rig()
rig.browse()
rig.arrive(SkipPauses("s", 3, True), pause)
check("browsing auto skip", rig, KEPT, [Continue(1, 1, skip_pauses=True)], attention="flowing")
for request, act, sent in (
    (choose, lambda r: r.enter("1"), [SubmitChoice(1, 1, "1")]),
    (choose, lambda r: r.front._press("2"), [SubmitChoice(1, 1, "2", "button")]),
    (text, lambda r: r.enter("abc"), [SubmitText(1, 1, "abc")]),
    (pause, Rig.right_click, [Continue(1, 1, skip_pauses=True)]),
    (choose, Rig.right_click, []),
):
    rig = Rig(request)
    before = rig.browse()
    act(rig)
    seq = before.seq + bool(sent)
    check(f"browsing confirm {type(request).__name__}", rig, FOLLOWED, sent, seq=seq)
for request, act in ((pause, Rig.click), (choose, Rig.enter), (text, Rig.enter)):
    rig = Rig(request)
    before = rig.browse()
    act(rig)
    check(f"browsing continue {type(request).__name__}", rig, FOLLOWED, before=before)
rig = Rig(pause)
rig.click(rig.window.scrollbar)
check("scrollbar click", rig, ("follow", "idle", 0), attention="awaiting_backend")
rig.click()
check("continue in follow", rig, ("follow", "idle", 0), [Continue(1, 1)], attention="flowing")
rig = Rig()
rig.browse()
rig.arrive(Clear("s", 3, "screen"))
check("clear screen", rig, FOLLOWED)
for request, close in ((None, lambda r: r.arrive(Exit("s", 3, "normal"))), (choose, lambda r: r.front.close())):
    rig = Rig(request)
    before = rig.browse()
    close(rig)
    sent = [Cancel(1, "window closed")] if request else []
    check("browsing exit", rig, KEPT, sent, attention="closed", version=before.version + 1)
rig = Rig()
rig.browse()
rig.scroll(1.0)
rig.browse()
rig.click()
print("ok" if len(rig.trims) == 2 else "BAD", "trim on return to follow", rig.trims)
rig = Rig(choose)
rig.browse()
rig.focused.clear()
rig.click()
print("ok" if len(rig.focused) == 1 and rig.sent == [] else "BAD", "focus on click back", rig.focused, rig.sent)
rig = Rig()
rig.window.top = 0
rig.scroll(1.0)
check("pinned page scrolled to the bottom", rig, KEPT)
rig.scroll(0.6)
check("pinned page scrolled away", rig, KEPT)
rig.click()
check("pinned page click back", rig, ("follow", "idle", 1))
rig.window.show_cue(True)
shown = rig.window.cue.text
rig.window.show_cue(False)
print("ok" if (shown, rig.window.cue.text) == ("cue", "") else "BAD", "cue text", shown)
class Lines:
    def __init__(s, n, top, unread=None, panel=None):
        s.n, s.top, s.unread, s.panel = n, top, unread, panel
    def mark_names(s):
        return ("unread", "panel_start") if s.panel is not None else ("unread",)
    def index(s, i):
        line = {"@0,0": s.top, "unread": s.unread, "panel_start": s.panel}.get(i) or s.n
        return f"{line}.0"
    def delete(s, first, last): s.n -= int(last.split(".")[0]) - 1
normal_config.config_normal.text_hight = 10
for view, lines, top, unread, panel, left in (
    ("follow", 150, 100, None, None, 52),
    ("browsing", 400, 100, None, None, 400),
    ("browsing", 500, 300, None, None, 302),
    ("browsing", 500, 50, None, None, 451),
    ("browsing", 900, 50, None, None, 302),
    ("follow", 150, 100, 60, None, 91),
    ("browsing", 500, 300, 100, None, 401),
    ("browsing", 900, 800, 400, None, 501),
    ("follow", 150, 100, None, 70, 81),
    ("browsing", 900, 800, None, 450, 451),
):
    renderer = Renderer.__new__(Renderer)
    renderer._textbox, renderer._window = Lines(lines, top, unread, panel), NS(view=view)
    renderer._tooltip = NS(hide=lambda: None)
    renderer._spans = SpanIndex()
    renderer._bars = NS(drop_top_lines=lambda cutoff: None)
    renderer._image_slots = NS(drop_top_lines=lambda cutoff: None)
    renderer._bar_bias = 0
    renderer._hovered_button = None
    renderer._hovered_tooltip = None
    renderer.trim()
    print("ok" if renderer._textbox.n == left else "BAD", "trim", view, lines, top, renderer._textbox.n)
"""
"""在无窗口子进程中驱动 Window、TkFrontend 与 Renderer.trim，验证视口模式、回底聚焦与旧行裁剪并打印结果的脚本。"""


class TkViewModeTest(FastTestCase):
    """验证 Tk 前端视口模式切换、浏览态输入路由与旧行裁剪规则的单元测试类。"""

    def test_view_mode_follows_player_scroll_and_confirmations(self) -> None:
        """
        断言子进程中的 51 项视口模式、翻页锚点提示与旧行裁剪检查全部通过。
        前 39 项覆盖跟随滚底、滚动与翻页切态及回底重设跟随锚点、浏览态保持位置、点击与空回车回底不作答、
        待答点按回底聚焦输入框、切回跟随触发 on_follow、应答或右键与清屏回跟随、
        滚动条点击不继续暂停及浏览态关闭进入 closed 终态。
        中间 4 项验证固定页偏移时滚底仍保持浏览态、点击回跟随以及翻页提示文本显隐。
        最后 8 项验证 Renderer.trim 在跟随、浏览与硬上限裁剪下的剩余行数，以及始终保留未读标记所在行。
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
        self.assertEqual(len(checks), 53, result.stdout)
