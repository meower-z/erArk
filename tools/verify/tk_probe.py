#!/usr/bin/env python
"""
Tk 取证启动器与只读探针。不要直接运行，由 tk_game.py 调用。

固定随机种子（含 player_pick.ui_random）后运行当前目录 game.py。
窗口打开时每 300ms 原子写入 ERARK_PROBE_JSON；
TkFrontend.run 返回（主循环结束）且前端注意力为 "closed" 时
不读任何 Tk 控件补写一次终态快照（awaiting 与 input 为 null，
buttons 为 {}）：
  buttons    可见按钮 {返回值: [x, y]}，取首字符中心换算为窗口内坐标
  awaiting   由 TkFrontend.attention 派生：选项编号列表、"wait"、"text" 或 null
  attention  注意力投影字典（version、attention、request_kind、seq、actions）
  input      输入框中心的窗口内坐标（关闭后为 null）
  ts         写入时间
探针仅读控件位置与公开投影，不改游戏状态；同种子有无探针可对照。
"""

import dataclasses
import importlib.abc
import importlib.util
import json
import os
import random
import runpy
import sys
import time
import tkinter
import traceback
from pathlib import Path
from typing import Any

import numpy

_dump_failed = False
_frontend: Any = None


def awaiting(attention):
    """
    将前端发布的注意力投影映射为 `probe.json` 中的 `awaiting` 值。
    `hold_page` 映射为 `"wait"`，`awaiting_backend` 按请求类型返回选项列表或类型名，其余返回 `None`。

    参数：
    attention (AttentionProjection) -- 前端当前的注意力投影

    返回值类型：list[str] | str | None -- 选项编号列表、"wait"、"text" 或 None
    """
    if attention.attention == "hold_page":
        return "wait"
    if attention.attention != "awaiting_backend":
        return None
    if attention.request_kind == "choose":
        return list(attention.actions)
    return attention.request_kind


def _record_frontend(app):
    """
    包装 `TkFrontend.run`：启动时把实例存入 `_frontend`，运行结束（含关闭后
    异常退出）且前端注意力为 `"closed"` 时补写关闭快照；关闭其他 `InputGate`
    不触发写出

    参数：
    app (module) -- 刚加载的 `Script.Frontend.Tk.app` 模块

    返回值类型：None
    """
    real_run = app.TkFrontend.run

    def run(self):
        """
        将当前 `TkFrontend` 实例记入 `_frontend` 后调用原 `run`，并在 `finally`
        中于前端注意力为 `"closed"` 时经 `_dump(None)` 补写终态快照

        参数：
        self (TkFrontend) -- 当前 Tk 前端实例

        返回值类型：None
        """
        global _frontend
        _frontend = self
        try:
            return real_run(self)
        finally:
            if self.attention.attention == "closed":
                _dump(None)

    app.TkFrontend.run = run


class _ModuleHook(importlib.abc.MetaPathFinder):
    """一次性元路径导入钩子，在目标模块首次加载执行完成后触发记录回调。"""

    def __init__(self, name, record):
        """
        保存目标模块全名与加载完成后的回调函数

        参数：
        name (str) -- 要拦截的模块全名
        record (Callable) -- 模块执行完成后调用的回调

        返回值类型：None
        """
        self.name = name
        self.record = record

    def find_spec(self, name, path, target=None):
        """
        拦截目标模块的查找，移除自身并包装其 loader 的 `exec_module` 以在执行后调用回调

        参数：
        name (str) -- 正在导入的模块全名
        path (Sequence[str] | None) -- 搜索路径
        target (ModuleType | None) -- 目标模块对象

        返回值类型：ModuleSpec | None -- 命中目标模块时返回包装后的 spec，其他模块返回 None
        """
        if name != self.name:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        assert spec is not None and spec.loader is not None
        exec_module = spec.loader.exec_module

        def exec_and_record(module):
            """
            执行目标模块后调用记录回调

            参数：
            module (module) -- 刚加载完成的目标模块

            返回值类型：None
            """
            exec_module(module)
            self.record(module)

        spec.loader.exec_module = exec_and_record
        return spec


def _dump(root):
    """
    按前端注意力投影写一次 probe.json：未关闭时经 `_widgets(root)` 读控件并
    安排 300ms 后续写；关闭后不碰控件，将 buttons/input 写为 `{}`/null 且停止
    续排，此时 `root` 可为 None。首次失败时将堆栈打到 stderr
    参数：
        root (tkinter.Misc | None): Tk 根窗口；已关闭时可为 None
    """
    global _dump_failed
    attention = _frontend.attention
    closed = attention.attention == "closed"
    try:
        buttons, entry = {}, None
        if not closed:
            buttons, entry = _widgets(root)
        path = os.environ["ERARK_PROBE_JSON"]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "ts": time.time(),
                    "buttons": buttons,
                    "awaiting": awaiting(attention),
                    "attention": dataclasses.asdict(attention),
                    "input": entry,
                },
                f,
                ensure_ascii=False,
            )
        os.replace(tmp, path)
    except Exception:
        if not _dump_failed:
            _dump_failed = True
            print("tk_probe: 写 probe.json 失败", file=sys.stderr)
            traceback.print_exc()
    if not closed:
        root.after(300, lambda: _dump(root))


def _widgets(root):
    """
    读取可见命令按钮的窗口内坐标（各按钮首字符中心）与输入框中心坐标
    参数：
        root (tkinter.Misc): Tk 根窗口
    返回：
        tuple[dict[str, list[int]], list[int]]: `(buttons, entry)` 二元组
    """
    tb = _frontend.window.textbox
    ox, oy = (
        tb.winfo_rootx() - root.winfo_rootx(),
        tb.winfo_rooty() - root.winfo_rooty(),
    )
    buttons = {}
    for cmd_number, tag in list(_frontend.renderer.cmd_tag_map.items()):
        rng = tb.tag_ranges(tag)
        if not rng:
            continue
        # 首字符必在该按钮 tag 内，点它一定触发；范围尾端在换行时会跑到很靠右
        bbox = tb.bbox(rng[0])
        if not bbox:
            continue
        x, y, w, h = bbox
        buttons[str(cmd_number)] = [
            ox + x + max(w // 2, 4),
            oy + y + h // 2,
        ]
    box = _frontend.window.inputbox
    entry = [
        box.winfo_rootx() - root.winfo_rootx() + box.winfo_width() // 2,
        box.winfo_rooty() - root.winfo_rooty() + box.winfo_height() // 2,
    ]
    return buttons, entry


_real_mainloop = tkinter.Misc.mainloop


def _mainloop(self, *args, **kwargs):
    """
    进入 Tk 主循环前挂上探针
    参数：
        self (tkinter.Misc): Tk 根窗口
    返回：
        原 mainloop 的返回值
    """
    self.after(600, lambda: _dump(self))
    return _real_mainloop(self, *args, **kwargs)


def _on_load(name, record):
    """
    在模块加载完成后调用一次回调：若已在 sys.modules 中则立即调用，
    否则向 sys.meta_path 首位插入一次性 _ModuleHook 等待加载完成
    参数：
        name (str): 目标模块全名
        record (Callable): 模块加载完成后执行的回调
    """
    module = sys.modules.get(name)
    if module is None:
        sys.meta_path.insert(0, _ModuleHook(name, record))
    else:
        record(module)


def seed_all(seed):
    """
    统一设定 random、numpy.random 与 player_pick.ui_random 的随机种子，
    使同种子启动在借书、烹饪答题、公务事件选项、地图提示和五子棋等界面
    呈现一致内容；ui_random 在模块加载完成或已加载时立即设种
    参数：
        seed (int): 随机种子
    """
    random.seed(seed)
    numpy.random.seed(seed)
    _on_load(
        "Script.Modules.tk_ui.player_pick", lambda m: m.ui_random.seed(seed)
    )


if __name__ == "__main__":
    _on_load("Script.Frontend.Tk.app", _record_frontend)
    tkinter.Misc.mainloop = _mainloop
    seed_all(int(os.environ["ERARK_SEED"]))
    sys.path.insert(0, str(Path.cwd()))
    runpy.run_path("game.py", run_name="__main__")
