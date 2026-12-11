"""规则编译器默认 Schema 定点刻度、ROW/CID 转换与常量元组内联测试。"""

from typing import Any, cast

from Script.Kernel import schema
from plugins.rulec import (
    CompileEnv,
    DepClass,
    NUM_SCALE,
    Opcode,
    SchemaSnapshot,
    ValType,
    compile_bundle,
)
from tests.fast.base import FastTestCase
from tests.fast.test_rulec_regressions import make_reg_env, run_vm

tags = links = cast(Any, None)


class RulecSchemaAndInliningTest(FastTestCase):
    """验证默认 Schema 定点刻度校验与 ROW/CID 边界及辅助函数展开。"""

    def test_default_schema_num_scales_and_defaults(self) -> None:
        """验证真实 default_schema 下定点与未缩放 Num 列的 ValType、默认值与哈希区分。"""
        snap = SchemaSnapshot.from_layout(
            schema.default_schema().column_layout()
        )
        hunger = snap.char_slot("body.needs", "hunger")
        tired = snap.char_slot("body.needs", "tired")
        eja = snap.char_slot("h.meters", "eja")
        sanity_cost = snap.char_slot(
            "player.ability", "today_sanity_point_cost"
        )
        absorbed = snap.char_slot("body.dirty", "absorbed_total_semen")
        office = snap.global_slot("base.office_work")
        eff = snap.global_slot("base.effectiveness")
        storage = snap.global_slot("base.power_storage")
        last_inf = snap.global_slot(
            "world.country", "last_week_all_country_infection_rate"
        )
        for meta in (hunger, tired, eja, sanity_cost, absorbed):
            self.assertEqual(meta.scale, NUM_SCALE)
            self.assertEqual(meta.val_type(), ValType.INT)
        for meta in (office, eff):
            self.assertEqual(meta.scale, 1)
            self.assertEqual(meta.val_type(), ValType.INT)
        for meta in (storage, last_inf):
            self.assertEqual(meta.scale, 1)
            with self.assertRaises(ValueError):
                meta.val_type()
        status_spec = schema.default_schema().table("body.status").value
        self.assertIsNotNone(status_spec)
        assert status_spec is not None
        self.assertEqual(status_spec.scale, NUM_SCALE)

        def noop(row: int) -> int:
            return 0

        art = compile_bundle(
            {"noop": noop}, CompileEnv(schema=snap), strict=True
        ).artifact
        self.assertEqual(art.char_col_defaults[hunger.slot_id], 2_400_000)
        self.assertEqual(art.char_col_defaults[tired.slot_id], 0)
        self.assertEqual(art.global_col_defaults[office.slot_id], 200)
        self.assertEqual(art.global_col_defaults[eff.slot_id], 100)
        self.assertEqual(art.global_col_defaults[storage.slot_id], 0)
        self.assertEqual(art.global_col_defaults[last_inf.slot_id], -1)
        s1, s2 = schema.Schema(), schema.Schema()
        s1.declare_scalar("v", "character", schema.Num(0, scale=1))
        s2.declare_scalar("v", "character", schema.Num(0, scale=NUM_SCALE))
        self.assertNotEqual(
            SchemaSnapshot.from_layout(s1.column_layout()).layout_hash,
            SchemaSnapshot.from_layout(s2.column_layout()).layout_hash,
        )

    def test_row_cid_conversions_and_helper_tuple_inlining(self) -> None:
        """验证 ROW/INT 比较与 CALL_RULE 转换及尾返回常量元组辅助函数展开。"""
        env = make_reg_env()

        def is_player_or_level_match(cid: int) -> int:
            if cid == 0:
                return 0
            return 1 if tags.level(0) == cid else 0

        def check_player_busy(cid: int) -> int:
            return 1 if is_busy_rule(0) else 0

        def is_busy_rule(cid: int) -> int:
            return 1 if tags.busy(cid) else 0

        table = {1: is_busy_rule, 2: is_player_or_level_match}

        def check_combo(cid: int, keys: tuple[int, ...]) -> int:
            if cid == 0:
                return 1
            for k in keys:
                if not table[k](cid):
                    return 0
            return 1

        def combo_self(cid: int) -> int:
            return check_combo(cid, (1, 2))

        def combo_target(cid: int) -> int:
            return check_combo(links.target(cid), (1,))

        prog = compile_bundle(
            {
                "is_match": is_player_or_level_match,
                "check_p": check_player_busy,
                "is_busy": is_busy_rule,
                "combo_self": combo_self,
                "combo_target": combo_target,
            },
            env,
            strict=True,
        )
        self.assertIn(
            Opcode.LD_CID_OF_ROW,
            {i.op for i in prog.function("is_match").instructions},
        )
        self.assertIn(
            Opcode.LD_ROW_OF_CID,
            {i.op for i in prog.function("check_p").instructions},
        )
        self.assertEqual(
            len(
                [
                    i
                    for i in prog.function("combo_self").instructions
                    if i.op is Opcode.CALL_RULE
                ]
            ),
            2,
        )
        self.assertEqual(prog.function("combo_target").dep_class, DepClass.PAIR)
        art = prog.artifact
        r2c = {0: 7, 5: 0}
        c2r = {7: 0, 0: 5}
        cc = {(5, 2): 7, (5, 1): 1, (0, 1): 1, (0, 4): 0}
        self.assertEqual(
            run_vm(art, 0, [0], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
        self.assertEqual(
            run_vm(art, 0, [5], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            0,
        )
        self.assertEqual(
            run_vm(
                art,
                1,
                [0],
                char_cells={(0, 1): 0, (5, 1): 1},
                row_to_cid=r2c,
                cid_to_row=c2r,
            ),
            1,
        )
        self.assertEqual(
            run_vm(art, 3, [0], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
        self.assertEqual(
            run_vm(art, 3, [5], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
        self.assertEqual(
            run_vm(art, 4, [0], char_cells=cc, row_to_cid=r2c, cid_to_row=c2r),
            1,
        )
