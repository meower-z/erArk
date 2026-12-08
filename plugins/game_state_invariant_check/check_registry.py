# -*- coding: UTF-8 -*-
"""
静态检查系统 - 检查项注册表、分级模型与依赖元数据
提供 Severity、CheckFailure、CheckReport、CheckDeps、CheckSpec 与 register_check 装饰器。
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    """检查失败的严重级别：error 表示严格 iff 合法存档契约违例，warning 表示启发式诊断建议。"""

    ERROR = "error"
    WARNING = "warning"


class CheckScope(StrEnum):
    """检查项的依赖作用域，供方向 A 增量引擎按不可变对象标识跳过未变更检查。"""

    STATIC = "static"
    GLOBAL = "global"
    PER_CHARACTER = "per_character"
    CROSS_CHARACTER = "cross_character"


class CharacterUniverse(StrEnum):
    """按角色执行检查时覆盖的角色集合。"""

    ALL = "all"
    LIVE = "live"
    ACTIVE_NPCS = "npcs"
    PLAYER = "player"


@dataclass(frozen=True, slots=True)
class CheckDeps:
    """检查项对 GameState 的显式只读依赖声明。"""

    scope: CheckScope = CheckScope.CROSS_CHARACTER
    universe: CharacterUniverse = CharacterUniverse.ALL
    char_keys: frozenset[str] = frozenset()
    global_keys: frozenset[str] = frozenset()
    reads_clock: bool = False
    reads_roster: bool = False
    reads_scene_index: bool = False
    reads_identity_fields: bool = False
    reads_player_keys: frozenset[str] = frozenset()
    reads_external_config: bool = False
    always_run: bool = False


_DEFAULT_DEPS = CheckDeps(scope=CheckScope.CROSS_CHARACTER, always_run=True)


def _normalize_severity(
    message: str, severity: Severity | str | None
) -> Severity:
    if severity is not None:
        return (
            severity if isinstance(severity, Severity) else Severity(severity)
        )
    if message.startswith("[warning] "):
        return Severity.WARNING
    return Severity.ERROR


class CheckFailure:
    """
    单条静态检查失败记录，携带显式 severity（error / warning）。
    Keyword arguments:
    check_id -- 检查项唯一编号，例如 "CORE-01"
    check_name -- 检查项中文名称，例如 "角色索引一致性"
    message -- 失败详情描述文本
    involved_character_ids -- 涉及本次失败的角色id列表
    severity -- 严重级别，省略时按历史 [warning] 前缀推断并默认为 error
    """

    def __init__(
        self,
        check_id: str,
        check_name: str,
        message: str,
        involved_character_ids: list[int] | None = None,
        severity: Severity | str | None = None,
    ) -> None:
        """构造一条检查失败记录。"""
        self.check_id: str = check_id
        self.check_name: str = check_name
        self.message: str = message
        self.involved_character_ids: list[int] = (
            list(involved_character_ids)
            if involved_character_ids is not None
            else []
        )
        self.severity: Severity = _normalize_severity(message, severity)

    @property
    def is_error(self) -> bool:
        """是否为严格契约 error 级别失败。"""
        return self.severity is Severity.ERROR

    @property
    def is_warning(self) -> bool:
        """是否为启发式 advisory warning 级别失败。"""
        return self.severity is Severity.WARNING

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CheckFailure):
            return NotImplemented
        return (
            self.check_id == other.check_id
            and self.check_name == other.check_name
            and self.message == other.message
            and self.involved_character_ids == other.involved_character_ids
            and self.severity is other.severity
        )

    def __repr__(self) -> str:
        return (
            f"CheckFailure({self.check_id!r}, {self.check_name!r}, "
            f"{self.message!r}, {self.involved_character_ids!r}, "
            f"severity={self.severity.value!r})"
        )


@dataclass(frozen=True, slots=True)
class CheckReport:
    """一次静态契约评估的不可变结果报告，分离 error 契约违例与 warning 建议。"""

    failures: tuple[CheckFailure, ...]
    errors: tuple[CheckFailure, ...]
    warnings: tuple[CheckFailure, ...]
    checked_ids: tuple[str, ...]
    skipped_ids: tuple[str, ...]
    incremental: bool = False

    @property
    def ok(self) -> bool:
        """严格 iff 合法存档判定：当且仅当不存在任何 error 级别失败时为 True。"""
        return not self.errors


@dataclass(frozen=True, slots=True)
class CheckSpec:
    """已注册检查项的完整元数据，供纯函数契约引擎与增量评估器调度。"""

    check_id: str
    check_name: str
    func: Callable[..., list[CheckFailure]]
    deps: CheckDeps
    per_char: Callable[[Any, int], list[CheckFailure]] | None = None
    accepts_ctx: bool = False


_check_registry: dict[str, tuple[str, Callable[..., list[CheckFailure]]]] = {}
_check_specs: dict[str, CheckSpec] = {}


def register_check(
    check_id: str,
    check_name: str,
    *,
    deps: CheckDeps | None = None,
    per_char: Callable[[Any, int], list[CheckFailure]] | None = None,
    accepts_ctx: bool | None = None,
) -> Callable[
    [Callable[..., list[CheckFailure]]], Callable[..., list[CheckFailure]]
]:
    """
    检查项注册装饰器，登记函数到全局检查注册表并记录可选依赖元数据与单角色入口。
    """

    def decorator(
        func: Callable[..., list[CheckFailure]],
    ) -> Callable[..., list[CheckFailure]]:
        registered = _check_registry.get(check_id)
        if registered is not None:
            old_func = registered[1]
            if (old_func.__module__, old_func.__qualname__) != (
                func.__module__,
                func.__qualname__,
            ):
                raise ValueError(f"静态检查项id重复注册: {check_id}")
        _check_registry[check_id] = (check_name, func)
        resolved_deps = deps if deps is not None else _DEFAULT_DEPS
        resolved_ctx = (
            accepts_ctx
            if accepts_ctx is not None
            else (deps is not None or per_char is not None)
        )
        _check_specs[check_id] = CheckSpec(
            check_id=check_id,
            check_name=check_name,
            func=func,
            deps=resolved_deps,
            per_char=per_char,
            accepts_ctx=resolved_ctx,
        )
        return func

    return decorator


def get_all_checks() -> (
    dict[str, tuple[str, Callable[..., list[CheckFailure]]]]
):
    """返回当前已注册检查项的浅拷贝映射 check_id -> (名称, 检查函数)。"""
    return dict(_check_registry)


def get_check_specs() -> dict[str, CheckSpec]:
    """返回与 _check_registry 同步的完整检查项元数据映射。"""
    specs: dict[str, CheckSpec] = {}
    for check_id, (check_name, func) in _check_registry.items():
        spec = _check_specs.get(check_id)
        if (
            spec is not None
            and spec.func is func
            and spec.check_name == check_name
        ):
            specs[check_id] = spec
        else:
            specs[check_id] = CheckSpec(
                check_id=check_id,
                check_name=check_name,
                func=func,
                deps=_DEFAULT_DEPS,
            )
    return specs


def make_failure(
    check_id: str,
    check_name: str,
    message: str,
    involved_character_ids: list[int] | None = None,
    *,
    severity: Severity | str | None = None,
) -> CheckFailure:
    """简洁构造一条带结构化严重级别的 CheckFailure。"""
    return CheckFailure(
        check_id,
        check_name,
        message,
        involved_character_ids,
        severity=severity,
    )
