"""
行动历史值模型与纯函数状态查询
==============================
定义不可变已完成行动记录 ActionRecord、最近 5 条 FIFO 有界更新函数以及
面向 GameState / RustGameState 的纯函数查询接口（记录经 kernel.EndAction 收尾的行动）；
原生扩展符号齐全时优先走 Rust 热路径，缺失或版本不完整时退回严格等价的纯 Python 实现。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from Script.Kernel import core
from Script.Kernel._native import load_native

PLUGIN_ID = "action_history"
""" 行动历史插件逻辑标识 """
HISTORY_KEY = "action_history.recent"
""" 角色数据中保存最近已完成行动记录元组的持久化键名 """
MAX_HISTORY = 5
""" 每个角色保留的最近已完成行动最大条数 """

_RECORD_FIELDS = frozenset(
    (
        "action_id",
        "action_data",
        "start",
        "duration",
        "status",
        "interrupted_at",
    )
)
_NATIVE_EXPORTS = (
    "action_history_append_from_data",
    "action_history_last_id_from_data",
    "action_history_plugin_info",
)


def _active_rust() -> Any:
    """返回具备行动历史原生导出的 _erark_rust 模块，缺失或符号不全时返回 None。"""
    rust = _rust
    if rust is not None and all(hasattr(rust, n) for n in _NATIVE_EXPORTS):
        return rust
    return None


_rust = load_native()


def _parse_completed_status(raw: object) -> core.ActionStatus:
    """校验并解析已完成行动状态，拒绝 in_progress 与未知状态值。"""
    if type(raw) is core.ActionStatus:
        status = raw
    elif type(raw) is str:
        try:
            status = core.ActionStatus(raw)
        except ValueError as exc:
            raise ValueError(f"unknown action status {raw!r}") from exc
    else:
        raise TypeError("status must be an ActionStatus or str")
    if status is core.ActionStatus.IN_PROGRESS:
        raise ValueError(
            "action_history only records finished or interrupted actions"
        )
    return status


@dataclass(frozen=True, slots=True)
class ActionRecord:
    """单条已完成或被打断的不可变行动历史记录，不存储可推导字段以避免漂移。"""

    action_id: str
    action_data: core.JSON
    start: int
    duration: int
    status: core.ActionStatus
    interrupted_at: int | None = None

    def __post_init__(self) -> None:
        """校验行动记录的类型、非负时长、完成状态与打断时刻区间不变量。"""
        if type(self.action_id) is not str:
            raise TypeError("action_id must be exact str")
        if type(self.start) is not int or type(self.duration) is not int:
            raise TypeError("start and duration must be exact int")
        if self.duration < 0:
            raise ValueError("duration must be non-negative")
        if type(self.status) is not core.ActionStatus:
            raise TypeError("status must be an ActionStatus")
        if self.status is core.ActionStatus.IN_PROGRESS:
            raise ValueError(
                "action_history only records finished or interrupted actions"
            )
        if self.status is core.ActionStatus.FINISHED:
            if self.interrupted_at is not None:
                raise ValueError("finished action cannot have interrupted_at")
            return
        at = self.interrupted_at
        if type(at) is not int:
            raise TypeError("interrupted action requires int interrupted_at")
        if not (self.start <= at < self.start + self.duration):
            raise ValueError(
                "interrupted_at must satisfy start <= interrupted_at < start + duration"
            )

    @property
    def end_time(self) -> int:
        """行动实际结束分钟：被打断时为 interrupted_at，否则为 start + duration。"""
        if (
            self.status is core.ActionStatus.INTERRUPTED
            and self.interrupted_at is not None
        ):
            return self.interrupted_at
        return self.start + self.duration

    @property
    def elapsed(self) -> int:
        """行动实际持续分钟数（end_time - start）。"""
        return self.end_time - self.start

    @classmethod
    def from_action(cls, act: Any) -> ActionRecord:
        """从已完成的内核 Action 或 RustAction 构造冻结的 ActionRecord。"""
        status = _parse_completed_status(act.status)
        return cls(
            action_id=act.action_id,
            action_data=core.frozen(act.action_data),
            start=act.start,
            duration=act.duration,
            status=status,
            interrupted_at=act.interrupted_at,
        )

    def to_mapping(self) -> core.StateData:
        """将记录序列化为仅含 6 个规范字段的冻结持久化映射。"""
        return core.frozen_data(
            {
                "action_id": self.action_id,
                "action_data": self.action_data,
                "start": self.start,
                "duration": self.duration,
                "status": self.status.value,
                "interrupted_at": self.interrupted_at,
            }
        )

    @classmethod
    def from_mapping(cls, raw: object) -> ActionRecord:
        """严格校验并从持久化映射还原 ActionRecord，拒绝缺键、多键或非法字段。"""
        if not isinstance(raw, Mapping):
            raise ValueError("action history record must be a mapping")
        keys = set(raw.keys())
        if keys != _RECORD_FIELDS:
            extra = sorted(str(k) for k in keys - _RECORD_FIELDS)
            if extra:
                raise ValueError(f"unexpected record field {extra[0]!r}")
            missing = sorted(_RECORD_FIELDS - keys)
            raise ValueError(f"missing required record field {missing[0]!r}")
        action_id = raw["action_id"]
        if type(action_id) is not str:
            raise ValueError("action_id must be a str")
        start = raw["start"]
        duration = raw["duration"]
        if type(start) is not int or type(duration) is not int:
            raise ValueError("start and duration must be exact int")
        raw_status = raw["status"]
        if type(raw_status) is not str:
            raise ValueError("status must be a str")
        status = _parse_completed_status(raw_status)
        interrupted_at = raw["interrupted_at"]
        if status is core.ActionStatus.FINISHED:
            if interrupted_at is not None:
                raise ValueError(
                    "finished record must have null interrupted_at"
                )
        elif type(interrupted_at) is not int:
            raise ValueError(
                "interrupted record requires exact int interrupted_at"
            )
        return cls(
            action_id=action_id,
            action_data=core.frozen(raw["action_data"]),
            start=start,
            duration=duration,
            status=status,
            interrupted_at=interrupted_at,
        )


def _record_from_tuple(
    raw: tuple[str, Any, int, int, str, int | None],
) -> ActionRecord:
    """将 Rust 桥接返回的六元组包装为 ActionRecord。"""
    action_id, action_data, start, duration, status_str, interrupted_at = raw
    return ActionRecord(
        action_id=action_id,
        action_data=action_data,
        start=start,
        duration=duration,
        status=core.ActionStatus(status_str),
        interrupted_at=interrupted_at,
    )


def _parse_history_py(raw: object) -> tuple[ActionRecord, ...]:
    """按纯 Python 路径解析角色持久化历史序列并严格校验每条记录。"""
    if raw is None:
        return ()
    if not isinstance(raw, tuple):
        raise ValueError("stored action history must be a tuple")
    return tuple(ActionRecord.from_mapping(item) for item in raw)


def _validate_raw_history_py(raw: object) -> tuple[core.JSON, ...]:
    """校验现有持久化历史序列并在通过后原样保留规范条目元组。"""
    if raw is None:
        return ()
    if not isinstance(raw, tuple):
        raise ValueError("stored action history must be a tuple")
    for item in raw:
        ActionRecord.from_mapping(item)
    return cast(tuple[core.JSON, ...], raw)


def append_history_value(
    char_data: Mapping[str, core.JSON],
    action_id: str,
    action_data: core.JSON,
    start: int,
    duration: int,
    status: core.ActionStatus | str,
    interrupted_at: int | None = None,
) -> tuple[core.JSON, ...]:
    """在角色数据上追加一条已完成记录并返回裁剪至最多 5 条的冻结记录元组。"""
    rust = _active_rust()
    status_enum = _parse_completed_status(status)
    if rust is not None and isinstance(char_data, rust.PersistentMap):
        return cast(
            tuple[core.JSON, ...],
            rust.action_history_append_from_data(
                char_data,
                action_id,
                action_data,
                start,
                duration,
                status_enum.value,
                interrupted_at,
            ),
        )
    record = ActionRecord(
        action_id=action_id,
        action_data=core.frozen(action_data),
        start=start,
        duration=duration,
        status=status_enum,
        interrupted_at=interrupted_at,
    )
    existing = _validate_raw_history_py(char_data.get(HISTORY_KEY))
    kept = existing[-(MAX_HISTORY - 1) :] if MAX_HISTORY > 1 else ()
    return (*kept, record.to_mapping())


def record_completed_action(game: Any, act: Any) -> Any:
    """严格记录一条已完成行动并返回新快照；角色不存在或行动未完成时报错。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        if not isinstance(act, rust.RustAction):
            raise TypeError("RustGameState requires RustAction")
        return rust.action_history_record_state(game, act)
    record = ActionRecord.from_action(act)
    char = game.characters.get(act.who)
    if char is None:
        raise KeyError(act.who)
    updated = append_history_value(
        char.data,
        record.action_id,
        record.action_data,
        record.start,
        record.duration,
        record.status,
        record.interrupted_at,
    )
    return core.with_value(game, act.who, HISTORY_KEY, updated)


def recent_actions(game: Any, who: str) -> tuple[ActionRecord, ...]:
    """按时间先后返回角色最近最多 5 条已完成行动记录，缺失角色或键时返回空元组。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        raw = rust.action_history_recent_state(game, who)
        return tuple(_record_from_tuple(item) for item in raw)
    char = game.characters.get(who)
    if char is None:
        return ()
    if rust is not None and isinstance(char.data, rust.PersistentMap):
        raw = rust.action_history_recent_from_data(char.data)
        return tuple(_record_from_tuple(item) for item in raw)
    return _parse_history_py(char.data.get(HISTORY_KEY))


def recent_action_ids(game: Any, who: str) -> tuple[str, ...]:
    """按时间先后返回角色最近最多 5 条已完成行动的 action_id 元组。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        return cast(
            tuple[str, ...], rust.action_history_recent_ids_state(game, who)
        )
    char = game.characters.get(who)
    if char is None:
        return ()
    if rust is not None and isinstance(char.data, rust.PersistentMap):
        return cast(
            tuple[str, ...], rust.action_history_recent_ids_from_data(char.data)
        )
    return tuple(
        rec.action_id for rec in _parse_history_py(char.data.get(HISTORY_KEY))
    )


def last_action(game: Any, who: str) -> ActionRecord | None:
    """返回角色最近一次已完成行动记录，无记录或角色不存在时返回 None。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        raw = rust.action_history_last_state(game, who)
        return None if raw is None else _record_from_tuple(raw)
    char = game.characters.get(who)
    if char is None:
        return None
    if rust is not None and isinstance(char.data, rust.PersistentMap):
        raw = rust.action_history_last_from_data(char.data)
        return None if raw is None else _record_from_tuple(raw)
    recs = _parse_history_py(char.data.get(HISTORY_KEY))
    return recs[-1] if recs else None


def last_action_id(game: Any, who: str) -> str | None:
    """返回角色最近一次已完成行动的 action_id，无记录或角色不存在时返回 None。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        return cast(str | None, rust.action_history_last_id_state(game, who))
    char = game.characters.get(who)
    if char is None:
        return None
    if rust is not None and isinstance(char.data, rust.PersistentMap):
        return cast(
            str | None, rust.action_history_last_id_from_data(char.data)
        )
    recs = _parse_history_py(char.data.get(HISTORY_KEY))
    return recs[-1].action_id if recs else None


def has_recent_action(game: Any, who: str, action_id: str) -> bool:
    """判断角色最近最多 5 条已完成行动中是否包含指定 action_id。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        return bool(rust.action_history_has_recent_state(game, who, action_id))
    char = game.characters.get(who)
    if char is None:
        return False
    if rust is not None and isinstance(char.data, rust.PersistentMap):
        return bool(
            rust.action_history_has_recent_in_data(char.data, action_id)
        )
    return any(
        rec.action_id == action_id
        for rec in _parse_history_py(char.data.get(HISTORY_KEY))
    )


def recent_action_count(game: Any, who: str, action_id: str) -> int:
    """统计角色最近最多 5 条已完成行动中指定 action_id 出现的次数。"""
    rust = _active_rust()
    if rust is not None and isinstance(game, rust.RustGameState):
        return int(rust.action_history_count_recent_state(game, who, action_id))
    char = game.characters.get(who)
    if char is None:
        return 0
    if rust is not None and isinstance(char.data, rust.PersistentMap):
        return int(
            rust.action_history_count_recent_in_data(char.data, action_id)
        )
    return sum(
        1
        for rec in _parse_history_py(char.data.get(HISTORY_KEY))
        if rec.action_id == action_id
    )


def plugin_info() -> dict[str, Any] | None:
    """返回 Rust action_history 插件清单元数据，未加载原生扩展时返回 None。"""
    rust = _active_rust()
    return (
        None
        if rust is None
        else cast(dict[str, Any], rust.action_history_plugin_info())
    )
