"""
Tk 前端带外诊断浮层单元测试。
验证标题格式化、视口换行宽度、`Pager.receive` 忽略诊断事件，以及无窗口子进程中
`TkFrontend._pump` 在各类门控阶段、满队与浏览态下的直通展示、点击隔离和销毁清理。
"""

import os
import subprocess
import sys

from Script.Frontend.Tk.diagnostic_overlay import (
    format_heading,
    overlay_wraplength,
)
from Script.Frontend.Tk.gate import Armed, HoldPage, Settling, Streaming
from Script.Protocol import DiagnosticNotice
from tests.fast.base import FastTestCase
from tests.fast.pager_rig import CHOOSE, PAUSE, TEXT, Rig, armed, holding
from tests.world import ROOT

CHILD = """
from types import SimpleNamespace as NS
from Script.Frontend.Tk.app import TkFrontend
from Script.Frontend.Tk.gate import Armed, HoldPage, InputGate, Settling
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.paging import QUEUE_LIMIT
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.window import Window
from Script.Protocol import *


class Var:
    value = ""
    def get(self): return self.value
    def set(self, value): self.value = value


class OverlayStub:
    def __init__(self):
        self.body = object()
        self.close_btn = object()
        self.shown = []
        self.current = None
        self.visible = False
        self.destroyed = 0

    def show(self, notice):
        self.shown.append(notice)
        self.current = notice
        self.visible = True

    def dismiss(self):
        self.current = None
        self.visible = False

    def destroy(self):
        self.current = None
        self.visible = False
        self.destroyed += 1

    def owns(self, widget):
        return widget in (self.body, self.close_btn)


class Rig:
    def __init__(self):
        self.sent = []
        self.queue = []
        self.oob = []
        self.idle = []
        self.drawn = []
        self.focused = []
        self.hit_calls = 0
        self.follows = 0
        w = self.window = Window.__new__(Window)
        w.view = "follow"
        w.scrollbar = object()
        w.badge = NS(grid=lambda **k: None, grid_remove=lambda: None)
        w.order = Var()
        w.top = None
        w.cue = NS(configure=lambda **k: None)
        w._cue_text = ""
        w.on_follow = lambda: None
        w.textbox = NS(
            yview_moveto=lambda f: None,
            mark_set=lambda *a: None,
            mark_gravity=lambda *a: None,
            winfo_viewable=lambda: 0,
            compare=lambda *a: True,
            get=lambda *a: "",
            dump=lambda *a, **k: [],
        )
        w.focus_input = lambda: self.focused.append(1)
        orig_follow = w.follow
        def tracked_follow():
            self.follows += 1
            orig_follow()
        w.follow = tracked_follow
        w.root = NS(
            after_idle=lambda f, *a: self.idle.append((f, a)),
            after=lambda *a: None,
            destroy=lambda: None,
        )
        f = self.front = TkFrontend.__new__(TkFrontend)
        f.window = w
        f.gate = InputGate(1)
        f._epoch = 1
        f._tooltip = NS(hide=lambda: None)
        f._overlay = self.overlay = OverlayStub()
        f.history = InputHistory()
        f._port = NS(
            submit=lambda r: self.sent.append(r) or True,
            drain=self.drain,
            drain_diagnostics=self.drain_diagnostics,
            controls=lambda e: True,
            detach=lambda e: None,
        )
        def hits_button(x, y):
            self.hit_calls += 1
            return False
        f.renderer = NS(
            render=self.drawn.append,
            clear_screen=lambda: None,
            hits_button=hits_button,
            close=lambda: None,
            poll_images=lambda: 0,
        )
        f.pager = Pager(
            f.gate, TextSurface(w, f.renderer, f._settled), f._port, f._teardown
        )

    def drain(self, epoch, limit):
        out = self.queue[:limit]
        del self.queue[:limit]
        return out

    def drain_diagnostics(self, epoch, limit=64):
        out = self.oob[:limit]
        del self.oob[:limit]
        return out

    def settle(self):
        while self.idle:
            fn, args = self.idle.pop(0)
            fn(*args)

    def pump_inband(self, *events):
        self.queue.extend(events)
        self.front._pump()

    def pump_oob(self, *notices):
        self.oob.extend(notices)
        self.front._pump()


def check(label, ok):
    print("ok" if ok else "BAD", label)


n1 = DiagnosticNotice("s", 10, "warning", "slow io", detail="200ms", source="io", count=2)
n2 = DiagnosticNotice("s", 11, "error", "save failed", source="save")

for name, req in (
    ("Choose", Choose("s", 1, 1, 1, ("1", "2"))),
    ("Pause", Pause("s", 1, 1, 1)),
    ("InputText", InputText("s", 1, 1, 1, 16)),
):
    rig = Rig()
    rig.pump_inband(req)
    before_settling = rig.front.attention
    rig.pump_oob(n1)
    check(
        f"settling {name}",
        isinstance(rig.front.gate.phase, Settling)
        and rig.overlay.current == n1
        and rig.overlay.visible
        and rig.front.attention is before_settling
        and rig.drawn == []
        and rig.window.view == "follow",
    )
    rig.settle()
    before_armed = rig.front.attention
    rig.pump_oob(n2)
    check(
        f"armed {name}",
        rig.front.gate.phase == Armed(req)
        and rig.overlay.current == n2
        and rig.front.attention is before_armed
        and rig.drawn == []
        and rig.window.view == "follow",
    )

rig = Rig()
rig.front.pager._hold()
rig.settle()
before_hold = rig.front.attention
rig.pump_oob(n1)
check(
    "armed HoldPage",
    rig.front.gate.phase == Armed(HoldPage())
    and rig.overlay.current == n1
    and rig.front.attention is before_hold
    and rig.drawn == [],
)

rig = Rig()
rig.pump_inband(Pause("s", 1, 1, 1))
rig.settle()
for idx in range(QUEUE_LIMIT):
    rig.front.pager._queue.append(SkipPauses("s", 100 + idx, False))
check("queue full room zero", rig.front.pager.room() == 0)
before_full = rig.front.attention
rig.pump_oob(n2)
check(
    "oob delivered when room is zero",
    rig.overlay.current == n2
    and rig.overlay.visible
    and rig.front.attention is before_full
    and rig.front.pager.room() == 0,
)

rig = Rig()
rig.pump_inband(n1, RenderChunk("s", 2, (TextOp("hi"),)))
check(
    "mixed drain splits diagnostic from inband",
    rig.overlay.current == n1 and rig.drawn == [TextOp("hi")],
)

for mode in ("armed_pause", "armed_hold", "browsing"):
    rig = Rig()
    if mode == "armed_pause":
        rig.pump_inband(Pause("s", 1, 1, 1))
        rig.settle()
    elif mode == "armed_hold":
        rig.front.pager._hold()
        rig.settle()
    else:
        rig.pump_inband(Pause("s", 1, 1, 1))
        rig.settle()
        rig.window.view = "browsing"
    rig.pump_oob(n1)
    before = rig.front.attention
    for widget in (rig.overlay.body, rig.overlay.close_btn):
        rig.front._left_click(NS(x_root=0, y_root=0, widget=widget))
        rig.front._right_click(NS(x_root=0, y_root=0, widget=widget))
    check(
        f"overlay click isolated in {mode}",
        rig.sent == []
        and rig.follows == 0
        and rig.hit_calls == 0
        and rig.front.attention is before
        and (rig.window.view == "browsing" if mode == "browsing" else True),
    )

rig = Rig()
rig.pump_oob(n1)
rig.overlay.dismiss()
check("dismiss hides overlay", not rig.overlay.visible and rig.overlay.current is None)
rig.pump_oob(n2)
check("new notice reshows after dismiss", rig.overlay.visible and rig.overlay.current == n2)
rig.front.close()
check("teardown destroys overlay", rig.overlay.destroyed == 1 and not rig.overlay.visible)
"""
"""在无窗口子进程中以替身控件驱动 `TkFrontend`，验证带外诊断分发、点击隔离与清理的脚本。"""


class DiagnosticOverlayHelpersTest(FastTestCase):
    """验证诊断浮层纯函数与 Pager 忽略 DiagnosticNotice 的无界面单元测试。"""

    def test_format_heading_covers_levels_source_and_count(self) -> None:
        """验证标题格式化正确拼接级别中文标签、可选来源与大于 1 的重复次数。"""
        self.assertEqual(
            format_heading(DiagnosticNotice("s", 1, "info", "ok")),
            "[提示]",
        )
        self.assertEqual(
            format_heading(
                DiagnosticNotice("s", 2, "warning", "slow", source="  ")
            ),
            "[警告]",
        )
        self.assertEqual(
            format_heading(
                DiagnosticNotice("s", 3, "error", "fail", source="loader")
            ),
            "[异常 · loader]",
        )
        self.assertEqual(
            format_heading(DiagnosticNotice("s", 4, "error", "fail", count=3)),
            "[异常 ×3]",
        )
        self.assertEqual(
            format_heading(
                DiagnosticNotice(
                    "s", 5, "warning", "retry", source="net", count=4
                )
            ),
            "[警告 · net ×4]",
        )
        self.assertEqual(
            format_heading(
                DiagnosticNotice("s", 6, "info", "zero", source="sync", count=0)
            ),
            "[提示 · sync]",
        )

    def test_overlay_wraplength_clamps_viewport_width(self) -> None:
        """验证换行宽度在未知视口返回 360，有效视口按三分之一夹逼在 240 至 460。"""
        self.assertEqual(overlay_wraplength(0), 360)
        self.assertEqual(overlay_wraplength(-100), 360)
        self.assertEqual(overlay_wraplength(300), 240)
        self.assertEqual(overlay_wraplength(960), 320)
        self.assertEqual(overlay_wraplength(1920), 460)

    def test_pager_receive_ignores_diagnostic_notice_in_every_phase(
        self,
    ) -> None:
        """验证 Pager.receive 直接忽略 DiagnosticNotice，不入队也不改动门控与画布。"""
        notice = DiagnosticNotice("s", 9, "warning", "ignored")
        streaming = Rig()
        before = streaming.gate.attention
        streaming.send(notice)
        self.assertEqual(streaming.gate.phase, Streaming())
        self.assertEqual(streaming.queued(), 0)
        self.assertEqual(streaming.surface.shown(), [])
        self.assertIs(streaming.gate.attention, before)

        settling = Rig()
        settling.send(PAUSE)
        before_settle = settling.gate.attention
        settling.send(notice)
        self.assertIsInstance(settling.gate.phase, Settling)
        self.assertEqual(settling.queued(), 0)
        self.assertIs(settling.gate.attention, before_settle)

        for req in (PAUSE, CHOOSE, TEXT):
            rig = armed(req)
            before_armed = rig.gate.attention
            shown = rig.surface.shown()
            rig.send(notice)
            self.assertEqual(rig.gate.phase, Armed(req))
            self.assertEqual(rig.queued(), 0)
            self.assertEqual(rig.surface.shown(), shown)
            self.assertIs(rig.gate.attention, before_armed)

        hold = holding()
        before_hold = hold.gate.attention
        shown_hold = hold.surface.shown()
        queued_hold = hold.queued()
        hold.send(notice)
        self.assertEqual(hold.gate.phase, Armed(HoldPage()))
        self.assertEqual(hold.queued(), queued_hold)
        self.assertEqual(hold.surface.shown(), shown_hold)
        self.assertIs(hold.gate.attention, before_hold)


class TkFrontendDiagnosticOverlayTest(FastTestCase):
    """在独立无窗口子进程中验证 TkFrontend 带外诊断泵送、点击隔离与生命周期。"""

    def test_frontend_dispatches_and_isolates_diagnostic_overlay(self) -> None:
        """断言子进程中的 16 项诊断浮层分发、满队直通、点击隔离与清理检查全部通过。"""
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
        self.assertEqual(len(checks), 16, result.stdout)
