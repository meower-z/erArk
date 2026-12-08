"""
静态检查日志无界面与读档解耦测试
================================
本测试模块在独立子进程中验证静态检查日志的无界面运行与读档复位不再导入静态检查包。
CheckLogUiFreeTest 在启用默认导入拦截的子进程中运行 check_log，验证其未触碰受拦截模块并写出含末尾 10 条
输入的日志。SaveLoadDecoupledFromStaticCheckTest 在仅拦截 plugins.game_state_invariant_check 的子进程中运行读档复位流程，
验证默认设置及旧设置残留键 14 下，读档复位均不会加载或尝试导入该插件包。
"""

from typing import Any, cast

from Script.Config import game_config
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

CHILD_LOG = """
import os
import tempfile

home = os.getcwd()
with tempfile.TemporaryDirectory() as folder:
    os.chdir(folder)
    try:
        from Script.Core import input_cache
        from plugins.game_state_invariant_check import check_log
        from plugins.game_state_invariant_check.check_registry import (
            CheckFailure,
        )
        from tests import kernel_data
        from tests.world import start_time

        kernel_data.reset_clock(start_time(), {})
        input_cache.input_cache[:] = [str(i) for i in range(12)]
        payload["recent"] = check_log._build_recent_input_text()
        failure = CheckFailure("UIFREE-01", "ui-free", "failed", [])
        payload["written"] = check_log.write_error_log([failure])
        with open(check_log.LOG_PATH, encoding="utf-8") as log:
            payload["log"] = log.read().splitlines()
    finally:
        os.chdir(home)
"""
"""在无界面子进程切入临时目录后再导入模块、写 12 条输入并调用 check_log.write_error_log 回传结果的片段。"""
CHILD_LOAD_RESET = """
import sys
from unittest import mock

from Script.Config import normal_config
from Script.Core import save_handle
from Script.Design import character_behavior
from Script.Kernel import core
from Script.Modules import backend_load_order
from Script.Modules.domains import facility
from Script.Modules.gameplay_resolution import actions
from Script.Modules.save_load import reset

settings = normal_config.system_setting.base_setting
base = core.GameState(
    0,
    data=core.frozen_data(
        {
            facility.LEVEL: {
                str(cid): 1 for cid, _, _ in facility.LINE_LEVELS
            }
        }
    ),
)
with (
    mock.patch.dict(reset._frontend, {"panel": lambda new, _why: new}),
    mock.patch.object(save_handle, "install_save", lambda *_a: None),
    mock.patch.object(save_handle, "exact_stats", lambda *_a: None),
    mock.patch.object(actions, "project", lambda new: new),
    mock.patch.object(character_behavior, "settle_player_target", lambda: None),
):
    core.load(backend_load_order.BACKEND_LOAD_ORDER)
    settings.pop(14, None)
    core.reset_state(base, {"cause": "load", "save": "1"})
    payload["default"] = sorted(
        name
        for name in sys.modules
        if name == "plugins.game_state_invariant_check"
        or name.startswith("plugins.game_state_invariant_check.")
    )
    settings[14] = 1
    core.reset_state(base, {"cause": "load", "save": "1"})
    payload["legacy_key_14"] = sorted(
        name
        for name in sys.modules
        if name == "plugins.game_state_invariant_check"
        or name.startswith("plugins.game_state_invariant_check.")
    )
"""
"""在拦截 plugins.game_state_invariant_check 的子进程中分别以默认设置与残留旧键 14 运行读档复位的代码片段。"""


CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_talent_type_data,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class CheckLogUiFreeTest(FastTestCase):
    """check_log 的无界面子进程运行测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        """在默认拦截规则的无界面子进程中执行 CHILD_LOG 并缓存结果。子进程失败时抛出 RuntimeError。"""
        super().setUpClass()
        cls.child = run_ui_free(CHILD_LOG, boot=CHILD_TABLES)
        cls.payload = cast(dict[str, Any], cls.child.payload)

    def test_no_blocked_module_loaded(self) -> None:
        """断言子进程未加载也未尝试导入任何受拦截模块。"""
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))

    def test_log_entry_carries_last_ten_inputs(self) -> None:
        """断言最近输入文本取末尾 10 条，write_error_log 返回 True，且日志包含该输入行与 UIFREE-01 失败行。"""
        recent = str([str(i) for i in range(2, 12)])
        self.assertEqual(self.payload["recent"], recent)
        self.assertTrue(self.payload["written"])
        log = self.payload["log"]
        self.assertIn(f"最近输入(input_cache 末尾10条): {recent}", log)
        self.assertTrue(
            any("[UIFREE-01] ui-free: failed" in line for line in log)
        )


class SaveLoadDecoupledFromStaticCheckTest(FastTestCase):
    """读档复位与 plugins.game_state_invariant_check 完全解耦的子进程测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        """在仅拦截 plugins.game_state_invariant_check 的子进程中执行 CHILD_LOAD_RESET 并缓存结果。"""
        super().setUpClass()
        cls.child = run_ui_free(
            CHILD_LOAD_RESET,
            blocked=frozenset({"plugins.game_state_invariant_check"}),
        )
        cls.payload = cast(dict[str, Any], cls.child.payload)

    def test_default_settings_leave_package_unloaded(self) -> None:
        """断言默认设置下读档复位未加载也未尝试导入任何 plugins.game_state_invariant_check 模块。"""
        self.assertEqual(self.payload["default"], [])
        self.assertEqual(self.child.loaded, [])
        self.assertEqual(self.child.attempted, [])

    def test_legacy_key_14_leaves_package_unloaded(self) -> None:
        """断言旧设置残留键 14 时读档复位同样不导入 plugins.game_state_invariant_check。"""
        self.assertEqual(self.payload["legacy_key_14"], [])
        self.assertEqual(self.child.loaded, [])
        self.assertEqual(self.child.attempted, [])
