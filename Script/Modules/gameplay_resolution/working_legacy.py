"""
working 工作集的 erArk 历史领域适配器
=====================================
将与 erArk 领域强耦合的离场资格校验、身份表读取与读档离场对齐逻辑从 working.py 与
working_values.py 分离出来，使事务型工作集核心保持与领域模块解耦。
"""

from collections.abc import Callable

from Script.Kernel import core, state as kernel_state
from Script.Modules.gameplay_resolution import working_values as _wv


def require_eligible(cid: int) -> None:
    """校验待加入在编名册的干员是否满足 erArk 成长阶段与资格约束"""
    from Script.Modules.domains import roster

    roster.require_eligible(cid)


def read_identity(
    read_key: Callable[[str | None, str], core.JSON],
) -> core.JSON:
    """通过给定读取回调获取当前身份表（identity.characters）用于离场停放判定"""
    from Script.Modules.domains import identity

    return read_key(None, identity.KEY)


def reconcile_offstage(
    game: core.GameState, offstage_key: str
) -> core.GameState:
    """Reset 用：把离场表里在编角色数据搬入角色数据并丢弃无身份角色"""
    from Script.Modules.domains import identity

    stored = core.value(game, None, offstage_key)
    raw = _wv.offstage_map(stored)
    if not raw:
        return _wv.ensure_empty_offstage(game, offstage_key, stored)
    batch = core.StateBatch(game)
    offstage_mut = kernel_state.MapBatch()
    for who, data in raw.items():
        if who in game.characters:
            held = game.characters[who].data
            if set(held) & set(data):
                raise RuntimeError(f"{who}'s data is in two places")
            for key, value in data.items():
                batch.set_value(who, key, value)
        elif identity.exists(int(who), game):
            offstage_mut[who] = data
    batch.set_value(None, offstage_key, offstage_mut.finish())
    return batch.finish()
