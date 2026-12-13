"""
插件切片扫描器回归测试（CSV 阶段隔离、写动词分类与 data/target 遍历）
===================================================================
覆盖 BehaviorEffect 与 SecondEffect 编号隔离、元数据头跳过、写动词与 with_field
识别，以及 data/target/ 保留而 plugins/*/target/ 仍被跳过的目录遍历语义。
"""

from __future__ import annotations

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


class PluginSliceScanRegressionsTest(FastTestCase):
    """验证切片扫描器在阶段隔离、写动词分类与目录过滤上的回归用例。"""

    def test_csv_effect_stage_separation_and_metadata_skip(self) -> None:
        """验证一/二段结算 ID 按行隔离、跳过 4 行元数据头，并忽略非结算 effect 列。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(
                root,
                {
                    "Script/Modules/domains/needs.py": (
                        'KEY = "body.needs"\nDEFAULT = {"milk": 0, "hp": 0}\n'
                    ),
                    "Script/Core/constant_effect.py": (
                        "class BehaviorEffect:\n"
                        "    ZERO = 0\n"
                        "    FIRST_404 = 404\n"
                        "class SecondEffect:\n"
                        "    SECOND_404 = 404\n"
                    ),
                    "Script/Core/constant/SecondBehavior.py": (
                        'class SecondBehavior:\n    MILK = "milk_second"\n'
                    ),
                    "Script/Settle/Second_effect.py": (
                        "from Script.Core import constant_effect\n"
                        "from Script.Modules.domains import needs\n"
                        "@add_settle_second_behavior_effect(\n"
                        "    constant_effect.SecondEffect.SECOND_404\n"
                        ")\n"
                        "def sec(c: int) -> None:\n"
                        '    needs.add(c, "milk", 1)\n'
                    ),
                    "Script/Settle/default.py": (
                        "from Script.Core import constant_effect\n"
                        "from Script.Modules.domains import needs\n"
                        "@add_settle_behavior_effect(\n"
                        "    constant_effect.BehaviorEffect.ZERO\n"
                        ")\n"
                        "def first(c: int) -> None:\n"
                        '    needs.add(c, "hp", 1)\n'
                    ),
                    "data/csv/Behavior_Effect.csv": (
                        "cid,behavior_id,effect_id\n"
                        "id,beh,eff\nint,str,str\n0,0,0\ntitle,,\n"
                        "50,first_beh,404\n"
                        "80,milk_second,404\n"
                        "1050,second_cid,404 - 0\n"
                    ),
                    "data/official_event/ev.csv": (
                        "cid,premise,option_1_effect\n"
                        "id,p,opt1\nstr,str,str\n0,0,0\ntitle,,\n"
                        "1,,404&0\n"
                    ),
                },
            )
            milk = scanner.scan_slice(
                root, (slice_ast.FieldTarget("needs", "milk"),)
            )
            hp = scanner.scan_slice(
                root, (slice_ast.FieldTarget("needs", "hp"),)
            )
        self.assertEqual(
            milk.data_rows,
            (
                scanner.DataRowRef(
                    "data/csv/Behavior_Effect.csv", "404", 2, (7, 8)
                ),
            ),
        )
        self.assertEqual(
            hp.data_rows,
            (scanner.DataRowRef("data/official_event/ev.csv", "0", 1, (6,)),),
        )

    def test_write_verbs_and_with_field_classification(self) -> None:
        """验证 append/toggle/change/record/fill/with_field 判写，recorded/records 判读。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(
                root,
                {
                    "Script/Modules/domains/wardrobe.py": (
                        'KEY = "body.cloth"\nDEFAULT = {"cloth_wear": 0}\n'
                    ),
                    "Script/Design/use.py": (
                        "from Script.Modules.domains import wardrobe\n"
                        "def f(game: object, cid: int) -> None:\n"
                        '    wardrobe.append(cid, "cloth_wear", 1)\n'
                        '    wardrobe.toggle_flag(cid, "cloth_wear")\n'
                        '    wardrobe.change_part(cid, "cloth_wear")\n'
                        '    wardrobe.record_use(cid, "cloth_wear")\n'
                        '    wardrobe.fill_missing(cid, "cloth_wear")\n'
                        '    wardrobe.with_field(game, cid, "cloth_wear", 1)\n'
                        '    wardrobe.with_field(game, cid, field="cloth_wear", value=2)\n'
                        '    wardrobe.recorded("cloth_wear")\n'
                        '    wardrobe.records("cloth_wear")\n'
                    ),
                },
            )
            report = scanner.scan_slice(
                root, (slice_ast.FieldTarget("wardrobe", "cloth_wear"),)
            )
        by_line = {
            r.line: r.kind
            for r in report.field_refs
            if r.path == "Script/Design/use.py"
        }
        self.assertEqual(
            by_line,
            {
                3: "write",
                4: "write",
                5: "write",
                6: "write",
                7: "write",
                8: "write",
                9: "write",
                10: "read",
                11: "read",
            },
        )

    def test_walk_repo_files_respects_caller_skip_dirs(
        self,
    ) -> None:
        """验证 walk_repo_files 默认跳过 target（不对 data/ 特判），且支持调用方传入 skip_dirs。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(
                root,
                {
                    "data/target/default/target.csv": "cid,premise_id\n",
                    "data/target/default/effect.csv": "cid,target_id,effect_id\n",
                    "data/po/zh_CN/skip.csv": "cid,premise\n",
                    "plugins/demo/mod.py": "x = 1\n",
                    "plugins/demo/target/build.py": "x = 2\n",
                },
            )
            default_data = manifest_ast.walk_repo_files(root, "data", ".csv")
            custom_skip = (manifest_ast.SKIP_DIRS - {"target"}) | {"po"}
            data_csvs = manifest_ast.walk_repo_files(
                root, "data", ".csv", skip_dirs=custom_skip
            )
            plugin_pys = manifest_ast.walk_repo_files(
                root, "plugins/demo", ".py"
            )
        self.assertEqual(default_data, ["data/po/zh_CN/skip.csv"])
        self.assertEqual(
            data_csvs,
            [
                "data/target/default/effect.csv",
                "data/target/default/target.csv",
            ],
        )
        self.assertEqual(plugin_pys, ["plugins/demo/mod.py"])

    def test_cve_decimal_operands_do_not_match_numeric_effect_ids(
        self,
    ) -> None:
        """验证 CVE_ 表达式中的小数不会拆成数字并误命中 BehaviorEffect 编号。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_tree(
                root,
                {
                    "Script/Modules/domains/demo.py": (
                        'KEY = "body.demo"\n'
                        "def get(cid: int, field: str) -> int:\n    return 0\n"
                    ),
                    "Script/Core/constant_effect.py": (
                        "class BehaviorEffect:\n"
                        "    EFF_THREE = 3\n"
                        "    EFF_TWELVE = 12\n"
                    ),
                    "Script/Settle/demo.py": (
                        "from Script.Core import constant_effect\n"
                        "from Script.Modules.domains import demo\n"
                        "@add_settle_behavior_effect(\n"
                        "    constant_effect.BehaviorEffect.EFF_THREE\n"
                        ")\n"
                        "def f3(c: int) -> None:\n    demo.get(c, 'x')\n"
                        "@add_settle_behavior_effect(\n"
                        "    constant_effect.BehaviorEffect.EFF_TWELVE\n"
                        ")\n"
                        "def f12(c: int) -> None:\n    demo.get(c, 'x')\n"
                    ),
                    "data/csv/Behavior_Effect.csv": (
                        "cid,behavior_id,effect_id\n"
                        "int,str,str\n"
                        "c,c,c\n"
                        "id,beh,eff\n"
                        "编号,行为,效果\n"
                        "261,hold,1513 - CVE_A2_Growth|20_G_0.3 - 12\n"
                    ),
                    "data/csv/Official_Event.csv": (
                        "cid,option_1_effect\n"
                        "int,str\n"
                        "c,c\n"
                        "id,eff\n"
                        "编号,效果\n"
                        "1,CVE_A1_Growth|1_G_0.3&12\n"
                    ),
                },
            )
            report = scanner.scan_slice(
                root, [slice_ast.FieldTarget("demo", "x")], ()
            )
        hits = {(r.path, r.token) for r in report.data_rows}
        self.assertEqual(
            hits,
            {
                ("data/csv/Behavior_Effect.csv", "12"),
                ("data/csv/Official_Event.csv", "12"),
            },
        )
