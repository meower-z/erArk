# -*- coding: UTF-8 -*-
"""
快速层：不启动游戏的单元测试，在专属 FastWorld 上运行
=====================================================
在仓库根目录运行 pytest tests/fast。测试继承 tests.fast.base.FastTestCase。

导入本包时先装导入拦截，再载入跳过口上表与角色模板的 FastWorld，随后安装禁全量载入护栏。
本包先于包内测试模块执行，测试模块可在顶部直接导入游戏模块。

快速层禁止导入 FORBIDDEN 中的三个模块，首次导入抛 FastLayerImportError；
同时禁止全量调用 game_config.init()、载入口上表或批量载入 359 个角色模板，触发抛 FastLayerFullLoadError。
"""

import functools
import importlib.abc
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence
    from types import ModuleType

FORBIDDEN = frozenset(
    {
        "Script.Core.image_catalog",
        "Script.Frontend.Tk.image_cache",
        "Script.Core.game_init",
    }
)
""" 快速层不能导入的模块 """

FORBIDDEN_TALK_LOADERS = frozenset({"load_talk", "load_talk_common"})
""" 快速层禁止载入的完整口上配置载入函数名 """


class FastLayerImportError(ImportError):
    """快速层的测试导入了 FORBIDDEN 中的模块"""


class FastLayerFullLoadError(RuntimeError):
    """快速层的测试触发了全量配置、完整口上表或全量角色模板载入"""


class FastLayerImportGuard(importlib.abc.MetaPathFinder):
    """导入 FORBIDDEN 中的模块时抛 FastLayerImportError；本身不负责查找模块"""

    def find_spec(
        self,
        fullname: str,
        path: "Sequence[str] | None",
        target: "ModuleType | None" = None,
    ) -> None:
        """
        受禁模块抛错，其他模块交给后面的查找器
        Keyword arguments:
        fullname -- 模块全名
        path -- 由导入系统传入，不使用
        target -- 由导入系统传入，不使用
        Return arguments:
        None -- 让导入系统继续用其他查找器
        """
        if fullname in FORBIDDEN:
            raise FastLayerImportError(
                f"快速层不能导入 {fullname}：导入它的测试要启动游戏，应放进慢速层（导入链见下方回溯）",
                name=fullname,
            )
        return None


if not any(
    isinstance(finder, FastLayerImportGuard) for finder in sys.meta_path
):
    sys.meta_path.insert(0, FastLayerImportGuard())


_full_load_guard_installed = False
""" 本进程是否已安装快速层禁全量载入护栏 """


def _install_no_full_load_guard() -> None:
    """在快速层安装禁全量载入护栏，拦截全量配置、完整口上表与 359 角色模板载入"""
    global _full_load_guard_installed
    if _full_load_guard_installed:
        return
    from Script.Config import character_config, game_config

    orig_init = game_config.init
    orig_load_talk = game_config.load_talk
    orig_load_talk_common = game_config.load_talk_common
    orig_reload_talk = game_config.reload_talk_data
    orig_init_tem = character_config.init_character_tem_data

    @functools.wraps(orig_load_talk)
    def guarded_load_talk() -> None:
        """拦截快速层直接载入完整角色口上表"""
        raise FastLayerFullLoadError(
            "快速层禁止载入完整角色口上表（game_config.load_talk）：请改用合成口上（tests/talk_rows.py），或将测试移至 tests/slow"
        )

    @functools.wraps(orig_load_talk_common)
    def guarded_load_talk_common() -> None:
        """拦截快速层直接载入完整通用口上表"""
        raise FastLayerFullLoadError(
            "快速层禁止载入完整通用口上表（game_config.load_talk_common）：请改用合成口上（tests/talk_rows.py），或将测试移至 tests/slow"
        )

    @functools.wraps(orig_reload_talk)
    def guarded_reload_talk_data() -> None:
        """拦截快速层重载完整口上表"""
        raise FastLayerFullLoadError(
            "快速层禁止重载完整口上表（game_config.reload_talk_data）：请改用合成口上（tests/talk_rows.py），或将测试移至 tests/slow"
        )

    @functools.wraps(orig_init_tem)
    def guarded_init_character_tem_data() -> None:
        """拦截快速层批量载入全部 359 个真实角色模板"""
        raise FastLayerFullLoadError(
            "快速层禁止批量载入全部 359 个角色模板（character_config.init_character_tem_data）：请改用合成模板（tests/npc_templates.py），或将测试移至 tests/slow"
        )

    forbidden_loaders = frozenset(
        {
            orig_load_talk,
            orig_load_talk_common,
            guarded_load_talk,
            guarded_load_talk_common,
        }
    )

    @functools.wraps(orig_init)
    def guarded_init(
        tables: "Collection[Callable[[], None]] | None" = None,
    ) -> None:
        """拦截快速层无参全量初始化或显式点名口上表的 game_config.init 调用"""
        if tables is None:
            raise FastLayerFullLoadError(
                "快速层禁止无参全量调用 game_config.init()：请显式传入非口上配置表集合，需要完整口上的测试应移至 tests/slow"
            )
        chosen = tuple(tables)
        blocked = sorted(
            {
                getattr(loader, "__name__", repr(loader))
                for loader in chosen
                if loader in forbidden_loaders
                or getattr(loader, "__name__", "") in FORBIDDEN_TALK_LOADERS
            }
        )
        if blocked:
            raise FastLayerFullLoadError(
                f"快速层禁止经 game_config.init 载入完整口上表（{', '.join(blocked)}）：请改用合成口上（tests/talk_rows.py），或将测试移至 tests/slow"
            )
        orig_init(chosen)

    game_config.init = guarded_init
    game_config.load_talk = guarded_load_talk
    game_config.load_talk_common = guarded_load_talk_common
    game_config.reload_talk_data = guarded_reload_talk_data
    guarded = {
        orig_load_talk: guarded_load_talk,
        orig_load_talk_common: guarded_load_talk_common,
    }
    game_config.LOADERS = tuple(
        guarded.get(loader, loader) for loader in game_config.LOADERS
    )
    character_config.init_character_tem_data = guarded_init_character_tem_data
    _full_load_guard_installed = True


from tests.world import MinimalWorld  # noqa: E402


class FastWorld(MinimalWorld):
    """快速层的小世界：不载入口上表与 359 个角色模板，其余同 MinimalWorld"""

    def _load_config(self) -> None:
        """载入口上表以外的全部配置表，不载入角色模板"""
        from Script.Config import game_config

        game_config.init(
            tuple(
                loader
                for loader in game_config.LOADERS
                if loader.__name__ not in FORBIDDEN_TALK_LOADERS
            )
        )


WORLD = FastWorld.load()
""" 本进程的快速层小世界 """
_install_no_full_load_guard()
