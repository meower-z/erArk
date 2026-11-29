#!/usr/bin/env python3
# -*- coding: UTF-8 -*-
"""
tk.py 等待判据时间线单元测试：用假时钟经 `tk.main()` 回放实测探针序列
（存档翻页、读档、截图与关闭），验证稳定等待逻辑，不启动游戏

用法（在仓库根目录运行）：
    python3 -m unittest tools.verify.test_tk_wait
"""

import contextlib
import io
import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any
from unittest import mock

from tools.verify import tk

PAGE_BUTTONS = {"10": [260, 704], "11": [1460, 704], "返回": [900, 731]}
"""存档列表页的可见按钮坐标样本。"""
CONFIRM_BUTTONS = {"0": [9, 944], "1": [9, 971], "2": [9, 864]}
"""读档确认页的可见按钮坐标样本。"""
SCENE_BUTTONS = {"日常": [80, 600], "1001": [80, 640], "999": [400, 120]}
"""主场景页面的可见按钮坐标样本。"""
PAGE_KEYS = ["auto", *map(str, range(12)), "返回"]
"""存档列表页等待输入的选项键列表样本。"""


def probe(
    ts: float,
    version: int,
    seq: int,
    awaiting: list[str] | None,
    buttons: dict[str, list[int]],
) -> dict[str, Any]:
    """
    构造一条探针快照：awaiting 为列表时为已就绪选择态，None 时为 flowing 态
    参数：
        ts (float): 探针写入时间戳
        version (int): 注意力投影版本号
        seq (int): 前端已接受的应答计数
        awaiting (list[str] | None): 当前等待的选项键列表，或 None
        buttons (dict[str, list[int]]): 可见按钮坐标映射
    返回：
        dict[str, Any]: 符合探针格式的快照字典
    """
    armed = awaiting is not None
    return {
        "ts": ts,
        "buttons": buttons,
        "awaiting": awaiting,
        "attention": {
            "version": version,
            "attention": "awaiting_backend" if armed else "flowing",
            "request_kind": "choose" if armed else None,
            "seq": seq,
            "actions": awaiting or [],
        },
        "input": [619, 1066],
    }


class TkWaitTimeline(unittest.TestCase):
    """用假时钟与预设探针序列回放 tk.main()，验证各类等待与截帧时机"""

    def setUp(self) -> None:
        """
        准备临时目录与替身状态，替换时钟、探针读取、xdotool、截帧与状态加载
        参数：无
        返回：None
        """
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.state = {"out": tmpdir.name, "window": "11", "display": ":51"}
        self.clock = [0.0]
        self.dumps: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []
        fake_time = mock.Mock(
            monotonic=lambda: self.clock[0],
            sleep=self.sleep,
            strftime=time.strftime,
        )
        for patch in (
            mock.patch.object(tk, "time", fake_time),
            mock.patch.object(tk, "read_probe", self.read_probe),
            mock.patch.object(tk, "xdo", return_value=""),
            mock.patch.object(tk, "shot", self.shot),
            mock.patch.object(tk, "load_state", return_value=self.state),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.enterContext(patch)

    def sleep(self, seconds: float) -> None:
        """
        替代 time.sleep，仅推进假时钟而不实际等待
        参数：seconds (float) 请求等待的秒数
        返回：None
        """
        self.clock[0] += seconds

    def read_probe(self, state: dict) -> dict[str, Any]:
        """
        返回当前假时钟时刻或之前最新一条预设探针快照
        参数：state (dict) 实例状态
        返回：dict[str, Any] 当前时刻可见的最新探针字典
        """
        return [
            dump for dump in self.dumps if dump["ts"] <= self.clock[0] + 1e-9
        ][-1]

    def shot(self, state: dict, label: str) -> pathlib.Path:
        """
        替代 tk.shot，记录截帧时刻的探针快照并返回假帧路径
        参数：state (dict) 实例状态；label (str) 帧文件名标签
        返回：pathlib.Path 假帧文件名路径
        """
        self.frames.append(self.read_probe(state))
        return pathlib.Path(f"{len(self.frames):03d}-{label}.png")

    def run_tk(self, *argv: str) -> None:
        """
        以给定命令行参数调用 tk.main()
        参数：argv (str) 传给 tk.py 的子命令与参数
        返回：None
        """
        with mock.patch.object(sys, "argv", ["tk.py", *argv]):
            tk.main()

    def test_same_looking_page_settles_on_the_answer(self) -> None:
        """
        断言翻页后外观相同时，
        在应答计数增长并稳定后即截帧，耗时远低于 CHANGE_LIMIT_S。
        """
        self.dumps = [probe(0.0, 3, 1, PAGE_KEYS, PAGE_BUTTONS)] + [
            probe(0.3 * n, 5, 2, PAGE_KEYS, PAGE_BUTTONS) for n in range(1, 30)
        ]
        self.run_tk("type", "11")
        frame = self.frames[-1]
        self.assertEqual(frame["attention"]["seq"], 2)
        self.assertLess(self.clock[0], 1.0)

    def test_load_settles_on_the_main_scene(self) -> None:
        """
        断言读档确认后历经约 3 秒 flowing（旧按钮、空界面、未就绪主场景），
        仅在主场景输入就绪并稳定后才截帧。
        """
        flowing = [probe(0.3, 14, 7, None, CONFIRM_BUTTONS)]
        flowing += [probe(0.3 * n, 14, 7, None, {}) for n in range(2, 9)]
        flowing.append(probe(2.74, 14, 7, None, SCENE_BUTTONS))
        scene = [
            probe(3.05 + 0.3 * n, 15, 7, list(SCENE_BUTTONS), SCENE_BUTTONS)
            for n in range(20)
        ]
        self.dumps = [
            probe(0.0, 13, 6, ["0", "1"], CONFIRM_BUTTONS),
            *flowing,
            *scene,
        ]
        self.run_tk("type", "0")
        frame = self.frames[-1]
        self.assertEqual(frame["attention"]["version"], 15)
        self.assertGreaterEqual(self.clock[0], 3.35)
        self.assertLess(self.clock[0], 3.6)

    def test_shot_of_a_still_prompt_needs_no_change(self) -> None:
        """
        断言静止等待输入时执行 shot 无需界面变化，
        读到两次写出后即截帧返回。
        """
        self.dumps = [
            probe(0.3 * n, 15, 7, list(SCENE_BUTTONS), SCENE_BUTTONS)
            for n in range(30)
        ]
        self.run_tk("shot")
        frame = self.frames[-1]
        self.assertEqual(frame["attention"]["version"], 15)
        self.assertLess(self.clock[0], 1.0)

    def test_closed_after_the_answer_returns_at_once(self) -> None:
        """断言点击后读到关闭快照时立即返回且不截帧。"""
        closed = {
            **probe(0.3, 14, 1, None, {}),
            "input": None,
            "attention": {
                "version": 14,
                "attention": "closed",
                "request_kind": None,
                "seq": 1,
                "actions": [],
            },
        }
        self.dumps = [probe(0.0, 13, 1, ["4"], {"4": [9, 544]}), closed]
        self.run_tk("click", "4")
        self.assertEqual(self.frames, [])
        self.assertAlmostEqual(self.clock[0], 0.3)


if __name__ == "__main__":
    unittest.main()
