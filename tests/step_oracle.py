# -*- coding: UTF-8 -*-
"""
每步状态与随机流一致性的黄金轨迹预言机
======================================
导出规范化摘要、状态差分、无侵入录制器，并提供 gzipped JSONL 轨迹读写、
首步分歧对比（compare_traces）、基于 FullWorld 的多角色 REST 场景与
python -m tests.step_oracle 命令行入口（record / verify / compare）。
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import gzip
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
from tests.world import SEED, FullWorld, act, seed_everything

if TYPE_CHECKING:
    from Script.Kernel import core

ORACLE_ROOMS: tuple[tuple[str, ...], ...] = (
    ("宿舍", "1区", "101"),
    ("生娱", "食堂"),
    ("书", "图书馆"),
    ("教", "理论教室一"),
    ("中枢", "休息室"),
)
""" 多角色预言机场景确定性分布使用的房间路径 """

SCENARIOS: Mapping[str, tuple[int, bool]] = {
    "normal_rest_n12": (12, False),
    "forced_1min_n12": (12, True),
}
""" 内置预言机场景名到 (npc_count, forced_1min) 的映射 """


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


class _ForcedNpcDuration:
    """临时将非玩家角色的行动时长钳制为指定分钟数的上下文管理器，退出时无条件还原"""

    def __init__(self, minutes: int = 1) -> None:
        """记录目标钳制分钟数"""
        self._minutes = minutes
        self._original: Any = None

    def __enter__(self) -> None:
        """替换 intent.behavior_action 以钳制非玩家角色行动时长"""
        from Script.Modules.gameplay_resolution import intent as intent_mod

        original = intent_mod.behavior_action
        minutes = self._minutes

        def wrapped(
            who: int,
            intent: intent_mod.Intent,
            kind: str | None = None,
        ) -> core.Action:
            action = original(who, intent, kind)
            if who != 0:
                return dataclasses.replace(action, duration=minutes)
            return action

        self._original = original
        intent_mod.behavior_action = wrapped

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        """无条件还原原始 intent.behavior_action"""
        if self._original is not None:
            from Script.Modules.gameplay_resolution import intent as intent_mod

            intent_mod.behavior_action = self._original
            self._original = None


def build_oracle_world(world: FullWorld, *, npc_count: int = 12) -> list[int]:
    """在 FullWorld 上构建确定性多角色测试局，确保 npc_count 名在编 NPC 均匀分布于多个真实房间"""
    from Script.Design import character_handle
    from Script.Modules.domains import facility, roster
    from Script.Modules.gameplay_resolution import recruit_service
    from Script.Modules.npc_action_choice import goals
    from tests import kernel_data
    from tests.kernel_project import activity, identity

    if not identity.exists(0):
        world.new_game()
    active = sorted(roster.active())
    if len(active) < npc_count:
        candidates = sorted(recruit_service.find_recruitable_npc())
        needed = npc_count - len(active)
        if len(candidates) < needed:
            raise RuntimeError(
                f"可招募干员不足：需要 {needed} 名，仅有 {len(candidates)} 名"
            )
        with kernel_data.writing():
            if facility.people_max() < npc_count:
                raise RuntimeError(
                    f"宿舍容量不足：需要 {npc_count}，当前上限 {facility.people_max()}"
                )
            for cid in candidates[:needed]:
                character_handle.get_new_character(cid)
                goals.drop(cid)
        active = sorted(roster.active())
    for room in ORACLE_ROOMS:
        world.scene(list(room))
    for idx, cid in enumerate(active):
        world.move(cid, list(ORACLE_ROOMS[idx % len(ORACLE_ROOMS)]))
    world.move(0, ["中枢", "博士房间"])
    with kernel_data.writing():
        activity.set_target(0, 0)
    return active


def run_rest_scenario(
    world: FullWorld,
    *,
    minutes: int = 60,
    forced_1min: bool = False,
    seed: int = SEED,
    recorder: StepOracleRecorder | None = None,
) -> list[StepRecord]:
    """固定随机源并执行指定分钟数的玩家 REST 场景，校验时钟精确推进 +minutes 并返回每步轨迹"""
    from Script.Core import constant
    from Script.Kernel import core
    from Script.UI.Panel import see_instruct_panel

    if minutes <= 0 or minutes % 5 != 0:
        raise ValueError(f"minutes 必须为正的 5 的倍数，实际为 {minutes}")
    seed_everything(seed)
    start_clock = core.state().clock
    active_recorder = recorder if recorder is not None else StepOracleRecorder()
    duration_ctx: contextlib.AbstractContextManager[None] = (
        _ForcedNpcDuration(1) if forced_1min else contextlib.nullcontext()
    )
    with duration_ctx, active_recorder:
        remaining = minutes
        while remaining >= 60:
            act(
                lambda: see_instruct_panel.dispatch_instruct(
                    constant.Instruct.REST
                )
            )
            remaining -= 60
        while remaining >= 5:
            act(
                lambda: see_instruct_panel.dispatch_instruct(
                    constant.Instruct.WAIT
                )
            )
            remaining -= 5
    elapsed = core.state().clock - start_clock
    if elapsed != minutes:
        raise AssertionError(
            f"时钟推进不符合预期：期望 +{minutes} 分钟，实际 +{elapsed} 分钟"
        )
    return active_recorder.records


def _run_cli_scenario(args: argparse.Namespace) -> list[StepRecord]:
    """按 CLI 参数准备 FullWorld（内置场景或外部存档槽位）并执行 REST 轨迹录制"""
    from Script.Modules.save_load import index as save_index, kernel_state

    scenario_npc, scenario_forced = SCENARIOS[args.scenario]
    npc_count = args.npc_count if args.npc_count is not None else scenario_npc
    forced_1min = True if args.forced_1min else scenario_forced
    world = FullWorld.load()
    if args.save_slot is not None:
        saved_dir = save_index.SAVE_DIR
        try:
            if args.save_dir is not None:
                save_index.SAVE_DIR = args.save_dir
            kernel_state.load(args.save_slot)
        finally:
            save_index.SAVE_DIR = saved_dir
        if args.npc_count is not None:
            build_oracle_world(world, npc_count=npc_count)
    else:
        build_oracle_world(world, npc_count=npc_count)
    return run_rest_scenario(
        world,
        minutes=args.minutes,
        forced_1min=forced_1min,
        seed=args.seed,
    )


def _add_scenario_args(parser: argparse.ArgumentParser) -> None:
    """为 record 与 verify 子命令注册公共场景与可选外部存档参数"""
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), required=True)
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--npc-count", type=int, default=None)
    parser.add_argument("--forced-1min", action="store_true")
    parser.add_argument("--save-dir", default=None)
    parser.add_argument("--save-slot", default=None)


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

    t0 = time.perf_counter()
    records = _run_cli_scenario(args)
    elapsed = time.perf_counter() - t0
    if args.command == "record":
        out_path = write_trace(
            args.out,
            records,
            metadata={
                "scenario": args.scenario,
                "minutes": args.minutes,
                "seed": args.seed,
                "steps": len(records),
            },
        )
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
