"""
存档版本 31 升 32 行动状态编解码与迁移测试
==========================================
验证：
- kernel_state.encode / decode 与 write / read 完整往返 IN_PROGRESS、FINISHED、INTERRUPTED
  及 end_settled=False/True，保留被打断行动的原始 duration；
- upgrade.STEPS[31]（migrate_v31_action_status）将 v31 的 0 分钟 kernel.Idle 补为
  FINISHED + end_settled=True，其余行动补为 IN_PROGRESS + end_settled=False；
- v30 -> v31 -> v32 链式迁移与 v0 旧格式文件 "2" 均无损升级；
- 损坏的 v32 行动状态字段或非法组合均以 SaveRefused 拒绝且提示槽位名。
"""

import json
import os
import tempfile
from collections.abc import Callable
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core
from Script.Modules.gameplay_resolution import actions
from Script.Modules.save_load import index, kernel_state, upgrade
from tests import legacy_save
from tests.fast.base import FastTestCase

SLOT = "save_v32_action_status_test"
""" 测试用存档槽位名 """


class SaveV32ActionStatusTest(FastTestCase):
    """版本 32 行动状态序列化、v31 迁移与损坏拒收测试"""

    def setUp(self) -> None:
        """切换存档目录到临时目录"""
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(index, "SAVE_DIR", folder))

    def _write_doc(self, doc: dict[str, Any]) -> None:
        when = "2026-06-01T08:00:00"
        payload = {**doc, "head": {"game_time": when, "save_time": when}}
        path = index.file(SLOT, index.SAVE_FILE)
        os.makedirs(index.path(SLOT), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    def test_round_trip_all_action_statuses(self) -> None:
        """进行中、已完成（未/已收尾）与被打断（未/已收尾）行动经写盘读回完全一致"""
        chars = Map(
            {
                "0": core.Character(
                    core.Action(
                        "0",
                        actions.behave.name,
                        {"behavior_id": "wait", "minutes": 10},
                        100,
                        10,
                        status=core.ActionStatus.FINISHED,
                        interrupted_at=None,
                        end_settled=True,
                    )
                ),
                "1": core.Character(
                    core.Action(
                        "1",
                        actions.behave.name,
                        {"behavior_id": "wait", "minutes": 20},
                        100,
                        20,
                        status=core.ActionStatus.INTERRUPTED,
                        interrupted_at=105,
                        end_settled=False,
                    )
                ),
                "2": core.Character(
                    core.Action(
                        "2",
                        actions.behave.name,
                        {"behavior_id": "wait", "minutes": 30},
                        90,
                        30,
                        status=core.ActionStatus.INTERRUPTED,
                        interrupted_at=110,
                        end_settled=True,
                    )
                ),
                "3": core.Character(
                    core.Action("3", core.idle.name, None, 110, 15)
                ),
                "4": core.Character(
                    core.Action(
                        "4",
                        actions.behave.name,
                        {"behavior_id": "wait", "minutes": 5},
                        105,
                        5,
                        status=core.ActionStatus.FINISHED,
                        interrupted_at=None,
                        end_settled=False,
                    )
                ),
            }
        )
        core.reset_state(core.GameState(110, chars, core.EMPTY_DATA))
        saved = core.world().snapshot_with_index()
        when = "2026-06-01T08:00:00"
        kernel_state.write(SLOT, {"game_time": when, "save_time": when})

        doc = index.document(SLOT)
        self.assertEqual(
            (doc["version"], upgrade.CURRENT),
            (upgrade.CURRENT, upgrade.CURRENT),
        )
        self.assertGreaterEqual(upgrade.CURRENT, 32)
        self.assertEqual(doc["characters"]["1"]["action"]["duration"], 20)
        self.assertEqual(
            doc["characters"]["1"]["action"]["status"], "interrupted"
        )
        self.assertEqual(
            doc["characters"]["1"]["action"]["interrupted_at"], 105
        )
        self.assertFalse(doc["characters"]["1"]["action"]["end_settled"])

        loaded, version = kernel_state.read(SLOT)
        self.assertEqual(version, upgrade.CURRENT)
        self.assertEqual(loaded, saved)

    def test_v31_to_v32_backfills_idle_and_running_actions(self) -> None:
        """v31 存档升 v32：0 分钟 kernel.Idle 补为 FINISHED+settled，其余补为 IN_PROGRESS"""
        v31_doc: dict[str, Any] = {
            "version": 31,
            "clock": 200,
            "characters": {
                "0": {
                    "action": {
                        "action_id": "kernel.Idle",
                        "action_data": None,
                        "start": 200,
                        "duration": 0,
                    },
                    "data": {},
                },
                "1": {
                    "action": {
                        "action_id": "kernel.Idle",
                        "action_data": None,
                        "start": 200,
                        "duration": 5,
                    },
                    "data": {},
                },
                "2": {
                    "action": {
                        "action_id": actions.behave.name,
                        "action_data": {"behavior_id": "wait", "minutes": 0},
                        "start": 200,
                        "duration": 0,
                    },
                    "data": {},
                },
                "3": {
                    "action": {
                        "action_id": actions.behave.name,
                        "action_data": {"behavior_id": "wait", "minutes": 15},
                        "start": 195,
                        "duration": 15,
                    },
                    "data": {},
                },
            },
            "data": {},
        }
        self._write_doc(v31_doc)
        loaded, version = kernel_state.read(SLOT)
        self.assertEqual(version, upgrade.CURRENT)
        assert loaded is not None

        a0 = loaded.characters["0"].action
        self.assertEqual(
            (a0.status, a0.interrupted_at, a0.end_settled),
            (core.ActionStatus.FINISHED, None, True),
        )
        for who in ("1", "2", "3"):
            act = loaded.characters[who].action
            self.assertEqual(
                (act.status, act.interrupted_at, act.end_settled),
                (core.ActionStatus.IN_PROGRESS, None, False),
                who,
            )

    def test_v30_chain_and_v0_untagged_legacy_decode(self) -> None:
        """v30 补入的在编干员经 v30->v31->v32 成为已收尾 Idle，v0 无标记文件 "2" 亦正确回填"""
        v30_doc: dict[str, Any] = {
            "version": 30,
            "clock": 50,
            "characters": {
                "0": {
                    "action": {
                        "action_id": "kernel.Idle",
                        "action_data": None,
                        "start": 50,
                        "duration": 0,
                    },
                    "data": {},
                },
            },
            "data": {"roster.active": [7]},
        }
        self._write_doc(v30_doc)
        loaded, version = kernel_state.read(SLOT)
        self.assertEqual(version, upgrade.CURRENT)
        assert loaded is not None
        a7 = loaded.characters["7"].action
        self.assertEqual(
            (
                a7.action_id,
                a7.start,
                a7.duration,
                a7.status,
                a7.interrupted_at,
                a7.end_settled,
            ),
            (core.idle.name, 50, 0, core.ActionStatus.FINISHED, None, True),
        )

        legacy_slot = SLOT + "_v0"
        legacy_save.write_head(legacy_slot, {})
        legacy_save.write_state(
            legacy_slot,
            {
                "clock": 80,
                "characters": {
                    "0": {
                        "action": {
                            "action_id": "kernel.Idle",
                            "action_data": None,
                            "start": 80,
                            "duration": 0,
                        },
                        "data": {},
                    },
                    "1": {
                        "action": {
                            "action_id": actions.behave.name,
                            "action_data": None,
                            "start": 75,
                            "duration": 10,
                        },
                        "data": {},
                    },
                },
                "data": {},
            },
        )
        v0_loaded, v0_version = kernel_state.read(legacy_slot)
        self.assertEqual(v0_version, 0)
        assert v0_loaded is not None
        self.assertEqual(
            v0_loaded.characters["0"].action.status,
            core.ActionStatus.FINISHED,
        )
        self.assertTrue(v0_loaded.characters["0"].action.end_settled)
        self.assertEqual(
            v0_loaded.characters["1"].action.status,
            core.ActionStatus.IN_PROGRESS,
        )
        self.assertFalse(v0_loaded.characters["1"].action.end_settled)

    def test_corrupted_v32_action_status_fields_are_refused(self) -> None:
        """v32 存档的行动状态字段缺失、类型错误或非法组合均抛 SaveRefused 且含槽位名"""
        base_doc = kernel_state.encode(
            core.GameState(
                100,
                Map(
                    {
                        "0": core.Character(
                            core.Action("0", core.idle.name, None, 100, 10)
                        )
                    }
                ),
                core.EMPTY_DATA,
            )
        )
        cases: dict[str, Callable[[dict[str, Any]], object]] = {
            "missing status": lambda a: a.pop("status"),
            "missing interrupted_at": lambda a: a.pop("interrupted_at"),
            "missing end_settled": lambda a: a.pop("end_settled"),
            "unknown status": lambda a: a.update(status="paused"),
            "int status": lambda a: a.update(status=1),
            "in_progress settled": lambda a: a.update(end_settled=True),
            "in_progress interrupted_at": lambda a: a.update(
                interrupted_at=102
            ),
            "finished interrupted_at": lambda a: a.update(
                status="finished", interrupted_at=102
            ),
            "interrupted missing at": lambda a: a.update(
                status="interrupted", interrupted_at=None
            ),
            "interrupted at natural end": lambda a: a.update(
                status="interrupted", interrupted_at=110
            ),
            "interrupted before start": lambda a: a.update(
                status="interrupted", interrupted_at=99
            ),
            "int end_settled": lambda a: a.update(
                status="finished", end_settled=1
            ),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                doc = json.loads(json.dumps(base_doc))
                mutate(doc["characters"]["0"]["action"])
                self._write_doc(doc)
                with self.assertRaisesRegex(index.SaveRefused, SLOT):
                    kernel_state.read(SLOT)
