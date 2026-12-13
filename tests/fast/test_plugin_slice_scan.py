"""
插件切片扫描器 tools/plugin_slice_scan.py 的快速单元测试
====================================================
在合成临时工作区上验证字段读写定义、相对领域导入、前提/结算解析、镜像字面量、
CSV 精确 token、存档键引用、插件发现剪枝、Sever 就绪度、JSON 往返与非法参数报错。
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile

from tests.fast.base import FastTestCase
from tools import plugin_manifest_ast as manifest_ast
from tools import plugin_slice_ast as slice_ast
from tools import plugin_slice_scan as scanner


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _synthetic_fixture() -> dict[str, str]:
    return {
        "Script/Modules/domains/needs.py": (
            'KEY = "body.needs"\n'
            'NOISE = "needs.sleep_noise"\n'
            "class Needs:\n"
            "    hunger: int\n"
            "    tired: int\n"
            'DEFAULT = {"hunger": 240, "tired": 0}\n'
        ),
        "Script/Core/constant_promise.py": (
            "class Premise:\n"
            '    HUNGER_GE_80 = "hunger_ge_80"\n'
            '    TIRED_HIGH = "tired_high"\n'
        ),
        "Script/Core/constant_effect.py": (
            "class BehaviorEffect:\n"
            "    HUNGER_ZERO = 34\n"
            "    OTHER = 341\n"
        ),
        "Script/Design/premises.py": (
            "from Script.Core import constant_promise\n"
            "from Script.Modules.domains import needs\n"
            "@add_premise(constant_promise.Premise.HUNGER_GE_80)\n"
            "def handle_hunger_ge_80(cid: int) -> int:\n"
            '    return 1 if needs.get(cid, "hunger") > 80 else 0\n'
            "@add_premise(constant_promise.Premise.TIRED_HIGH)\n"
            "def handle_tired(cid: int) -> int:\n"
            '    return 1 if needs.get(cid, "tired") > 80 else 0\n'
        ),
        "Script/Settle/effects.py": (
            "from Script.Core import constant_effect\n"
            "from Script.Modules.domains import needs as n\n"
            "@settle_behavior.add_settle_behavior_effect(\n"
            "    constant_effect.BehaviorEffect.HUNGER_ZERO\n"
            ")\n"
            "def handle_eat(cid: int) -> None:\n"
            "    n.set(cid, hunger=0)\n"
            "def tick(cid: int) -> None:\n"
            '    n.add(cid, "hunger", 5, max=240)\n'
            '    _ = n.of(cid)["hunger"]\n'
        ),
        "Script/Design/npc_filter.py": (
            'MIRROR = {"hunger_ge_80": True}\n'
            "def local_shadow() -> int:\n"
            '    needs = {"hunger": 1}\n'
            '    return needs.get("hunger", 0)\n'
        ),
        "Script/Modules/save_load/migrate.py": (
            "from ..domains import needs\n"
            '"""docstring mentions hunger and body.needs"""\n'
            'FIELDS = ("hunger", "hunger_point")\n'
            "def upgrade(table: dict) -> bool:\n"
            "    return needs.KEY in table\n"
        ),
        "Script/Core/save_handle.py": (
            "def load(blob: dict) -> object:\n"
            '    return blob.get("body.needs")\n'
        ),
        "Script/legacy_caller.py": "from plugins.coupled import api\n",
        "data/talk/chat.csv": (
            "cid,premise,context\n"
            "1,sys_0&hunger_ge_80&ok,line1\n"
            "2,sys_0&t_hunger_ge_80,substring_only\n"
            "3,hunger_ge_80,line3\n"
        ),
        "data/csv/Behavior_Effect.csv": (
            "cid,behavior_id,effect_id\n"
            "34,walk,9999\n"
            "55,eat,2 - 34 - 53\n"
            "56,other,341\n"
        ),
        "data/csv/Collection_bouns.csv": (
            "cid,type,count,effect_1,effect_2,effect_3,info\n"
            "1,t,1,34,0,1,bonus\n"
        ),
        "data/csv/Facility_effect.csv": (
            "cid,name,level,effect,info\n1,room,1,34,val\n"
        ),
        "data/csv/Item.csv": "cid,name,effect,info\n1,item,34,val\n",
        "data/target/default/target.csv": (
            "cid,state_machine_id,premise_id,type,remarks\n"
            "100,44,normal|hunger_ge_80,0,eat\n"
        ),
        "data/target/default/effect.csv": (
            "cid,target_id,effect_id\n0,100,hunger_ge_80\n"
        ),
        "data/po/zh_CN/ignored.csv": ("cid,premise\n" "1,hunger_ge_80\n"),
        "plugins/clean/plugin.toml": (
            'id = "clean"\n'
            'kind = "gameplay"\n'
            '[python]\npackage = "plugins.clean"\n'
            '[python.optional]\nmodules = ["plugins.clean"]\n'
        ),
        "plugins/coupled/plugin.toml": (
            'id = "coupled"\n'
            'kind = "gameplay"\n'
            '[python]\npackage = "plugins.coupled"\n'
        ),
        "plugins/coupled/nested/plugin.toml": (
            'id = "nested_ignored"\n'
            'kind = "gameplay"\n'
            '[python]\npackage = "plugins.nested_ignored"\n'
        ),
        "plugins/stray/not_a_plugin.toml": (
            'id = "stray_ignored"\n'
            'kind = "gameplay"\n'
            '[python]\npackage = "plugins.stray_ignored"\n'
        ),
    }


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = scanner.main(argv)
    return code, out.getvalue(), err.getvalue()


class PluginSliceScanTest(FastTestCase):
    """验证 plugin_slice_scan 在合成目录与 live 仓库上的行为。"""

    def test_synthetic_slice_scan_fields_premises_effects_csv_and_saves(
        self,
    ) -> None:
        """验证字段读写定义、前提/结算解析、镜像字面量、CSV 精确匹配与存档键扫描。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(root, _synthetic_fixture())
            report = scanner.scan_slice(
                root, (slice_ast.FieldTarget("needs", "hunger"),)
            )

        self.assertEqual(
            report.domain_keys,
            (("needs", "body.needs"), ("needs", "needs.sleep_noise")),
        )
        kinds_by_path = {(r.path, r.kind) for r in report.field_refs}
        self.assertIn(("Script/Modules/domains/needs.py", "def"), kinds_by_path)
        self.assertIn(("Script/Design/premises.py", "read"), kinds_by_path)
        self.assertIn(("Script/Settle/effects.py", "write"), kinds_by_path)
        self.assertIn(("Script/Settle/effects.py", "read"), kinds_by_path)
        self.assertFalse(
            any(
                r.path == "Script/Design/npc_filter.py"
                for r in report.field_refs
            )
        )
        self.assertEqual(
            [
                (p.premise_id, p.const_name, p.handler_name)
                for p in report.premises
            ],
            [("hunger_ge_80", "HUNGER_GE_80", "handle_hunger_ge_80")],
        )
        self.assertEqual(
            [
                (e.effect_id, e.const_name, e.handler_name)
                for e in report.effects
            ],
            [("34", "HUNGER_ZERO", "handle_eat")],
        )
        self.assertEqual(
            [(m.premise_id, m.handler_path) for m in report.mirrored_premises],
            [("hunger_ge_80", "Script/Design/npc_filter.py")],
        )
        self.assertEqual(
            report.data_rows,
            (
                scanner.DataRowRef(
                    "data/csv/Behavior_Effect.csv", "34", 1, (3,)
                ),
                scanner.DataRowRef(
                    "data/talk/chat.csv", "hunger_ge_80", 2, (2, 4)
                ),
                scanner.DataRowRef(
                    "data/target/default/effect.csv", "hunger_ge_80", 1, (2,)
                ),
                scanner.DataRowRef(
                    "data/target/default/target.csv", "hunger_ge_80", 1, (2,)
                ),
            ),
        )
        save_matches = {(s.path, s.match) for s in report.save_keys}
        self.assertEqual(
            save_matches,
            {
                ("Script/Core/save_handle.py", "body.needs"),
                ("Script/Modules/save_load/migrate.py", "hunger"),
                ("Script/Modules/save_load/migrate.py", "hunger_point"),
                ("Script/Modules/save_load/migrate.py", "needs.KEY"),
            },
        )

    def test_whole_domain_target_matches_multiple_fields(self) -> None:
        """验证仅指定领域名（不含字段名）时可同时命中该领域下全部字段且不污染方法名或常量名。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = _synthetic_fixture()
            fixture[
                "Script/Modules/domains/needs.py"
            ] += "_NEED_UPPER_BOUNDS: dict[str, int] = {'hunger': 240}\n"
            fixture["Script/Modules/domains/economy.py"] = (
                'KEY = "base.money"\n'
                "class Wallet:\n"
                "    coins: int\n"
                'DEFAULT = {"coins": 0}\n'
            )
            _write_tree(root, fixture)
            report = scanner.scan_slice(root, (slice_ast.FieldTarget("needs"),))
            combined = scanner.scan_slice(
                root,
                (
                    slice_ast.FieldTarget("needs"),
                    slice_ast.FieldTarget("needs", "hunger"),
                ),
            )
            econ = scanner.scan_slice(root, (slice_ast.FieldTarget("economy"),))
        fields = {r.field for r in report.field_refs}
        self.assertEqual(fields, {"hunger", "tired"})
        self.assertEqual(
            {p.premise_id for p in report.premises},
            {"hunger_ge_80", "tired_high"},
        )
        for whole in (report, combined):
            self.assertIn(
                ("Script/Modules/save_load/migrate.py", "hunger"),
                {(s.path, s.match) for s in whole.save_keys},
            )
            self.assertIn(
                ("Script/Modules/save_load/migrate.py", "hunger_point"),
                {(s.path, s.match) for s in whole.save_keys},
            )
        self.assertIn(
            ("Script/Modules/domains/economy.py", "coins", "def"),
            {(r.path, r.field, r.kind) for r in econ.field_refs},
        )

    def test_second_effect_and_unicode_mixed_case_constants(self) -> None:
        """验证二段结算装饰器、Unicode 与大小写混合常量、非 plugins 包路径导入均能解析。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(
                root,
                {
                    "Script/Modules/domains/needs.py": (
                        'KEY = "body.needs"\nDEFAULT = {"milk": 0}\n'
                    ),
                    "Script/Core/constant_promise.py": (
                        "class Premise:\n"
                        '    IN_CAFÉ = "in_cafe"\n'
                        '    TARGET_FALL_3_or_4 = "target_fall_3_or_4"\n'
                    ),
                    "Script/Core/constant_effect.py": (
                        "class BehaviorEffect:\n"
                        "    SHARED_NAME = 10\n"
                        "class SecondEffect:\n"
                        "    SHARED_NAME = 201\n"
                        "    MILK_Up = 202\n"
                    ),
                    "Script/Design/p.py": (
                        "from Script.Core import constant_promise\n"
                        "from Script.Modules.domains import needs\n"
                        "@add_premise(constant_promise.Premise.IN_CAFÉ)\n"
                        "def p_cafe(c: int) -> int:\n"
                        '    return needs.get(c, "milk")\n'
                        "@add_premise(constant_promise.Premise.TARGET_FALL_3_or_4)\n"
                        "def p_fall(c: int) -> int:\n"
                        '    return needs.get(c, "milk")\n'
                    ),
                    "Script/Settle/Second_effect.py": (
                        "from Script.Core import constant_effect\n"
                        "from Script.Modules.domains import needs\n"
                        "@settle_behavior.add_settle_second_behavior_effect(\n"
                        "    constant_effect.SecondEffect.SHARED_NAME\n"
                        ")\n"
                        "def sec_shared(c: int) -> None:\n"
                        '    needs.add(c, "milk", 1)\n'
                        "@settle_behavior.add_settle_second_behavior_effect(\n"
                        "    constant_effect.SecondEffect.MILK_Up\n"
                        ")\n"
                        "def sec_milk(c: int) -> None:\n"
                        '    needs.add(c, "milk", 2)\n'
                    ),
                    "Script/custom_caller.py": "from custom_pkg import api\n",
                    "plugins/custom/plugin.toml": (
                        'id = "custom"\n'
                        'kind = "gameplay"\n'
                        '[python]\npackage = "custom_pkg"\n'
                    ),
                },
            )
            report = scanner.scan_slice(
                root,
                (slice_ast.FieldTarget("needs", "milk"),),
                plugin_ids=("custom",),
            )
        self.assertEqual(
            {p.premise_id for p in report.premises},
            {"in_cafe", "target_fall_3_or_4"},
        )
        self.assertEqual({e.effect_id for e in report.effects}, {"201", "202"})
        self.assertEqual(report.toggle_ready, {"custom": False})
        self.assertEqual(len(report.importers), 1)
        self.assertEqual(report.importers[0].path, "Script/custom_caller.py")

    def test_sever_cli_exit_codes_and_json_roundtrip(self) -> None:
        """验证 --plugin、--all-plugins、--check-sever 退出码与 --json 输出结构。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(root, _synthetic_fixture())
            code_ok, out_ok, _ = _run_cli(
                ["--root", str(root), "--plugin", "clean", "--check-sever"]
            )
            self.assertEqual(code_ok, 0)
            self.assertIn("clean: toggle_ready", out_ok)

            code_blk, out_blk, _ = _run_cli(
                ["--root", str(root), "--plugin", "coupled", "--check-sever"]
            )
            self.assertEqual(code_blk, 1)
            self.assertIn("coupled: blocked", out_blk)

            code_all, out_all, _ = _run_cli(
                [
                    "--root",
                    str(root),
                    "needs.hunger",
                    "--all-plugins",
                    "--json",
                    "--check-sever",
                ]
            )
            self.assertEqual(code_all, 1)
            payload = json.loads(out_all)
            self.assertEqual(
                payload["toggle_ready"], {"clean": True, "coupled": False}
            )
            self.assertEqual(len(payload["premises"]), 1)
            self.assertEqual(len(payload["effects"]), 1)
            self.assertEqual(len(payload["data_rows"]), 4)

    def test_cli_rejects_invalid_target_unknown_plugin_and_empty_args(
        self,
    ) -> None:
        """验证非法目标、未知插件与空参数均返回退出码 2 并输出错误到 stderr。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(root, _synthetic_fixture())
            for argv in (
                ["--root", str(root), "bad..target"],
                ["--root", str(root), "--plugin", "missing_plug"],
                ["--root", str(root)],
            ):
                code, _, err = _run_cli(argv)
                self.assertEqual(code, 2, argv)
                self.assertIn("error:", err)

    def test_discover_plugins_stops_at_manifest_and_ignores_suffix_matches(
        self,
    ) -> None:
        """验证发现清单时命中 plugin.toml 即停止下钻，并忽略其他 *_plugin.toml 文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(root, _synthetic_fixture())
            specs = manifest_ast.discover_plugins(root)
        self.assertEqual(
            [spec.plugin_id for spec in specs], ["clean", "coupled"]
        )
