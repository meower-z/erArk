# -*- coding: UTF-8 -*-
"""
每步状态与随机流一致性的黄金轨迹预言机
======================================
导出规范化摘要、状态差分、无侵入录制器与场景注册表，提供 gzipped JSONL 轨迹读写、
首步分歧对比（compare_traces）与 python -m tests.step_oracle 命令行入口（record / verify / compare）。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tests.step_oracle_digest import (
    MISSING as MISSING,
    StepRecord as StepRecord,
    TraceMismatch as TraceMismatch,
    canonical_digest as canonical_digest,
    diff_states as diff_states,
    rng_digest as rng_digest,
)
from tests.step_oracle_recorder import (
    StepOracleRecorder as StepOracleRecorder,
)
from tests.step_oracle_scenarios import (
    ORACLE_ROOMS as ORACLE_ROOMS,
    SCENARIO_SPECS as SCENARIO_SPECS,
    ScenarioSpec as ScenarioSpec,
    build_oracle_world as build_oracle_world,
    resolve_scenario_options as resolve_scenario_options,
    run_npc_hunger_24h_scenario as run_npc_hunger_24h_scenario,
    run_player_eat_scenario as run_player_eat_scenario,
    run_rest_scenario as run_rest_scenario,
    run_scenario as run_scenario,
)
from tests.world import SEED, FullWorld


def write_trace(
    path: str | os.PathLike[str],
    records: Sequence[StepRecord],
    *,
    metadata: Mapping[str, Any] | None = None,
) -> Path:
    """把步骤轨迹以确定性 gzipped JSONL（或纯 JSONL）写入磁盘"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if metadata is not None:
        lines.append(
            json.dumps(
                {"_meta": dict(metadata)},
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        )
    for rec in records:
        lines.append(
            json.dumps(rec.to_dict(), ensure_ascii=False, separators=(",", ":"))
        )
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    if target.name.endswith(".gz"):
        with target.open("wb") as raw:
            with gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=0
            ) as gz:
                gz.write(payload)
    else:
        target.write_bytes(payload)
    return target


def read_trace_with_metadata(
    path: str | os.PathLike[str],
) -> tuple[list[StepRecord], dict[str, Any] | None]:
    """读取 gzipped/纯文本 JSONL 轨迹并返回 (步骤列表, 可选首行元数据)"""
    source = Path(path)
    if source.name.endswith(".gz"):
        with gzip.open(source, "rt", encoding="utf-8") as handle:
            raw_lines = handle.read().splitlines()
    else:
        raw_lines = source.read_text(encoding="utf-8").splitlines()
    metadata: dict[str, Any] | None = None
    records: list[StepRecord] = []
    for idx, line in enumerate(raw_lines):
        if not line.strip():
            continue
        obj = json.loads(line)
        if idx == 0 and isinstance(obj, dict) and "_meta" in obj:
            meta_val = obj["_meta"]
            metadata = dict(meta_val) if isinstance(meta_val, Mapping) else {}
            continue
        records.append(StepRecord.from_dict(obj))
    return records, metadata


def read_trace(path: str | os.PathLike[str]) -> list[StepRecord]:
    """读取轨迹文件中的全部 StepRecord（自动跳过可选元数据头行）"""
    records, _ = read_trace_with_metadata(path)
    return records


def compare_traces(
    golden: Sequence[StepRecord],
    actual: Sequence[StepRecord],
) -> TraceMismatch | None:
    """逐步比较基准轨迹与实际轨迹，返回首个分歧点的 TraceMismatch，完全一致时返回 None"""
    common = min(len(golden), len(actual))
    for idx in range(common):
        exp = golden[idx]
        act_rec = actual[idx]
        diff_fields: list[str] = []
        for name in (
            "step",
            "clock",
            "sub",
            "cause",
            "state_digest",
            "rng_digest",
            "notices",
        ):
            if getattr(exp, name) != getattr(act_rec, name):
                diff_fields.append(name)
        if diff_fields:
            parts = [
                f"{name}: expected={getattr(exp, name)!r} "
                f"actual={getattr(act_rec, name)!r}"
                for name in diff_fields
            ]
            return TraceMismatch(
                step=idx,
                clock=exp.clock,
                cause=exp.cause,
                fields=tuple(diff_fields),
                expected=exp,
                actual=act_rec,
                detail=(
                    f"step {idx} (clock={exp.clock}, cause={exp.cause}) "
                    + "; ".join(parts)
                ),
            )
    if len(golden) != len(actual):
        exp_rec = golden[common] if common < len(golden) else None
        act_rec = actual[common] if common < len(actual) else None
        clock = (
            exp_rec.clock
            if exp_rec is not None
            else (act_rec.clock if act_rec is not None else None)
        )
        return TraceMismatch(
            step=common,
            clock=clock,
            cause="length_mismatch",
            fields=("length",),
            expected=exp_rec,
            actual=act_rec,
            detail=(
                f"trace length mismatch at step {common}: "
                f"expected {len(golden)} steps, actual {len(actual)} steps"
            ),
        )
    return None


def _run_cli_scenario(args: argparse.Namespace) -> list[StepRecord]:
    """按 CLI 参数准备 FullWorld（内置场景或外部存档槽位）并执行对应轨迹录制"""
    from Script.Modules.save_load import index as save_index, kernel_state

    spec, minutes, npc_count, forced_1min = resolve_scenario_options(
        args.scenario,
        minutes=args.minutes,
        npc_count=args.npc_count,
        forced_1min=args.forced_1min,
    )
    world = FullWorld.load()
    if args.save_slot is not None:
        saved_dir = save_index.SAVE_DIR
        try:
            if args.save_dir is not None:
                save_index.SAVE_DIR = args.save_dir
            kernel_state.load(args.save_slot)
        finally:
            save_index.SAVE_DIR = saved_dir
        build_world = args.npc_count is not None
    else:
        build_world = True
    return run_scenario(
        world,
        spec.name,
        minutes=minutes,
        npc_count=npc_count,
        forced_1min=forced_1min,
        seed=args.seed,
        build_world=build_world,
    )


def _add_scenario_args(parser: argparse.ArgumentParser) -> None:
    """为 record 与 verify 子命令注册公共场景与可选外部存档参数"""
    parser.add_argument(
        "--scenario", choices=sorted(SCENARIO_SPECS), required=True
    )
    parser.add_argument("--minutes", type=int, default=None)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--npc-count", type=int, default=None)
    parser.add_argument("--forced-1min", action="store_true")
    parser.add_argument("--save-dir", default=None)
    parser.add_argument("--save-slot", default=None)


def _build_parser() -> argparse.ArgumentParser:
    """构造 tests.step_oracle 命令行参数解析器"""
    parser = argparse.ArgumentParser(prog="python -m tests.step_oracle")
    sub = parser.add_subparsers(dest="command", required=True)

    rec_p = sub.add_parser("record")
    _add_scenario_args(rec_p)
    rec_p.add_argument("--out", required=True)

    ver_p = sub.add_parser("verify")
    _add_scenario_args(ver_p)
    ver_p.add_argument("--golden", required=True)

    cmp_p = sub.add_parser("compare")
    cmp_p.add_argument("golden")
    cmp_p.add_argument("actual")
    return parser


def _ensure_hash_seed() -> None:
    """CLI 入口确保 PYTHONHASHSEED 固定为 SEED，与 pytest 测试环境保持一致"""
    if os.environ.get("PYTHONHASHSEED") == str(SEED):
        return
    env = dict(os.environ, PYTHONHASHSEED=str(SEED))
    argv = [sys.executable, *sys.orig_argv[1:]]
    if os.name == "nt":
        os._exit(subprocess.call(argv, env=env))
    os.execve(sys.executable, argv, env)


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：支持 record、verify 与 compare 三种模式"""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "compare":
        golden = read_trace(args.golden)
        actual = read_trace(args.actual)
        mismatch = compare_traces(golden, actual)
        if mismatch is not None:
            print(f"MISMATCH: {mismatch.detail}", file=sys.stderr)
            return 1
        print(f"OK: {len(actual)} steps match")
        return 0

    if args.save_dir is not None:
        args.save_dir = str(Path(args.save_dir).resolve())
    if args.command == "record":
        args.out = str(Path(args.out).resolve())
    elif args.command == "verify":
        args.golden = str(Path(args.golden).resolve())

    _spec, resolved_minutes, resolved_npc, resolved_forced = (
        resolve_scenario_options(
            args.scenario,
            minutes=args.minutes,
            npc_count=args.npc_count,
            forced_1min=args.forced_1min,
        )
    )
    t0 = time.perf_counter()
    records = _run_cli_scenario(args)
    elapsed = time.perf_counter() - t0
    if args.command == "record":
        metadata: dict[str, Any] = {
            "scenario": args.scenario,
            "minutes": resolved_minutes,
            "forced_1min": resolved_forced,
            "seed": args.seed,
            "steps": len(records),
        }
        if args.save_slot is None or args.npc_count is not None:
            metadata["npc_count"] = resolved_npc
        out_path = write_trace(args.out, records, metadata=metadata)
        size = out_path.stat().st_size
        print(
            f"RECORDED {len(records)} steps in {elapsed:.2f}s "
            f"-> {out_path} ({size} bytes)"
        )
        return 0

    golden = read_trace(args.golden)
    mismatch = compare_traces(golden, records)
    if mismatch is not None:
        print(f"MISMATCH: {mismatch.detail}", file=sys.stderr)
        return 1
    print(f"VERIFIED {len(records)} steps in {elapsed:.2f}s")
    return 0


if __name__ == "__main__":
    _ensure_hash_seed()
    raise SystemExit(main())
