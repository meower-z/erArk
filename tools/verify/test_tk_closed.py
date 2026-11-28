#!/usr/bin/env python3
# -*- coding: UTF-8 -*-
"""
tk.py 关闭快照处理单元测试：验证探针报告游戏窗口已关闭时的判断、
等待、日志收尾、动作拒绝以及 keys 与 doctor 输出，不启动游戏

用法（在仓库根目录运行）：
    python3 -m unittest tools.verify.test_tk_closed
"""

import contextlib
import io
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

from tools.verify import tk

OPEN = {
    "ts": 1.0,
    "buttons": {"1": [9, 544]},
    "awaiting": ["1"],
    "attention": {
        "version": 3,
        "attention": "awaiting_backend",
        "request_kind": "choose",
        "seq": 1,
        "actions": ["1"],
    },
    "input": [619, 1066],
}
"""选项请求就绪时写出的探针快照样本。"""
CLOSED = {
    "ts": 2.0,
    "buttons": {},
    "awaiting": None,
    "attention": {
        "version": 4,
        "attention": "closed",
        "request_kind": None,
        "seq": 1,
        "actions": [],
    },
    "input": None,
}
"""游戏窗口关闭后写出的终态探针快照样本。"""
READ_PROBE = tk.read_probe
"""测试替换 `tk.read_probe` 前保留的原始探针读取函数。"""


class TkClosedProbe(unittest.TestCase):
    """替换时钟、探针读取与外部命令，验证 tk.py 面对关闭快照时的全部处理分支"""

    def setUp(self) -> None:
        """
        准备临时目录与替身状态，替换时钟、read_probe、xdo、shot 与 load_state 并捕获标准输出
        参数：无
        返回：None
        """
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.out = pathlib.Path(tmpdir.name)
        self.state = {"out": tmpdir.name, "window": "11", "display": ":51"}
        self.clock = [0.0]
        self.xdo_calls: list[tuple[str, ...]] = []
        self.stdout = io.StringIO()
        fake_time = mock.Mock(
            monotonic=lambda: self.clock[0],
            sleep=self.sleep,
            strftime=time.strftime,
            time=lambda: 2.0,
        )
        for patch in (
            mock.patch.object(tk, "time", fake_time),
            mock.patch.object(tk, "read_probe", return_value=CLOSED),
            mock.patch.object(tk, "xdo", self.xdo),
            mock.patch.object(
                tk,
                "shot",
                side_effect=AssertionError("shot of a closed window"),
            ),
            mock.patch.object(tk, "load_state", return_value=self.state),
            contextlib.redirect_stdout(self.stdout),
        ):
            self.enterContext(patch)

    def sleep(self, seconds: float) -> None:
        """
        替代 time.sleep，仅推进假时钟而不实际等待
        参数：seconds (float) 请求等待的秒数
        返回：None
        """
        self.clock[0] += seconds

    def xdo(self, state: dict, *args: str) -> str:
        """
        替代 tk.xdo，记录调用参数而不运行 xdotool
        参数：state (dict) 实例状态；args (str) 传入的 xdotool 参数
        返回：str 空字符串
        """
        self.xdo_calls.append(args)
        return ""

    def test_is_closed(self) -> None:
        """
        断言 is_closed 仅对关闭快照返回 True，对开启态、attention 为 null 或
        读不到的探针文件均返回 False。
        """
        unreadable = READ_PROBE({"probe": str(self.out / "missing.json")})
        self.assertTrue(tk.is_closed(CLOSED))
        for probe in (OPEN, {**CLOSED, "attention": None}, unreadable):
            self.assertFalse(tk.is_closed(probe))

    def test_wait_returns_at_once(self) -> None:
        """断言探针已为关闭态时 wait_for_probe_change 立即返回，不触发等待休眠。"""
        tk.wait_for_probe_change(self.state, OPEN)
        self.assertEqual(self.clock[0], 0.0)

    def test_act_logs_closed_without_a_frame(self) -> None:
        """断言探针已关闭时 act 在 actions.log 记入动作描述与 closed、不截帧并输出已关闭提示。"""
        tk.act(self.state, "click 4 at [9, 544]", "click-4", OPEN)
        lines = (self.out / "actions.log").read_text(encoding="utf-8")
        self.assertEqual(
            [line.split("\t")[1:] for line in lines.splitlines()],
            [["click 4 at [9, 544]", "closed"]],
        )
        self.assertIn("已关闭", self.stdout.getvalue())
        self.assertLess(self.clock[0], tk.CHANGE_LIMIT_S)

    def test_actions_refused_once_closed(self) -> None:
        """
        断言探针已关闭时 advance、click、type、scroll 与 shot 均带已关闭提示退出，
        不调用 xdotool 也不进入 act。
        """
        for argv in (
            ["advance"],
            ["click", "1"],
            ["type", "1"],
            ["scroll", "down"],
            ["shot"],
        ):
            with (
                self.subTest(argv),
                mock.patch.object(sys, "argv", ["tk.py", *argv]),
                mock.patch.object(tk, "act") as act,
            ):
                with self.assertRaises(SystemExit) as stop:
                    tk.main()
                self.assertIn("已关闭", str(stop.exception.code))
                act.assert_not_called()
        self.assertEqual(self.xdo_calls, [])

    def test_keys_and_doctor_report_closed(self) -> None:
        """断言探针已关闭时 keys 打印已关闭状态，doctor 返回 False 且全程不调用 xdotool。"""
        with mock.patch.object(sys, "argv", ["tk.py", "keys"]):
            tk.main()
        self.assertIn("已关闭", self.stdout.getvalue())
        self.assertFalse(tk.doctor(self.state))
        self.assertEqual(self.xdo_calls, [])


if __name__ == "__main__":
    unittest.main()
