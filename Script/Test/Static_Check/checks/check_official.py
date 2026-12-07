# -*- coding: UTF-8 -*-
"""静态检查系统 - 公务队列与事件履历。不要求历史uid仍在配置表中。"""

from collections.abc import Mapping
from datetime import datetime

from Script.Modules.domains import growth, identity, official
from .. import check_registry as reg
from ..check_registry import CheckFailure
from ..context import CheckContext, resolve_ctx

_NAMES = {"OFFICIAL-01": "队列条目", "OFFICIAL-02": "事件履历"}
_QUEUE_FIELDS = (
    ("uid", str),
    ("department", int),
    ("chara_id", int),
    ("partner_id", int),
    ("add_time", datetime),
)
_O1_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.CROSS_CHARACTER,
    global_keys=frozenset({official.QUEUE, identity.KEY}),
)
_O2_DEPS = reg.CheckDeps(
    scope=reg.CheckScope.CROSS_CHARACTER,
    universe=reg.CharacterUniverse.ALL,
    char_keys=frozenset({growth.KEY}),
    global_keys=frozenset({official.HISTORY}),
)


def _f(cid: str, msg: str, ids: list[int], warn: bool = False) -> CheckFailure:
    sev = reg.Severity.WARNING if warn else reg.Severity.ERROR
    return reg.make_failure(cid, _NAMES[cid], msg, ids, severity=sev)


@reg.register_check("OFFICIAL-01", "队列条目", deps=_O1_DEPS)
def check_official_01(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """检查队列及字段类型；角色引用失效单独警示。部门id由写入方保存为int。"""
    resolved = resolve_ctx(ctx)
    if not resolved.global_stored(official.QUEUE):
        return []
    out: list[CheckFailure] = []
    for idx, item in enumerate(official.queue(resolved.game)):
        cid = item.get("chara_id")
        ids = [cid] if type(cid) is int else []
        for key, kind in _QUEUE_FIELDS:
            val = item.get(key)
            ok = type(val) is int if kind is int else isinstance(val, kind)
            loc = f"cid={cid!r} key=official_event_queue[{idx}].{key} value={val!r}"
            if not ok:
                msg = f"{loc}；须为{kind.__name__}"
                out.append(_f("OFFICIAL-01", msg, ids))
            elif (
                key in ("chara_id", "partner_id")
                and type(val) is int
                and val != 0
                and not resolved.exists(val)
            ):
                msg = f"{loc}；角色不在character_data中"
                out.append(_f("OFFICIAL-01", msg, ids, True))
    return out


@reg.register_check("OFFICIAL-02", "事件履历", deps=_O2_DEPS)
def check_official_02(ctx: CheckContext | None = None) -> list[CheckFailure]:
    """全局与角色履历条目须为dict，time为datetime，choice为非负整数。"""
    resolved = resolve_ctx(ctx)
    histories: list[tuple[int | None, str, object]] = []
    if resolved.global_stored(official.HISTORY):
        gh = official.history(resolved.game)
        histories.append((None, "official_event_history", gh))
    for chara_id in resolved.all_cids:
        raw_g = resolved.growth_raw(chara_id)
        if isinstance(raw_g, Mapping) and raw_g.get("event_history"):
            eh = getattr(resolved.growth_view(chara_id), "event_history", None)
            histories.append((chara_id, "child_growth.event_history", eh))
    out: list[CheckFailure] = []
    rule = "time须为datetime，choice须为非负整数"
    for cid, prefix, history in histories:
        if not isinstance(history, dict):
            continue
        ids: list[int] = [cid] if type(cid) is int else []
        for uid, entry in history.items():
            key = f"{prefix}[{uid!r}]"
            if not isinstance(entry, dict):
                msg = f"cid={cid!r} key={key} value={entry!r}；须为dict"
                out.append(_f("OFFICIAL-02", msg, ids))
                continue
            for field in ("time", "choice"):
                val = entry.get(field)
                ok = (
                    isinstance(val, datetime)
                    if field == "time"
                    else type(val) is int and val >= 0
                )
                if not ok:
                    msg = f"cid={cid!r} key={key}.{field} value={val!r}；{rule}"
                    out.append(_f("OFFICIAL-02", msg, ids))
    return out
