# -*- coding: UTF-8 -*-
"""
静态检查可选插件登记、零导入、生命周期与钩子顺序快速测试
====================================================
覆盖内置清单登记、与 player_reactions/player_hook 的相对顺序、未启用零导入、
启用后无界面后端运行、重复进出对局零线程泄漏、待续转换拦截跳过 before_pick 及钩子异常隔离。
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
from types import ModuleType
from typing import Any, cast
from unittest import mock

from immutables import Map

from Script.Design import game_time
from Script.Kernel import core
from Script.Modules import backend_load_order, load_order, plugins
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import actions, player_reactions
from Script.Modules.plugins import PluginSelection, PluginSession, PluginStore
from plugins.game_state_invariant_check import check_log, plugin as sc_plugin
from plugins.game_state_invariant_check.worker import CheckTask
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import BLOCKED, run_ui_free
from tests.world import start_time

PLUGIN_ID = "game_state_invariant_check"
PLUGIN_PACKAGE = "plugins.game_state_invariant_check"
PLUGIN_MODULE = "plugins.game_state_invariant_check.plugin"
PLAYER_REACTIONS_MODULE = "Script.Modules.gameplay_resolution.player_reactions"

BASE_CLOCK = game_time.minutes(start_time())

UNSELECTED_SCRIPT = """
import sys, tempfile
from pathlib import Path
from types import ModuleType
from Script.Modules import plugins

spec = plugins.REGISTRY.get("game_state_invariant_check")
assert spec is not None and not spec.default_enabled
assert spec.kind == "tool"
assert spec.modules == ("plugins.game_state_invariant_check.plugin",)
base = (ModuleType("fake.base.unselected"),)
with tempfile.TemporaryDirectory() as tmp:
    sess = plugins.PluginSession(
        registry=plugins.REGISTRY,
        store=plugins.PluginStore(Path(tmp) / "plugins.json"),
    )
    assert sess.assemble(base, plugins.PluginSelection()) == (base, ())
    assert sess.enter_session(base, plugins.PluginSelection()) == ()
    sess.leave_session(base)
payload["plugin_mods"] = [
    n
    for n in sys.modules
    if n == "plugins.game_state_invariant_check"
    or n.startswith("plugins.game_state_invariant_check.")
]
"""

ENABLED_UI_FREE_SCRIPT = """
import tempfile, threading
from pathlib import Path
from immutables import Map
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules import backend_load_order, plugins
from Script.Modules.domains import needs

with tempfile.TemporaryDirectory() as tmp:
    sess = plugins.PluginSession(
        registry=plugins.REGISTRY,
        store=plugins.PluginStore(Path(tmp) / "plugins.json"),
    )
    sel = plugins.PluginSelection(enabled={"game_state_invariant_check": True})
    active = sess.enter_session(
        backend_load_order.BACKEND_LOAD_ORDER,
        sel,
        outer_order=backend_load_order.OUTER_BACKEND_ORDER,
    )
    assert active == ("game_state_invariant_check",)
    from plugins.game_state_invariant_check import plugin as sc

    worker = sc.active_worker()
    assert worker is not None and worker.is_alive()
    clock = game_time.minutes(game_time.CALENDAR_ANCHOR)
    done = core.Action(
        "0", core.idle.name, None, clock, 0,
        status=core.ActionStatus.FINISHED, end_settled=True,
    )
    player = core.Character(
        done,
        core.frozen_data({needs.KEY: {**needs.DEFAULT, "sanity": 100, "hit": 100}}),
    )
    core.reset_state(core.GameState(clock, Map({"0": player}), core.EMPTY_DATA))
    core.step()
    assert core.world().action("0").status is core.ActionStatus.IN_PROGRESS
    assert sc.flush_worker(5.0)
    sess.leave_session(backend_load_order.BACKEND_LOAD_ORDER)
    assert sc.active_worker() is None
payload["leaked"] = [
    t.name for t in threading.enumerate() if t.name == "static-check-worker"
]
"""


def _ready_game(clock: int = 0) -> core.GameState:
    rec = identity._record(identity.Identity(0, name="博士"))
    data = core.frozen_data({identity.KEY: {"0": rec}})
    return core.GameState(BASE_CLOCK + clock, core.EMPTY_CHARACTERS, data)


class StaticCheckPluginSubprocessTest(FastTestCase):
    """验证内置登记清单、未启用零导入与启用后无界面子进程完整会话执行。"""

    def test_autodiscovered_registration_and_unselected_zero_import(
        self,
    ) -> None:
        """自动发现清单默认关闭且标记为 tool；未启用时绝不导入插件包。"""
        spec = plugins.REGISTRY.get(PLUGIN_ID)
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertEqual(
            (
                spec.plugin_id,
                spec.kind,
                spec.default_enabled,
                spec.modules,
            ),
            (
                PLUGIN_ID,
                "tool",
                False,
                (PLUGIN_MODULE,),
            ),
        )
        sel = PluginSelection(enabled={PLUGIN_ID: True})
        outer_names = tuple(
            m.__name__ for m in backend_load_order.OUTER_BACKEND_ORDER
        )
        full_names = plugins.REGISTRY.plan_order(
            [m.__name__ for m in load_order.LOAD_ORDER],
            sel,
            outer_modules=outer_names,
        )
        self.assertLess(
            full_names.index("Script.Modules.tk_ui.player_hook"),
            full_names.index(PLUGIN_MODULE),
        )
        self.assertLess(
            full_names.index(PLUGIN_MODULE),
            full_names.index(
                "Script.Modules.gameplay_resolution.player_reactions"
            ),
        )
        self.assertEqual(full_names[-len(outer_names) :], outer_names)
        backend_names = plugins.REGISTRY.plan_order(
            [m.__name__ for m in backend_load_order.BACKEND_LOAD_ORDER],
            sel,
            outer_modules=outer_names,
        )
        self.assertLess(
            backend_names.index(PLUGIN_MODULE),
            backend_names.index(outer_names[0]),
        )
        self.assertEqual(backend_names[-len(outer_names) :], outer_names)
        child = run_ui_free(
            UNSELECTED_SCRIPT, blocked=frozenset({PLUGIN_PACKAGE})
        )
        self.assertEqual(cast(dict[str, Any], child.payload)["plugin_mods"], [])
        self.assertEqual((child.loaded, child.attempted), ([], []))

    def test_enabled_ui_free_backend_order(self) -> None:
        """启用 game_state_invariant_check 在无界面子进程组装进 BACKEND_LOAD_ORDER 并零泄漏。"""
        child = run_ui_free(
            ENABLED_UI_FREE_SCRIPT, blocked=BLOCKED - {"Script.Settle"}
        )
        self.assertEqual((child.loaded, child.attempted), ([], []))
        self.assertEqual(cast(dict[str, Any], child.payload)["leaked"], [])


class StaticCheckPluginLifecycleTest(FastTestCase):
    """验证可选插件会话开关循环、待续拦截跳过与钩子异常全隔离。"""

    def setUp(self) -> None:
        """重定向日志路径到临时目录，确保测试后卸载插件并恢复基础加载序。"""
        super().setUp()
        self.tmpdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log_path = str(self.tmpdir / "static_check_error.log")
        for attr, val in (
            ("LOG_PATH", log_path),
            ("OLD_LOG_PATH", log_path + ".old"),
            ("SEEN_STATE_PATH", str(self.tmpdir / "static_check_seen.json")),
            ("_seen_check_ids", None),
            ("_log_cap_notice_written", False),
        ):
            self.enterContext(mock.patch.object(check_log, attr, val))
        self.addCleanup(core.load, load_order.LOAD_ORDER)
        self.addCleanup(sc_plugin.on_plugin_unload)

    def test_repeated_toggle_cycles_leak_no_threads(self) -> None:
        """连续 5 轮开关与 enter_session/leave_session 循环后无任何残留工作线程。"""
        store = PluginStore(self.tmpdir / "plugins.json")
        session = PluginSession(registry=plugins.REGISTRY, store=store)
        base = (ModuleType("test.static_check.base_cycle"),)
        on = PluginSelection(enabled={PLUGIN_ID: True})
        off = PluginSelection(enabled={PLUGIN_ID: False})
        for idx in range(5):
            if idx % 2 == 0:
                got = session.enter_session(base, on)
                self.assertEqual(got, (PLUGIN_ID,))
                w = sc_plugin.active_worker()
                self.assertTrue(w is not None and w.is_alive())
            else:
                self.assertEqual(session.enter_session(base, off), ())
                self.assertIsNone(sc_plugin.active_worker())
            session.leave_session(base)
            self.assertIsNone(sc_plugin.active_worker())
        names = [t.name for t in threading.enumerate()]
        self.assertNotIn("static-check-worker", names)

    def test_pending_player_reaction_skips_before_pick(self) -> None:
        """player_reactions 拦截待续强制转换时不触发 before_pick，清空后正常触发。"""
        store = PluginStore(self.tmpdir / "plugins.json")
        session = PluginSession(registry=plugins.REGISTRY, store=store)
        base = (player_reactions,)
        sel = PluginSelection(enabled={PLUGIN_ID: True})
        self.addCleanup(session.leave_session, base)
        session.enter_session(base, sel, outer_order=(player_reactions,))
        submitted: list[CheckTask] = []
        spy_worker = mock.Mock()
        spy_worker.submit.side_effect = submitted.append
        done = core.Action(
            actions.PLAYER,
            core.idle.name,
            None,
            BASE_CLOCK,
            0,
            status=core.ActionStatus.FINISHED,
            end_settled=True,
        )
        player = core.Character(done, core.EMPTY_DATA)
        rec = identity._record(identity.Identity(0, name="博士"))
        ready = core.GameState(
            BASE_CLOCK,
            Map({actions.PLAYER: player}),
            core.frozen_data({identity.KEY: {"0": rec}}),
        )
        pending_action = core.Action(
            actions.PLAYER, core.idle.name, None, BASE_CLOCK, 5
        )
        core.reset_state(ready)
        with (
            mock.patch.object(sc_plugin, "_worker", spy_worker),
            mock.patch.object(
                player_reactions, "action_for", return_value=pending_action
            ),
        ):
            core.step()
            self.assertEqual(submitted, [])
            self.assertEqual(core.world().action(actions.PLAYER).duration, 5)
        core.reset_state(ready)
        with (
            mock.patch.object(sc_plugin, "_worker", spy_worker),
            mock.patch.object(
                player_reactions, "action_for", return_value=None
            ),
        ):
            core.step()
            self.assertEqual(len(submitted), 1)
            self.assertEqual(submitted[0].source, "pick")

    def test_plugin_hook_and_lifecycle_fault_isolation(self) -> None:
        """插件 on_load/on_unload/after_reset/before_pick 异常全隔离且原样放行返回值。"""
        hook_errors: list[Exception] = []
        self.enterContext(
            mock.patch.object(
                check_log,
                "write_self_error_log",
                side_effect=hook_errors.append,
            )
        )
        with mock.patch.object(
            sc_plugin, "StaticCheckWorker", side_effect=RuntimeError("load")
        ):
            sc_plugin.on_plugin_load()
        broken = mock.Mock()
        broken.stop.side_effect = RuntimeError("unload")
        broken.submit.side_effect = RuntimeError("submit")
        game = _ready_game(99)
        with (
            mock.patch.object(sc_plugin, "_worker", broken),
            mock.patch.object(core, "state", return_value=game),
        ):
            self.assertIs(sc_plugin.after_reset(game), game)
            self.assertEqual(sc_plugin.before_pick(actions.PLAYER), ("0",))
            sc_plugin.on_plugin_unload()
        self.assertEqual(len(hook_errors), 4)
        self.assertFalse(os.path.exists(check_log.LOG_PATH))
