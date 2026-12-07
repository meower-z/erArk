# -*- coding: UTF-8 -*-
"""
静态检查系统 - 纯函数契约引擎与方向 A 增量评估器
提供无状态冷全扫 check_state(game) 与基于不可变 Map 对象标识的 IncrementalContractEngine，
跳过未变更角色与未变更全局域并保证与冷全扫结果严格等价。
"""

from collections.abc import Iterable
import traceback
from typing import cast

from Script.Core import constant
from Script.Kernel import core
from .check_registry import (
    CharacterUniverse,
    CheckDeps,
    CheckFailure,
    CheckReport,
    CheckScope,
    CheckSpec,
    Severity,
    get_check_specs,
)
from .context import CheckContext
from .context_views import DecodeCache
from .state_diff import StateDiff, compute_diff


def _static_sig() -> tuple[object, ...]:
    return (
        id(constant.scene_data),
        len(constant.scene_data),
        id(constant.map_data),
        len(constant.map_data),
        id(constant.place_data),
        len(constant.place_data),
    )


def _run_spec_full(
    spec: CheckSpec, ctx: CheckContext
) -> tuple[CheckFailure, ...]:
    try:
        if spec.per_char is not None:
            out: list[CheckFailure] = []
            for cid in ctx.cids_for(spec.deps.universe):
                out.extend(spec.per_char(ctx, cid))
            return tuple(out)
        if spec.accepts_ctx:
            return tuple(spec.func(ctx))
        return tuple(spec.func())
    except Exception:
        return (
            CheckFailure(
                spec.check_id,
                f"检查异常({spec.check_name})",
                traceback.format_exc(),
                [],
                severity=Severity.ERROR,
            ),
        )


def _build_report(
    failures: list[CheckFailure],
    checked_ids: list[str],
    skipped_ids: list[str],
    *,
    incremental: bool,
) -> CheckReport:
    all_failures = tuple(failures)
    errors = tuple(f for f in all_failures if f.is_error)
    warnings = tuple(f for f in all_failures if f.is_warning)
    return CheckReport(
        failures=all_failures,
        errors=errors,
        warnings=warnings,
        checked_ids=tuple(checked_ids),
        skipped_ids=tuple(skipped_ids),
        incremental=incremental,
    )


def check_state(
    game: core.GameState,
    *,
    check_ids: Iterable[str] | None = None,
    include_external_config: bool = True,
) -> CheckReport:
    """无状态纯函数逻辑契约入口：对给定不可变 GameState 执行确定性冷全扫并返回 CheckReport。"""
    ctx = CheckContext(game)
    specs = get_check_specs()
    target_ids = (
        list(specs)
        if check_ids is None
        else [cid for cid in check_ids if cid in specs]
    )
    failures: list[CheckFailure] = []
    checked: list[str] = []
    for cid in target_ids:
        spec = specs[cid]
        if not include_external_config and spec.deps.reads_external_config:
            continue
        failures.extend(_run_spec_full(spec, ctx))
        checked.append(cid)
    return _build_report(failures, checked, [], incremental=False)


def _global_deps_changed(deps: CheckDeps, diff: StateDiff) -> bool:
    if deps.reads_clock and diff.clock_changed:
        return True
    if deps.reads_roster and (diff.roster_changed or diff.roster_index_changed):
        return True
    if deps.reads_scene_index and diff.scene_index_changed:
        return True
    if deps.global_keys and not deps.global_keys.isdisjoint(
        diff.dirty_global_keys
    ):
        return True
    if deps.reads_player_keys and not deps.reads_player_keys.isdisjoint(
        diff.player_dirty_keys
    ):
        return True
    return False


class IncrementalContractEngine:
    """
    方向 A 增量契约评估引擎：私有持有解码缓存与按检查/角色分片的结果缓存，
    基于不可变 Map 对象标识 O(1) 跳过未变更角色与域，保证输出与冷全扫完全等价。
    """

    __slots__ = (
        "_cache",
        "_prev_game",
        "_prev_all",
        "_prev_active",
        "_prev_live",
        "_per_char",
        "_assembled",
        "_static_sig",
        "_spec_funcs",
    )

    def __init__(self) -> None:
        """构造空白增量契约评估器实例（单线程/会话独占，零共享状态）。"""
        self._cache = DecodeCache()
        self._prev_game: core.GameState | None = None
        self._prev_all: frozenset[int] = frozenset()
        self._prev_active: frozenset[int] = frozenset()
        self._prev_live: frozenset[int] = frozenset()
        self._per_char: dict[str, dict[int, tuple[CheckFailure, ...]]] = {}
        self._assembled: dict[str, tuple[CheckFailure, ...]] = {}
        self._static_sig: tuple[object, ...] | None = None
        self._spec_funcs: dict[str, object] = {}

    def reset(self) -> None:
        """清空增量状态与私有解码缓存，下次 evaluate 执行冷全扫。"""
        self._cache.clear()
        self._prev_game = None
        self._prev_all = frozenset()
        self._prev_active = frozenset()
        self._prev_live = frozenset()
        self._per_char.clear()
        self._assembled.clear()
        self._static_sig = None
        self._spec_funcs.clear()

    def _run_per_char_cold(
        self, spec: CheckSpec, ctx: CheckContext
    ) -> tuple[CheckFailure, ...]:
        fn = spec.per_char
        assert fn is not None
        bucket: dict[int, tuple[CheckFailure, ...]] = {}
        out: list[CheckFailure] = []
        try:
            for cid in ctx.cids_for(spec.deps.universe):
                res = tuple(fn(ctx, cid))
                bucket[cid] = res
                if res:
                    out.extend(res)
        except Exception:
            err = (
                CheckFailure(
                    spec.check_id,
                    f"检查异常({spec.check_name})",
                    traceback.format_exc(),
                    [],
                    severity=Severity.ERROR,
                ),
            )
            self._per_char.pop(spec.check_id, None)
            self._assembled[spec.check_id] = err
            return err
        self._per_char[spec.check_id] = bucket
        assembled = tuple(out)
        self._assembled[spec.check_id] = assembled
        return assembled

    def _eval_per_char_incremental(
        self,
        spec: CheckSpec,
        ctx: CheckContext,
        diff: StateDiff,
    ) -> tuple[tuple[CheckFailure, ...], bool]:
        deps = spec.deps
        bucket = self._per_char.get(spec.check_id)
        if bucket is None or _global_deps_changed(deps, diff):
            return self._run_per_char_cold(spec, ctx), True

        removed = diff.universe_removed(deps.universe)
        added = diff.universe_added(deps.universe)
        for cid in removed:
            bucket.pop(cid, None)

        dirty_cids: set[int] = set(added)
        if deps.reads_identity_fields and diff.dirty_identity_cids:
            dirty_cids.update(diff.dirty_identity_cids)
        if deps.char_keys and not deps.char_keys.isdisjoint(
            diff.all_dirty_char_keys
        ):
            for cid, changed_keys in diff.dirty_char_keys.items():
                if not deps.char_keys.isdisjoint(changed_keys):
                    dirty_cids.add(cid)

        target_cids = ctx.cids_for(deps.universe)
        if dirty_cids:
            target_set = frozenset(target_cids)
            dirty_in_scope = [cid for cid in dirty_cids if cid in target_set]
        else:
            dirty_in_scope = []

        if not dirty_in_scope and not removed:
            cached = self._assembled.get(spec.check_id)
            if cached is not None:
                return cached, False

        fn = spec.per_char
        assert fn is not None
        try:
            for cid in dirty_in_scope:
                bucket[cid] = tuple(fn(ctx, cid))
        except Exception:
            err = (
                CheckFailure(
                    spec.check_id,
                    f"检查异常({spec.check_name})",
                    traceback.format_exc(),
                    [],
                    severity=Severity.ERROR,
                ),
            )
            self._per_char.pop(spec.check_id, None)
            self._assembled[spec.check_id] = err
            return err, True

        out: list[CheckFailure] = []
        for cid in target_cids:
            res = bucket.get(cid)
            if res:
                out.extend(res)
        assembled = tuple(out)
        self._assembled[spec.check_id] = assembled
        return assembled, True

    def _cross_char_dirty(
        self, deps: CheckDeps, diff: StateDiff, ctx: CheckContext
    ) -> bool:
        if _global_deps_changed(deps, diff):
            return True
        if deps.reads_identity_fields and diff.identity_map_changed:
            return True
        if diff.universe_membership_changed(deps.universe):
            return True
        if deps.char_keys and not deps.char_keys.isdisjoint(
            diff.all_dirty_char_keys
        ):
            if deps.universe is CharacterUniverse.ALL:
                return True
            target_set = frozenset(ctx.cids_for(deps.universe))
            for cid, changed_keys in diff.dirty_char_keys.items():
                if cid in target_set and not deps.char_keys.isdisjoint(
                    changed_keys
                ):
                    return True
        return False

    def evaluate(
        self,
        game: core.GameState,
        *,
        include_external_config: bool = True,
    ) -> CheckReport:
        """评估不可变 GameState；首次调用冷全扫，后续调用按对象标识增量跳过未变项。"""
        specs = get_check_specs()
        ctx = CheckContext(game, cache=self._cache)
        cur_static = _static_sig()
        static_changed = self._static_sig != cur_static
        cold = self._prev_game is None
        diff = (
            None
            if cold
            else compute_diff(
                cast(core.GameState, self._prev_game),
                game,
                self._prev_all,
                self._prev_active,
                self._prev_live,
                ctx,
            )
        )

        failures: list[CheckFailure] = []
        checked: list[str] = []
        skipped: list[str] = []

        for cid, spec in specs.items():
            deps = spec.deps
            if not include_external_config and deps.reads_external_config:
                continue
            spec_changed = self._spec_funcs.get(cid) is not spec.func
            if spec_changed:
                self._per_char.pop(cid, None)
                self._assembled.pop(cid, None)
                self._spec_funcs[cid] = spec.func

            if (
                cold
                or diff is None
                or spec_changed
                or deps.always_run
                or deps.reads_external_config
            ):
                if spec.per_char is not None:
                    res = self._run_per_char_cold(spec, ctx)
                else:
                    res = _run_spec_full(spec, ctx)
                    self._assembled[cid] = res
                failures.extend(res)
                checked.append(cid)
                continue

            if deps.scope is CheckScope.STATIC:
                if not static_changed and cid in self._assembled:
                    failures.extend(self._assembled[cid])
                    skipped.append(cid)
                else:
                    res = _run_spec_full(spec, ctx)
                    self._assembled[cid] = res
                    failures.extend(res)
                    checked.append(cid)
                continue

            if deps.scope is CheckScope.GLOBAL:
                if cid in self._assembled and not _global_deps_changed(
                    deps, diff
                ):
                    failures.extend(self._assembled[cid])
                    skipped.append(cid)
                else:
                    res = _run_spec_full(spec, ctx)
                    self._assembled[cid] = res
                    failures.extend(res)
                    checked.append(cid)
                continue

            if (
                deps.scope is CheckScope.PER_CHARACTER
                and spec.per_char is not None
            ):
                res, ran = self._eval_per_char_incremental(spec, ctx, diff)
                failures.extend(res)
                if ran:
                    checked.append(cid)
                else:
                    skipped.append(cid)
                continue

            if cid in self._assembled and not self._cross_char_dirty(
                deps, diff, ctx
            ):
                failures.extend(self._assembled[cid])
                skipped.append(cid)
            else:
                res = _run_spec_full(spec, ctx)
                self._assembled[cid] = res
                failures.extend(res)
                checked.append(cid)

        self._prev_game = game
        self._prev_all = ctx.identity_set
        self._prev_active = ctx.active_set
        self._prev_live = frozenset(ctx.live_cids)
        self._static_sig = cur_static
        return _build_report(failures, checked, skipped, incremental=not cold)
