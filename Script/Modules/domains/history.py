"""
事件与输入记录：全局键 events.triggered、events.triggered_today、log.instructions 与 log.inputs
===============================================================================================
events.triggered 与 events.triggered_today 是持久化映射 {事件id: true}，记录触发过的事件与今日触发过的事件。
log.instructions 是 {"recent": 玩家最近的行为id（至多 RECENT_MAX 个，旧的在前）,
"daily": 每日指令输入记录的文本}。
log.inputs 是玩家最近的原始输入字符串元组，旧的在前，至多 INPUTS_MAX 条。
没有某一项时为空。事件集合按单键局部更新写入，值没变时不写。
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from Script.Kernel import core, schema, state as kernel_state
from plugins import working_buffer as working
from Script.Modules.save_load import pickled

TRIGGERED = "events.triggered"
""" 触发过的事件的全局键 """
TODAY = "events.triggered_today"
""" 今日触发过的事件的全局键 """
LOG = "log.instructions"
""" 玩家指令记录的全局键 """
RECENT_MAX = 10
""" 最近的行为id 至多记几个 """
INPUTS = "log.inputs"
""" 玩家最近的输入的全局键 """
INPUTS_MAX = 21
""" 最近的输入至多记几条 """

working.register(TRIGGERED, kernel_state.EMPTY_DATA)
working.register(TODAY, kernel_state.EMPTY_DATA)
working.register(LOG, {"recent": (), "daily": ""})
working.register(INPUTS, ())
schema.declare_family(TRIGGERED, "global", schema.Bool(False), sparse=True)
schema.declare_family(TODAY, "global", schema.Bool(False), sparse=True)
schema.declare_struct(
    LOG,
    "global",
    {
        "recent": schema.Vec(schema.ColumnKind.ENUM, RECENT_MAX, ()),
        "daily": schema.Bag(""),
    },
    default={"recent": (), "daily": ""},
    sparse=False,
)
schema.declare_bag(INPUTS, "global", default=())


def _ids(key: str) -> Mapping[str, bool]:
    return cast(Mapping[str, bool], working.get(None, key))


def triggered(event_id: str) -> bool:
    """
    事件触发过时为 True
    Keyword arguments:
    event_id -- 事件id
    """
    return event_id in _ids(TRIGGERED)


def triggered_today(event_id: str) -> bool:
    """
    事件今天触发过时为 True
    Keyword arguments:
    event_id -- 事件id
    """
    return event_id in _ids(TODAY)


def _add(key: str, event_id: str) -> None:
    ids = _ids(key)
    if event_id not in ids:
        working.put(
            None,
            key,
            kernel_state.map_set(
                cast(Mapping[str, core.JSON], ids), event_id, True
            ),
        )


def trigger(event_id: str) -> None:
    """
    记下事件触发过，写进当前缓冲区
    Keyword arguments:
    event_id -- 事件id
    """
    _add(TRIGGERED, event_id)


def trigger_today(event_id: str) -> None:
    """
    记下事件今天触发过，写进当前缓冲区
    Keyword arguments:
    event_id -- 事件id
    """
    _add(TODAY, event_id)


def clear_today() -> None:
    """清空今日触发过的事件，写进当前缓冲区"""
    if _ids(TODAY):
        working.put(None, TODAY, kernel_state.EMPTY_DATA)


def triggered_ids() -> set[str]:
    """触发过的全部事件id"""
    return set(_ids(TRIGGERED))


def today_ids() -> set[str]:
    """今日触发过的全部事件id"""
    return set(_ids(TODAY))


def today_count() -> int:
    """今日触发过的事件数"""
    return len(_ids(TODAY))


def recent() -> list[str]:
    """
    玩家最近的行为id，旧的在前
    Return arguments:
    list -- 新的列表
    """
    return list(cast(Sequence[str], working.get_field(None, LOG, "recent", ())))


def daily() -> str:
    """
    每日指令输入记录的文本
    Return arguments:
    str -- 文本
    """
    return cast(str, working.get_field(None, LOG, "daily", ""))


def _put_log(recent_ids: Sequence[str], daily_text: str) -> None:
    new_recent = tuple(recent_ids)
    old_recent = tuple(
        cast(Sequence[str], working.get_field(None, LOG, "recent", ()))
    )
    old_daily = cast(str, working.get_field(None, LOG, "daily", ""))
    if old_recent != new_recent or old_daily != daily_text:
        working.put(None, LOG, {"recent": new_recent, "daily": daily_text})


def note_instruction(record: str, behavior_id: str) -> None:
    """
    玩家的一个行为结算时：record 接到每日记录后面，behavior_id 接到最近的行为后面，超出 RECENT_MAX 个时去掉最旧的一个
    Keyword arguments:
    record -- 这次的指令输入记录文本
    behavior_id -- 行为id
    """
    ids = [*recent(), behavior_id]
    if len(ids) > RECENT_MAX:
        ids.pop(0)
    _put_log(ids, daily() + record)


def set_recent(behavior_ids: Sequence[str]) -> None:
    """
    换掉最近的行为id
    Keyword arguments:
    behavior_ids -- 行为id，旧的在前
    """
    _put_log(behavior_ids, daily())


def add_daily(text: str) -> None:
    """
    每日记录后面接一段文本
    Keyword arguments:
    text -- 文本
    """
    _put_log(recent(), daily() + text)


def clear_daily() -> None:
    """清空每日记录"""
    _put_log(recent(), "")


def take_daily(write: Callable[[str], object]) -> None:
    """
    先将当前每日指令记录文本传入 write，待 write 正常返回后再清空每日记录。
    若 write 抛出异常，异常直接向上传播，每日记录保持不变。
    Keyword arguments:
    write -- Callable[[str], object]，接收每日指令记录文本的写入回调
    Return arguments:
    None -- 无返回值
    """
    write(daily())
    clear_daily()


def inputs(game: core.GameState | None = None) -> list[str]:
    """
    玩家最近的输入，旧的在前
    Keyword arguments:
    game -- 给出时只读这个 GameState，没有时读当前缓冲区
    Return arguments:
    list -- 新的列表
    """
    return list(cast(Sequence[str], working.get(None, INPUTS, game)))


def _appended(old: Sequence[str], orders: Sequence[str]) -> tuple[str, ...]:
    return (*old, *orders)[-INPUTS_MAX:]


def add_inputs(orders: Sequence[str]) -> None:
    """
    将 orders 依次接到最近的输入后面，只保留最新的 INPUTS_MAX 条，值有变化时写进当前缓冲区
    Keyword arguments:
    orders -- 要追加的输入序列，旧的在前
    """
    new = _appended(inputs(), orders)
    if new != tuple(inputs()):
        working.put(None, INPUTS, new)


def with_inputs(game: core.GameState, orders: Sequence[str]) -> core.GameState:
    """
    返回在 game 的 log.inputs 后面依次接上 orders 的 GameState，只保留最新的 INPUTS_MAX 条
    Keyword arguments:
    game -- 起点状态
    orders -- 要追加的输入序列，旧的在前
    Return arguments:
    GameState -- 更新后的状态，orders 为空时原样返回 game
    """
    if not orders:
        return game
    new = _appended(inputs(game), orders)
    return core.with_value(game, None, INPUTS, new)


def adopt_old_save(loaded_dict: dict[str, Any], version: int) -> int:
    """
    读档时调用，从存档缓存取出 input_cache、两个事件记录与两个指令记录并写进当前缓冲区。
    事件记录按 sorted 的顺序记下，取出的字段会从 loaded_dict 中删掉
    Keyword arguments:
    loaded_dict -- 存档缓存的属性表，原地修改
    version -- 存档的版本，旧存档为 0
    Return arguments:
    int -- 补上或换掉的项数，计法同 save_handle.update_dict_with_default
    """
    default: dict[str, Any] = {
        "taiggered_event_record": set(),
        "today_taiggered_event_record": set(),
        "pl_pre_behavior_instruce": [],
        "daily_intsruce": [],
    }
    typed, typed_count = pickled.take(loaded_dict, {"input_cache": []}, version)
    if typed:
        new = tuple(typed["input_cache"])
        if new != tuple(inputs()):
            working.put(None, INPUTS, new)
    found, count = pickled.take(loaded_dict, default, version)
    if not found:
        return typed_count
    for key, name in (
        (TRIGGERED, "taiggered_event_record"),
        (TODAY, "today_taiggered_event_record"),
    ):
        batch = kernel_state.MapBatch()
        for eid in sorted(found[name]):
            batch[eid] = True
        new_ids = batch.finish()
        if not working.same(_ids(key), new_ids):
            working.put(None, key, new_ids)
    daily_raw = found["daily_intsruce"]
    daily_text = daily_raw if isinstance(daily_raw, str) else "".join(daily_raw)
    _put_log(found["pl_pre_behavior_instruce"], daily_text)
    return count + typed_count
