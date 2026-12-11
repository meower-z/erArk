"""规则编译器运算与控制流回归测试：步长循环、隐式返回、截断与 CFG 汇合。"""

import math
from typing import Any, cast

from plugins.rulec import (
    CompileBlockerError,
    DepClass,
    NUM_SCALE,
    compile_bundle,
    decode_program,
    encode_program,
)
from tests.fast.base import FastTestCase
from tests.fast.test_rulec_regressions import i2f, make_reg_env, run_vm

metrics = tags = links = cast(Any, None)


class RulecOpsAndLoopsRegressionTest(FastTestCase):
    """覆盖 I06、I07、I08、I09、I13、I21、I23、I33 的回归测试集。"""

    def test_i06_i07_ifexp_unification_and_unrolled_reassign(self) -> None:
        """验证三元表达式双侧类型统一与展开循环变量重写失效。"""
        env = make_reg_env()

        def mix_ifexp(row: int, c: int) -> float:
            a = 1 if c > 0 else 2.5
            b = 3.5 if c > 0 else 4
            return a + b

        def reassign_loop(row: int, delta: int) -> int:
            total = 0
            for k in (1, 2):
                k = k + delta
                total += k
            for m in (3, 4):
                m += delta
                total += m
            return total

        def nested_unroll_mut(row: int) -> int:
            total = 0
            for outer in (1, 2):
                for inner in (10, 20):
                    outer = outer + inner
                total = total + outer
            return total

        prog = compile_bundle(
            {
                "ifexp": mix_ifexp,
                "loop": reassign_loop,
                "nested": nested_unroll_mut,
            },
            env,
            strict=True,
        )
        art = prog.artifact
        self.assertAlmostEqual(i2f(run_vm(art, 0, [0, 1])), 4.5)
        self.assertAlmostEqual(i2f(run_vm(art, 0, [0, 0])), 6.5)
        self.assertEqual(run_vm(art, 1, [0, 10]), 50)
        self.assertEqual(run_vm(art, 2, [0]), 63)

    def test_i08_i09_negative_range_and_implicit_fallthrough(self) -> None:
        """验证负步长 range 倒序循环、零/动态步长拒绝与末尾隐式返回。"""
        env = make_reg_env()

        def countdown(row: int) -> int:
            s = 0
            for i in range(10, 0, -1):
                s += i
            for _j in range(0, 10, -1):
                s += 100
            return s

        def cond_ret_int(row: int, x: int) -> int | None:
            if x > 0:
                return 7

        def cond_ret_f64(row: int, x: int) -> float | None:
            if x > 0:
                return 2.5

        prog = compile_bundle(
            {"cd": countdown, "ci": cond_ret_int, "cf": cond_ret_f64},
            env,
            strict=True,
        )
        dec = decode_program(encode_program(prog.artifact))
        self.assertEqual(run_vm(dec, 0, [0]), 55)
        self.assertEqual(run_vm(dec, 1, [0, 1]), 7)
        self.assertEqual(run_vm(dec, 1, [0, 0]), 0)
        self.assertAlmostEqual(i2f(run_vm(dec, 2, [0, 1])), 2.5)
        self.assertAlmostEqual(i2f(run_vm(dec, 2, [0, 0])), 0.0)

        def zero_step(row: int) -> int:
            for i in range(0, 5, 0):
                return i
            return 0

        def dyn_step(row: int, step: int) -> int:
            for i in range(0, 5, step):
                return i
            return 0

        for fn in (zero_step, dyn_step):
            with self.assertRaises(CompileBlockerError):
                compile_bundle({"bad": fn}, env, strict=True)

    def test_i13_int_trunc_vs_math_floor_negative_values(self) -> None:
        """验证负浮点与负定点数下 int() 向零截断与 math.floor() 向下取整。"""
        env = make_reg_env()

        def f64_int(row: int, x: int) -> int:
            return int(float(x) / 2.0)

        def f64_floor(row: int, x: int) -> int:
            return math.floor(float(x) / 2.0)

        def num_int(row: int) -> int:
            return int(metrics.hp(row))

        def num_floor(row: int) -> int:
            return math.floor(metrics.hp(row))

        prog = compile_bundle(
            {
                "fi": f64_int,
                "ff": f64_floor,
                "ni": num_int,
                "nf": num_floor,
            },
            env,
            strict=True,
        )
        art = prog.artifact
        for raw_x in (-5, -4, -3, -1, 0, 3, 4):
            self.assertEqual(run_vm(art, 0, [0, raw_x]), int(raw_x / 2.0))
            self.assertEqual(
                run_vm(art, 1, [0, raw_x]), math.floor(raw_x / 2.0)
            )
        for scaled, exp_i, exp_f in (
            (-15_000, -1, -2),
            (-20_000, -2, -2),
            (-1, 0, -1),
            (0, 0, 0),
            (15_000, 1, 1),
        ):
            cc = {(1, 0): scaled}
            self.assertEqual(run_vm(art, 2, [1], char_cells=cc), exp_i)
            self.assertEqual(run_vm(art, 3, [1], char_cells=cc), exp_f)

    def test_i21_i23_membership_scaling_and_boolop_unification(self) -> None:
        """验证定点数成员测试缩放校验与混合类型短路布尔运算符统一。"""
        env = make_reg_env()

        def num_in(row: int) -> int:
            hp = metrics.hp(row)
            a = 1 if hp in range(1, 4) else 0
            b = 2 if hp in (1, 2, 5) else 0
            return a + b

        def mix_boolop(row: int, c: int) -> float:
            v = (c > 0) or 1.5
            return v + 0.0

        def num_boolop(row: int) -> int:
            v = metrics.hp(row) or 0
            return int(v)

        prog = compile_bundle(
            {"num_in": num_in, "bop": mix_boolop, "nbop": num_boolop},
            env,
            strict=True,
        )
        art = prog.artifact
        self.assertEqual(
            run_vm(art, 0, [1], char_cells={(1, 0): 2 * NUM_SCALE}), 3
        )
        self.assertEqual(run_vm(art, 0, [1], char_cells={(1, 0): 25_000}), 0)
        self.assertEqual(
            run_vm(art, 0, [1], char_cells={(1, 0): 3 * NUM_SCALE}), 1
        )
        self.assertEqual(
            run_vm(art, 0, [1], char_cells={(1, 0): 5 * NUM_SCALE}), 2
        )
        self.assertAlmostEqual(i2f(run_vm(art, 1, [0, 1])), 1.0)
        self.assertAlmostEqual(i2f(run_vm(art, 1, [0, 0])), 1.5)
        self.assertEqual(
            run_vm(art, 2, [1], char_cells={(1, 0): 7 * NUM_SCALE}), 7
        )
        self.assertEqual(run_vm(art, 2, [1], char_cells={(1, 0): 0}), 0)

        def bad_f64_in_range(row: int) -> int:
            return 1 if 1.5 in range(0, 5) else 0

        def bad_f64_in_set(row: int) -> int:
            x = float(tags.level(row))
            return 1 if x in (1, 2) else 0

        def bad_boolop(row: int) -> object:
            return 1 or "idle"

        for fn in (bad_f64_in_range, bad_f64_in_set, bad_boolop):
            with self.assertRaises(CompileBlockerError):
                compile_bundle({"bad": fn}, env, strict=True)

    def test_i33_cfg_branch_and_loop_type_and_origin_joins(self) -> None:
        """验证 if/else 与 for 循环回边的值类型拓宽与行来源保守合并。"""
        env = make_reg_env()

        def branch_widen(row: int, c: int) -> float:
            x = 1
            if c > 0:
                x = 2.5
            return x

        def loop_widen(row: int, n: int) -> float:
            total = 0
            for i in range(n):
                if i == 1:
                    total += 0.5
                    continue
                total += 0.5
            return total

        def branch_origin(row: int, c: int) -> int:
            r = row
            if c > 0:
                r = links.target(row)
            return tags.level(r)

        def loop_origin(row: int) -> int:
            r = row
            for _i in range(2):
                r = links.target(r)
            return tags.level(r)

        prog = compile_bundle(
            {
                "bw": branch_widen,
                "lw": loop_widen,
                "bo": branch_origin,
                "lo": loop_origin,
            },
            env,
            strict=True,
        )
        art = prog.artifact
        self.assertAlmostEqual(i2f(run_vm(art, 0, [0, 0])), 1.0)
        self.assertAlmostEqual(i2f(run_vm(art, 0, [0, 1])), 2.5)
        self.assertAlmostEqual(i2f(run_vm(art, 1, [0, 0])), 0.0)
        self.assertAlmostEqual(i2f(run_vm(art, 1, [0, 4])), 2.0)
        self.assertEqual(prog.function("bo").dep_class, DepClass.UNCACHEABLE)
        self.assertEqual(prog.function("lo").dep_class, DepClass.UNCACHEABLE)

        def bad_loop_type(row: int) -> object:
            x: object = 1
            for _i in range(2):
                x = "idle"
            return x

        with self.assertRaises(CompileBlockerError):
            compile_bundle({"bad": bad_loop_type}, env, strict=True)
