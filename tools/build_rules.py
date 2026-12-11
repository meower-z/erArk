"""将真实目标表与前提规则编译为 ERAR 规则包（data/rulebook.bin）的构建脚本。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import importlib
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUTPUT = ROOT / "data" / "rulebook.bin"
DEFAULT_MIN_NATIVE = 192
_SKIP_LOADERS = frozenset(("load_talk", "load_talk_common"))


def _ensure_game_config_loaded() -> None:
    """加载编译目标规则集所需的全部配置表，跳过口上表与角色模板。"""
    from Script.Config import game_config

    if game_config.config_target and game_config.config_target_type_index:
        return
    data_json = ROOT / "data" / "data.json"
    if not data_json.is_file():
        raise FileNotFoundError(
            f"missing {data_json}; run buildconfig.py or auto_build_config first"
        )
    loaders = tuple(
        loader
        for loader in game_config.LOADERS
        if loader.__name__ not in _SKIP_LOADERS
    )
    prev_cwd = Path.cwd()
    os.chdir(ROOT)
    try:
        game_config.init(loaders)
    finally:
        os.chdir(prev_cwd)


def build_rules(
    output: str | Path = DEFAULT_OUTPUT,
    *,
    json_output: str | Path | None = None,
    min_native: int = DEFAULT_MIN_NATIVE,
    check_only: bool = False,
) -> object:
    """编译真实目标与门控前提规则集，校验原生覆盖门槛并可选写出产物。"""
    _ensure_game_config_loaded()
    importlib.import_module("Script.Modules.backend_load_order")
    from Script.Modules.gameplay_resolution import rulebook_manifest as rm
    from plugins.rulec import compile_pick

    manifest = rm.build_target_manifest()
    report = compile_pick.compile_pick_manifest(manifest, strict=False)
    if report.target_native_count < min_native:
        raise RuntimeError(
            f"native target premise coverage {report.target_native_count}/"
            f"{report.target_premise_count} below threshold {min_native}"
        )
    if not check_only:
        compile_pick.write_pick_artifacts(report, output, json_path=json_output)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：编译 ERAR 规则包并输出覆盖统计。"""
    parser = argparse.ArgumentParser(
        description="Compile erArk target and gate premises into ERAR rulebook."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output path for ERAR binary artifact (default: data/rulebook.bin).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="Optional output path for debug JSON dump.",
    )
    parser.add_argument(
        "--min-native",
        type=int,
        default=DEFAULT_MIN_NATIVE,
        help="Minimum required native target premises (default: 192).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Compile and verify coverage without writing output files.",
    )
    args = parser.parse_args(argv)
    from plugins.rulec.compile_pick import PickCompileReport

    report = build_rules(
        args.output,
        json_output=args.json,
        min_native=args.min_native,
        check_only=args.check,
    )
    assert isinstance(report, PickCompileReport)
    mode = "checked" if args.check else f"wrote {args.output}"
    print(
        f"rulebook {mode}: targets={report.target_count} "
        f"tiers={report.tier_count} "
        f"target_premises={report.target_native_count}/"
        f"{report.target_premise_count} native "
        f"({report.target_cold_count} cold) "
        f"gate_premises={report.gate_native_count}/"
        f"{report.gate_premise_count} native "
        f"bytes={len(report.erar_bytes)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
