"""饥饿插件开关矩阵慢测试：验证开启、关闭与重新开启跨存读档的停放数据保留。"""

import json
import os
import subprocess
import sys
import tempfile

from tests.slow.base import ChildProcessTestCase
from tests.world import ROOT

CHILD_RUN = """
import dataclasses, json, os, sys
from unittest import mock
from Script.Modules import plugins

phase = sys.argv[1]
if phase == "off":
    for plugin_id in ("canteen", "hunger"):
        spec = plugins.REGISTRY.get(plugin_id)
        plugins.REGISTRY.unregister(plugin_id)
        plugins.REGISTRY.register(
            dataclasses.replace(spec, default_enabled=False)
        )
from tests.world import FullWorld

world = FullWorld.load()
from Script.Core import constant, constant_promise, save_handle
from Script.Design import handle_premise
from Script.Kernel import contract, core
from Script.Modules.domains import _store, roster
from Script.Modules.gameplay_resolution import canteen_service
from Script.Modules.save_load import index, plugin_saves
from Script.Modules.tk_ui import player_pick
from Script.System.Instruct_System import handle_instruct
from Script.UI.Moudle import view

index.SAVE_DIR = os.environ["HUNGER_MATRIX_SAVES"]
KEY = "hunger.level"
PHASE_KEY = "hunger.eat_phase"
PREMISES = (
    constant_promise.Premise.HUNGER_LE_20,
    constant_promise.Premise.HUNGER_LE_79,
    constant_promise.Premise.HUNGER_GE_80,
    constant_promise.Premise.HUNGER_IS_FULL,
    constant_promise.Premise.EAT_FOOD_FLAG_1,
    constant_promise.Premise.EAT_FOOD_FLAG_2,
    constant_promise.Premise.HUNGER_EAT_ACTIVE,
)


def wait(minutes):
    start = core.world().clock
    with mock.patch.object(
        player_pick,
        "chooser",
        lambda: handle_instruct.handle_instruct(constant.Instruct.WAIT),
    ):
        while core.world().clock < start + minutes:
            core.step()


def load(slot):
    save_handle.input_load_save(slot)
    view.now_panel_id = constant.Panel.IN_SCENE


def levels(whos):
    return {w: str(_store.stored_value(w, KEY)) for w in whos}


def phases(whos):
    return {w: str(_store.stored_value(w, PHASE_KEY)) for w in whos}


out = {}
if phase == "on":
    from Script.Core import num
    from tests import hunger_level, kernel_data

    world.new_game(())
    npc = next(cid for cid in roster.active_sorted() if cid)
    whos = ("0", str(npc))
    with kernel_data.writing():
        hunger_level.set(0, num.from_int(123))
        hunger_level.set(npc, num.from_int(45))
        hunger_level.set_eat_phase(0, 1)
        hunger_level.set_eat_phase(npc, 2)
    wait(30)
    out["whos"] = whos
    out["levels"] = levels(whos)
    out["phases"] = phases(whos)
    save_handle.establish_save("on")
elif phase == "off":
    whos = tuple(json.loads(os.environ["HUNGER_MATRIX_WHOS"]))
    world.new_game(())
    wait(1440)
    out["stray"] = [
        cid
        for cid in roster.active_sorted()
        if _store.stored_value(str(cid), KEY) is not None
        or _store.stored_value(str(cid), PHASE_KEY) is not None
    ]
    load("on")
    parked = core.world().global_data().get(plugin_saves.PARKED_PLUGINS_KEY)
    out["parked"] = parked is not None and "hunger" in parked
    out["loaded"] = levels(whos)
    out["loaded_phases"] = phases(whos)
    wait(240)
    out["premises"] = [handle_premise.handle_premise(p, 0) for p in PREMISES]
    out["eat_block"] = canteen_service.eat_block("eat", False)
    save_handle.establish_save("off")
else:
    whos = tuple(json.loads(os.environ["HUNGER_MATRIX_WHOS"]))
    load("off")
    out["levels"] = levels(whos)
    out["phases"] = phases(whos)
    wait(30)
out["imported"] = "plugins.hunger" in sys.modules
out["active"] = contract.active_plugin("hunger") is not None
sys.__stdout__.write(json.dumps(out, ensure_ascii=True) + "\\n")
"""


class HungerToggleMatrixTest(ChildProcessTestCase):
    """在独立子进程中验证饥饿插件 ON -> OFF -> ON 存读档往返行为。"""

    time_limit = 1200

    def run_phase(self, phase: str, saves: str, whos: object) -> dict:
        """以独立子进程执行指定开关阶段并返回 JSON 观测结果。"""
        child = subprocess.run(
            [sys.executable, "-c", CHILD_RUN, phase],
            cwd=ROOT,
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": ROOT,
                "HUNGER_MATRIX_SAVES": saves,
                "HUNGER_MATRIX_WHOS": json.dumps(whos),
            },
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=360,
        )
        self.assertEqual(child.returncode, 0, f"{phase}: {child.stderr}")
        return json.loads(child.stdout.splitlines()[-1])

    def test_on_off_on_keeps_hunger_levels(self) -> None:
        """饥饿插件关闭期间停放存档数据且不写入残留，重新开启后完整恢复原饥饿值。"""
        saves = self.enterContext(tempfile.TemporaryDirectory())
        on = self.run_phase("on", saves, None)
        self.assertEqual((on["imported"], on["active"]), (True, True))
        whos = on["whos"]

        off = self.run_phase("off", saves, whos)
        self.assertEqual((off["imported"], off["active"]), (False, False))
        self.assertTrue(off["parked"])
        self.assertEqual(off["loaded"], {w: "None" for w in whos})
        self.assertEqual(off["loaded_phases"], {w: "None" for w in whos})
        self.assertEqual(off["stray"], [])
        self.assertEqual(off["premises"], [0, 1, 0, 0, 0, 0, 0])
        self.assertIsNone(off["eat_block"])

        back = self.run_phase("back", saves, whos)
        self.assertEqual((back["imported"], back["active"]), (True, True))
        self.assertEqual(back["levels"], on["levels"])
        self.assertEqual(back["phases"], on["phases"])
