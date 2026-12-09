"""
Tk 前端自适应事件泵轮询节奏单元测试。
在独立子进程中以可控时钟与替身根窗口驱动 `TkFrontend`，
验证活跃快速排空、空闲约 60 FPS 限频、玩家输入即时唤醒与关闭清理定时器。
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
from Script.Frontend.Tk.app import (
    ACTIVE_HOLD_SECONDS,
    ACTIVE_POLL_MS,
    IDLE_POLL_MS,
    TkFrontend,
)
from Script.Frontend.Tk.gate import InputGate
from Script.Frontend.Tk.history import InputHistory
from Script.Frontend.Tk.pager import Pager
from Script.Frontend.Tk.paging import QUEUE_LIMIT
from Script.Frontend.Tk.surface import TextSurface
from Script.Frontend.Tk.window import Window
from Script.Protocol import (
    AttachmentSnapshot,
    Choose,
    DiagnosticNotice,
    Pause,
    RenderChunk,
    SkipPauses,
    TextOp,
)

warmup.warm_up = lambda *args: None
normal_config.config_normal.font = "font"

now = [100.0]
app.time.monotonic = lambda: now[0]


class Var:
    value = ""

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class ClockRoot:
    def __init__(self, *, with_cancel=True):
        self.seq = 0
        self.active = {}
        self.scheduled = []
        self.cancelled = []
        self.idle = []
        self.destroyed = 0
        if with_cancel:
            self.after_cancel = self._cancel

    def bind(self, *args):
        pass

    def mainloop(self):
        pass

    def after_idle(self, fn, *args):
        self.idle.append((fn, args))

    def after(self, delay, fn):
        self.seq += 1
        token = f"after#{self.seq}"
        self.active[token] = (delay, fn)
        self.scheduled.append((token, delay))
        return token

    def _cancel(self, token):
        self.cancelled.append(token)
        self.active.pop(token, None)

    def fire_only(self):
        assert len(self.active) == 1, f"expected 1 timer, got {self.active}"
        token, (delay, fn) = next(iter(self.active.items()))
        del self.active[token]
        fn()
        return token, delay

    def destroy(self):
        self.destroyed += 1


class Rig:
    def __init__(self, *, with_cancel=True):
        self.sent = []
        self.queue = []
        self.diags = []
        self.images = 0
        self.accept = True
        self.root = ClockRoot(with_cancel=with_cancel)
        w = self.window = Window.__new__(Window)
        w.view, w.scrollbar, w.badge, w.order = "follow", object(), object(), Var()
        w.top, w.cue, w._cue_text = None, NS(configure=lambda **k: None), ""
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
        w.focus_input = lambda: None
        w.root = self.root
        f = self.front = TkFrontend.__new__(TkFrontend)
        f.window = w
        f.init_config = NS(font_size=12)
        f._attachment = AttachmentSnapshot("s", 1, 0, (), None, False)
        f.gate = InputGate(1)
        f._epoch = 1
        f._tooltip = NS(hide=lambda: None)
        f._overlay = NS(show=lambda n: None, destroy=lambda: None, owns=lambda w: False)
        f.history = InputHistory()
        f._port = NS(
            submit=self.submit,
            drain=self.drain,
            drain_diagnostics=self.drain_diagnostics,
            controls=lambda e: True,
            detach=lambda e: None,
        )
        f.renderer = NS(
            render=lambda op: None,
            trim=lambda: None,
            clear_screen=lambda: None,
            hits_button=lambda x, y: False,
            close=lambda: None,
            poll_images=self.poll_images,
        )
        f.pager = Pager(f.gate, TextSurface(w, f.renderer, f._settled), f._port, f._teardown)

    def submit(self, resp):
        self.sent.append(resp)
        return self.accept

    def drain(self, epoch, limit):
        out, self.queue = self.queue[:limit], self.queue[limit:]
        return out

    def drain_diagnostics(self, epoch, limit):
        out, self.diags = self.diags[:limit], self.diags[limit:]
        return out

    def poll_images(self):
        n, self.images = self.images, 0
        return n

    def settle(self):
        while self.root.idle:
            fn, args = self.root.idle.pop(0)
            fn(*args)

    def pending_delay(self):
        assert len(self.root.active) == 1, f"expected 1 timer, got {self.root.active}"
        return next(iter(self.root.active.values()))[0]


def check(label, ok, detail=""):
    print("ok" if ok else "BAD", label, detail)


rig = Rig()
rig.front.run()
check("run starts active", rig.pending_delay() == ACTIVE_POLL_MS)

now[0] += ACTIVE_HOLD_SECONDS * 0.5
rig.root.fire_only()
check("within holdover stays active", rig.pending_delay() == ACTIVE_POLL_MS)

now[0] += ACTIVE_HOLD_SECONDS
rig.root.fire_only()
check("idle drops to 60fps", rig.pending_delay() == IDLE_POLL_MS)

rig.queue.append(RenderChunk("s", 1, (TextOp("hi"),)))
rig.root.fire_only()
check("event wakes to active", rig.pending_delay() == ACTIVE_POLL_MS)

now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
check("returns to idle after event", rig.pending_delay() == IDLE_POLL_MS)

rig.diags.append(DiagnosticNotice("s", 2, "warning", "d", "", "src", 1))
rig.root.fire_only()
check("diagnostic wakes to active", rig.pending_delay() == ACTIVE_POLL_MS)

now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
check("returns to idle after diagnostic", rig.pending_delay() == IDLE_POLL_MS)

rig.images = 3
rig.root.fire_only()
check("image backfill wakes to active", rig.pending_delay() == ACTIVE_POLL_MS)

now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
check("returns to idle after images", rig.pending_delay() == IDLE_POLL_MS)

rig.queue.append(Choose("s", 3, 1, 1, ("1", "2")))
rig.root.fire_only()
rig.settle()
now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
check("armed idle at 60fps", rig.pending_delay() == IDLE_POLL_MS)

idle_token = next(iter(rig.root.active))
rig.accept = False
rig.front._press("1")
check(
    "rejected input keeps idle timer",
    rig.pending_delay() == IDLE_POLL_MS and idle_token in rig.root.active,
)
rig.accept = True

rig.queue.append(Choose("s", 4, 1, 2, ("1", "2")))
rig.root.fire_only()
rig.settle()
now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
idle_choice_token = next(iter(rig.root.active))
rig.front._press("1")
check(
    "accepted choice cancels idle and wakes active",
    rig.pending_delay() == ACTIVE_POLL_MS
    and idle_choice_token in rig.root.cancelled,
)

active_token = next(iter(rig.root.active))
rig.front._right_click(NS(x_root=0, y_root=0, widget=None))
check(
    "active timer not reset on repeated wake",
    active_token in rig.root.active and active_token not in rig.root.cancelled,
)

rig.queue.extend([SkipPauses("s", 5, False), Pause("s", 6, 1, 3)])
rig.root.fire_only()
rig.settle()
for i in range(QUEUE_LIMIT):
    rig.front.pager._queue.append(RenderChunk("s", 10 + i, (TextOp("x"),)))
now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
check(
    "full queue while armed still idles at 60fps",
    rig.front.pager.room() == 0 and rig.pending_delay() == IDLE_POLL_MS,
)
rig.front.pager._queue.clear()

idle_pause_token = next(iter(rig.root.active))
rig.front._left_click(NS(x_root=0, y_root=0, widget=None))
check(
    "left click pause wakes active",
    rig.pending_delay() == ACTIVE_POLL_MS and idle_pause_token in rig.root.cancelled,
)

now[0] += ACTIVE_HOLD_SECONDS + 0.01
rig.root.fire_only()
idle_skip_token = next(iter(rig.root.active))
rig.front._right_click(NS(x_root=0, y_root=0, widget=None))
check(
    "right click skip wakes active",
    rig.pending_delay() == ACTIVE_POLL_MS and idle_skip_token in rig.root.cancelled,
)

closing_token = next(iter(rig.root.active))
rig.front.close()
check(
    "close cancels pending pump timer",
    closing_token in rig.root.cancelled and not rig.root.active,
)

legacy = Rig(with_cancel=False)
legacy.front.run()
now[0] += ACTIVE_HOLD_SECONDS + 0.01
legacy.root.fire_only()
legacy.front._right_click(NS(x_root=0, y_root=0, widget=None))
legacy.front.close()
check("legacy stub without after_cancel works", legacy.root.destroyed == 1)
"""
"""
在无窗口子进程中构造 `TkFrontend` 并驱动可控时钟与替身定时器，
打印活跃与空闲轮询切换、输入唤醒及关闭取消结果的脚本。
"""


class TkPollCadenceTest(FastTestCase):
    """验证 `TkFrontend` 自适应事件泵在活跃与空闲态之间切换及输入唤醒行为的测试类。"""

    def test_adaptive_polling_switches_between_active_and_idle(self) -> None:
        """
        在独立子进程中执行可控时钟与替身定时器用例，确认所有轮询节奏检查均通过。

        参数：无

        返回值类型：None
        """
        env = os.environ.copy()
        env["PYTHONPATH"] = (
            ROOT + os.pathsep + env["PYTHONPATH"]
            if env.get("PYTHONPATH")
            else ROOT
        )
        completed = subprocess.run(
            [sys.executable, "-c", CHILD],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"子进程失败：{completed.stderr}\n{completed.stdout}",
        )
        lines = [
            line
            for line in completed.stdout.splitlines()
            if line.startswith(("ok ", "BAD "))
        ]
        self.assertEqual(len(lines), 18, completed.stdout)
        bad = [line for line in lines if not line.startswith("ok ")]
        self.assertEqual(bad, [], "\n".join(lines))
