"""
gameplay_resolution 的计划队列：旧结算代码和内核之间的行动队列桥
==============================================================
结算途中要让某个角色接着做的行动，不在当场开始，而是作为意图（intent.Intent）排进这个角色的队列
（全局键 plan.queue，经 domains.plan 读写，随存档保存）。
- plan_next 排一个行动；要求打断时委托 working.interrupt 暂存打断，角色当前的行动在这一步结束。
- 角色选行动时，PickNextAction 的输入钩子 queue_head 先看队首：有时交回队首的行动，只读不弹；
  行动开始时（starts.behave 的 begin）用 pop 弹出队首。
除了角色自己的开始与行为结束（actions.wrap_up），别的代码不写角色的当前行为，而是经这里排行动。
"""

from collections.abc import Mapping, Sequence
from typing import cast

from Script.Kernel import core
from Script.Modules.domains import plan
from Script.Modules.gameplay_resolution import intent, working

FIELD_ROOTS = frozenset({"behavior", "sp_flag", "action_info", "life"})
""" Intent.fields 的路径可以用的根 """

type Queued = tuple[str, intent.Intent]
""" 队列里的一项：行动的种类与意图 """


def _queue(who: int, game: core.GameState | None = None) -> list[Queued]:
    """
    角色的队列，只读；没有时为空列表
    Keyword arguments:
    who -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    list -- 队首在前
    """
    queue: list[Queued] = plan.queue(who, game)
    return queue


def _json(value: object) -> core.JSON:
    """
    检查并换成 JSON 原生的值，元组换成列表：开始时写入游戏状态的值和选行动时给的一样是列表
    （core.JSON 里没有列表，内核冻结 action_data 时才换成元组）
    Keyword arguments:
    value -- 值
    Return arguments:
    JSON -- 同一个值
    """
    if isinstance(value, list | tuple):
        return cast(core.JSON, [_json(item) for item in value])
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError(f"{value!r} has a key that is not a str")
        return {key: _json(item) for key, item in value.items()}
    if value is None or isinstance(value, bool | int | float | str):
        return value
    raise TypeError(f"{value!r} is not JSON")


def _fields(fields: Mapping[str, object]) -> dict[str, core.JSON]:
    """
    检查 Intent.fields：路径的根要在 FIELD_ROOTS 里，值要是 JSON
    Keyword arguments:
    fields -- 路径到值
    Return arguments:
    dict -- 路径到 JSON 值
    """
    checked: dict[str, core.JSON] = {}
    for path, value in fields.items():
        root, dot, name = path.partition(".")
        if root not in FIELD_ROOTS or not dot or not name:
            raise ValueError(f"Intent.fields 不能写 {path}")
        checked[path] = _json(value)
    return checked


def plan_next(
    who: int,
    behavior_id: str,
    minutes: int,
    *,
    kind: str = "Behavior",
    target: int | None = None,
    state: int | str | None = None,
    interrupt: bool = False,
    fields: Mapping[str, object] | None = None,
    args: Mapping[str, object] | None = None,
    move: intent.Move | None = None,
    say: str | None = None,
    premises: Sequence[str] = (),
) -> None:
    """
    给角色排下一个行动：角色下一次选行动时开始
    Keyword arguments:
    who -- 角色id
    behavior_id -- 行为id
    minutes -- 名义分钟数
    kind -- 行动的种类，action_id 为 gameplay_resolution.<kind>
    target -- 交互对象的角色id，None 时为自己
    state -- 开始时的角色状态，None 时为行为id
    interrupt -- 是否打断角色当前的行动，让他马上来选
    fields -- 开始时写在角色自己身上的值，路径（如 "behavior.move_target"）到 JSON 值
    args -- 本种类自己的参数
    move -- 开始时的移动
    say -- 开始时绘制的文本
    premises -- 开始时都要成立的前提id，由开始门检查
    """
    planned_intent = intent.Intent(
        behavior_id=behavior_id, minutes=int(minutes), queued=True
    )
    if target is not None:
        planned_intent["target"] = int(target)
    if state is not None:
        planned_intent["state"] = state
    if fields:
        planned_intent["fields"] = _fields(fields)
    if args:
        planned_intent["args"] = {
            key: _json(value) for key, value in args.items()
        }
    if move is not None:
        planned_intent["move"] = intent.Move(
            to=[str(part) for part in move["to"]], show=bool(move["show"])
        )
    if say is not None:
        planned_intent["say"] = say
    if premises:
        planned_intent["premises"] = list(premises)
    plan.set_queue(int(who), [*_queue(int(who)), (kind, planned_intent)])
    if interrupt:
        working.interrupt(who)


def plan_has(
    who: int, behavior_id: str, game: core.GameState | None = None
) -> bool:
    """
    角色的队列里是否已经排着这个行动
    Keyword arguments:
    who -- 角色id
    behavior_id -- 行为id
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    bool -- 排着时为真
    """
    return any(
        item["behavior_id"] == behavior_id for _, item in _queue(who, game)
    )


def planned(
    who: int, game: core.GameState | None = None
) -> list[intent.Intent]:
    """
    角色排着的行动的意图，队首在前（副本）
    Keyword arguments:
    who -- 角色id
    game -- 给出时只读这个状态，没有时读当前缓冲区
    Return arguments:
    list -- 意图
    """
    return [intent.Intent(**item) for _, item in _queue(int(who), game)]


def pop(who: int) -> intent.Intent:
    """
    弹出角色的队首：行动开始时（begin）对 queued 的意图调用
    Keyword arguments:
    who -- 角色id
    Return arguments:
    Intent -- 弹出的意图
    """
    queue = _queue(int(who))
    _, item = queue.pop(0)
    plan.set_queue(int(who), queue)
    return item


@core.input_hook(core.pick_next_action)
def queue_head(
    who: str,
) -> tuple[str] | core.Intercept[core.Action]:
    """
    角色选下一个行动：队列里有时答出队首的行动（不弹出，开始时才弹），队列空时原样交给内层
    Keyword arguments:
    who -- 角色键
    Return arguments:
    Intercept -- 队首的行动；队列空时为原样交给内层的参数
    """
    queue = _queue(int(who))
    if not queue:
        return (who,)
    kind, head = queue[0]
    return core.Intercept(intent.behavior_action(int(who), head, kind))
