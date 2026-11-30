#!/usr/bin/env python3
# -*- coding: UTF-8 -*-
"""
tk_probe.py 单元测试：验证 `probe.json` 随注意力投影输出的
`awaiting`、`attention`、`buttons` 与 `input`，以及 `run` 包装器写出的
关闭快照，不启动游戏

用法（在仓库根目录运行）：
    python3 -m unittest tools.verify.test_tk_probe
"""

import ast
import importlib.util
import json
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest import mock

from Script.Frontend.Tk.gate import InputGate
from Script.Protocol import AttentionProjection
from tools.verify import tk_probe

ROOT = pathlib.Path(__file__).resolve().parents[2]
"""仓库根目录路径。"""


def widget(x: int, y: int, width: int = 0, height: int = 0) -> SimpleNamespace:
    """
    构造固定根坐标与尺寸的替身控件，用于代替真实 Tk 控件计算相对坐标
    参数：x、y (int) 控件左上角根坐标；width、height (int) 控件宽高，默认 0
    返回：SimpleNamespace 提供 winfo_rootx/y 与 winfo_width/height 的替身对象
    """
    return SimpleNamespace(
        winfo_rootx=lambda: x,
        winfo_rooty=lambda: y,
        winfo_width=lambda: width,
        winfo_height=lambda: height,
    )


class TkProbeAttention(unittest.TestCase):
    """用替身前端与临时目录调用 tk_probe._dump，验证探针输出与注意力投影一致"""

    def dump(self, attention: AttentionProjection) -> tuple[dict, bool]:
        """
        以替身前端和给定投影调用一次 tk_probe._dump，返回读回结果及是否续排
        参数：attention (AttentionProjection) 挂在替身前端上的注意力投影
        返回：tuple[dict, bool] `(probe 字典, _dump 是否再次安排了定时器)`
        """
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        path = pathlib.Path(tmpdir.name) / "probe.json"
        textbox = widget(10, 20)
        textbox.tag_ranges = lambda tag: ("1.0", "1.4")
        textbox.bbox = lambda index: (5, 6, 8, 10)
        frontend = SimpleNamespace(
            attention=attention,
            window=SimpleNamespace(
                textbox=textbox, inputbox=widget(10, 500, 200, 40)
            ),
            renderer=SimpleNamespace(cmd_tag_map={"1": "cmd-1"}),
        )
        root = widget(0, 0)
        root.after = mock.Mock()
        with (
            mock.patch.dict(os.environ, {"ERARK_PROBE_JSON": str(path)}),
            mock.patch.object(tk_probe, "_frontend", frontend),
        ):
            tk_probe._dump(root)
        probe = json.loads(path.read_text(encoding="utf-8"))
        return probe, root.after.called

    def test_awaiting_follows_the_published_request(self) -> None:
        """
        覆盖选择、文本、等待、`hold_page`、flowing 与 closed 投影，断言 `hold_page` 映射为 `"wait"`。
        非关闭态核对控件坐标与续排，closed 态核对 buttons 为 `{}`、input 为 None 且停止续排。
        """
        cases = [
            (
                AttentionProjection(
                    3, "awaiting_backend", "choose", 1, ("0", "1")
                ),
                ["0", "1"],
            ),
            (
                AttentionProjection(
                    4, "awaiting_backend", "text", 1, ("text",)
                ),
                "text",
            ),
            (
                AttentionProjection(
                    5, "awaiting_backend", "wait", 1, ("continue",)
                ),
                "wait",
            ),
            (
                AttentionProjection(8, "hold_page", None, 1, ("continue",)),
                "wait",
            ),
            (AttentionProjection(6, "flowing", None, 2, ()), None),
            (AttentionProjection(7, "closed", None, 2, ()), None),
        ]
        for attention, awaiting in cases:
            with self.subTest(attention):
                probe, rescheduled = self.dump(attention)
                self.assertEqual(probe["awaiting"], awaiting)
                self.assertEqual(
                    probe["attention"],
                    {
                        "version": attention.version,
                        "attention": attention.attention,
                        "request_kind": attention.request_kind,
                        "seq": attention.seq,
                        "actions": list(attention.actions),
                    },
                )
                expected = (
                    ({}, None, False)
                    if attention.attention == "closed"
                    else ({"1": [19, 31]}, [110, 520], True)
                )
                self.assertEqual(
                    (probe["buttons"], probe["input"], rescheduled), expected
                )


class TkProbeClosedSnapshot(unittest.TestCase):
    """用替身应用模块调用 tk_probe._record_frontend，验证 run 包装器写出关闭快照的时机与边界"""

    CLOSED = AttentionProjection(4, "closed", None, 1, ())
    """替身前端关闭后展示的终态注意力投影样本。"""

    def record(self, finish: Callable[[Any], None]) -> tuple[pathlib.Path, Any]:
        """
        构造替身应用模块（含调用 finish 的前端类与 InputGate 子类），将 ERARK_PROBE_JSON
        指向临时文件并执行 tk_probe._record_frontend
        参数：finish (Callable[[Any], None]) 替身前端 run 内执行的回调
        返回：tuple[pathlib.Path, Any] `(probe.json 临时路径, 包装后的替身应用模块)`
        """
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        path = pathlib.Path(tmpdir.name) / "probe.json"
        self.enterContext(
            mock.patch.dict(os.environ, {"ERARK_PROBE_JSON": str(path)})
        )
        self.enterContext(mock.patch.object(tk_probe, "_frontend", None))

        class Frontend:
            attention = AttentionProjection(
                3, "awaiting_backend", "choose", 1, ("1",)
            )

            def run(self) -> None:
                finish(self)

        app = SimpleNamespace(
            TkFrontend=Frontend, InputGate=type("Gate", (InputGate,), {})
        )
        tk_probe._record_frontend(app)
        return path, app

    def test_run_writes_one_closed_snapshot(self) -> None:
        """
        断言前端关闭后无论 run 正常返回还是抛出异常，probe.json 均写出关闭快照
        （awaiting 与 input 为 null、buttons 为 {}、attention 等于投影）。
        """

        def close(frontend: Any) -> None:
            frontend.attention = self.CLOSED

        def close_then_fail(frontend: Any) -> None:
            close(frontend)
            raise RuntimeError("main loop failed after close")

        for finish in (close, close_then_fail):
            with self.subTest(finish.__name__):
                path, app = self.record(finish)
                if finish is close:
                    app.TkFrontend().run()
                else:
                    with self.assertRaises(RuntimeError):
                        app.TkFrontend().run()
                probe = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(
                    [probe[name] for name in ("awaiting", "buttons", "input")],
                    [None, {}, None],
                )
                self.assertEqual(
                    probe["attention"],
                    {
                        "version": 4,
                        "attention": "closed",
                        "request_kind": None,
                        "seq": 1,
                        "actions": [],
                    },
                )

    def test_no_snapshot_without_a_closed_frontend(self) -> None:
        """断言关闭无关 InputGate 或前端仍开启时结束 run，均不会写出 probe.json。"""
        path, app = self.record(lambda frontend: None)
        gate = app.InputGate(1)
        gate.close()
        self.assertEqual(gate.attention.attention, "closed")
        app.TkFrontend().run()
        self.assertFalse(path.exists())


def members(path: pathlib.Path, name: str) -> set[str]:
    """
    不导入源文件（Tk 应用模块会连带导入受保护模块），
    通过 AST 解析指定类的方法名及类内所有 `self.<attr>` 赋值属性名
    参数：
        path (pathlib.Path): 待解析的 Python 源文件路径
        name (str): 目标类名
    返回：
        set[str]: 类方法名与 `self` 赋值属性名的集合
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name
    )
    found = {
        n.name
        for n in node.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for n in ast.walk(node):
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, ast.AnnAssign):
            targets = [n.target]
        else:
            continue
        found |= {
            t.attr
            for t in targets
            if isinstance(t, ast.Attribute)
            and isinstance(t.value, ast.Name)
            and t.value.id == "self"
        }
    return found


class TkProbeFrontendPaths(unittest.TestCase):
    """静态检查 Tk 前端仍保留 tk_probe 读取的全部模块路径与成员名"""

    READS = {
        ("app.py", "TkFrontend"): {"run", "attention", "window", "renderer"},
        ("window.py", "Window"): {"textbox", "inputbox"},
        ("render.py", "Renderer"): {"cmd_tag_map"},
    }
    """探针读取的 Tk 前端 `(源文件, 类名)` 到所需方法与属性名集合的映射。"""

    def test_frontend_keeps_every_path_the_probe_reads(self) -> None:
        """
        断言钩子目标模块 `Script.Frontend.Tk.app` 存在，
        且前端各源文件类仍包含 `READS` 所列的全部成员名。
        """
        folder = ROOT / "Script" / "Frontend" / "Tk"
        self.assertIsNotNone(importlib.util.find_spec("Script.Frontend.Tk.app"))
        for (file, name), reads in self.READS.items():
            with self.subTest(name):
                self.assertLessEqual(reads, members(folder / file, name))


class TkProbeSeed(unittest.TestCase):
    """通过子进程验证 tk_probe.seed_all 对 player_pick.ui_random 的设种效果"""

    SEED = 20260719
    """tk_game.py 默认使用的随机种子。"""

    def draws(self, steps: str) -> list[float]:
        """
        在子 Python 进程中执行给定语句，返回三次 `ui_random.random()` 抽样值
        参数：steps (str) 导入并调用设种函数的代码片段
        返回：list[float] 三次随机浮点结果列表
        """
        code = (
            f"import json, sys\nsys.path.insert(0, {str(ROOT)!r})\n"
            f"from tools.verify import tk_probe\n{steps}\n"
            "print(json.dumps([player_pick.ui_random.random() for _ in range(3)]))"
        )
        child = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        return json.loads(child.stdout.splitlines()[-1])

    def test_seed_all_seeds_ui_random(self) -> None:
        """
        断言先设种再导入与先导入再设种两种顺序下，
        `ui_random` 的前三次抽样均与 `random.Random(SEED)` 一致。
        """
        expected = random.Random(self.SEED)
        expected_draws = [expected.random() for _ in range(3)]
        load = "from Script.Modules.tk_ui import player_pick"
        seed = f"tk_probe.seed_all({self.SEED})"
        for name, steps in (
            ("seed then import", f"{seed}\n{load}"),
            ("import then seed", f"{load}\n{seed}"),
        ):
            with self.subTest(name):
                self.assertEqual(self.draws(steps), expected_draws)


if __name__ == "__main__":
    unittest.main()
