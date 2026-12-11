"""规则编译器使用的玩法层只读逃逸绑定与宿主回调解析器。"""

from collections.abc import Callable
from typing import Any

from Script.Design.handle_premise import handle_premise_place
from Script.Kernel import core
from Script.Modules.domains import (
    abilities,
    action_info,
    activity,
    body_manage,
    chara_life,
    h_state,
    physical_exam,
    pregnancy,
    relations,
)
from plugins import rulec

__all__ = (
    "bind_gameplay_escapes",
    "resolve_escape_callback",
)

_POS_IDS: dict[tuple[str, ...], int] = {}

_FIXED_OPS: tuple[tuple[str, str], ...] = (
    ("num.Num", "identity"),
    ("num.from_int", "from_int"),
    ("num.whole", "floor"),
    ("num.shown", "floor"),
    ("num.to_float", "to_float"),
)

_SELF_FAMILY_ESCAPES: tuple[tuple[str, str, str], ...] = (
    (
        "relations.assistant_services",
        relations.assistant_services.key,
        "read_assistant_service",
    ),
    ("body_manage.of", body_manage.KEY, "read_body_manage"),
    ("abilities.talent", abilities.TALENT, "read_talent"),
    (
        "chara_life.entertainment_type",
        chara_life.entertainment_type.key,
        "read_entertainment_type",
    ),
)

_MOD_QUAL = "Script.Modules.gameplay_resolution._rulebook_escapes"


def read_vec_item(cid: int, slot_id: int, idx: int) -> int:
    """从当前活跃 World 的字符向量列读取单个整数元素。"""
    world = core.world()
    row = world.row_of(str(cid))
    seq = world.get_col(row, slot_id)
    assert isinstance(seq, tuple)
    item = seq[idx]
    assert isinstance(item, int)
    return int(item)


def read_assistant_service(cid: int, key: int) -> int:
    """只读查询角色指定助理服务编号的当前选项值。"""
    return int(relations.assistant_services(cid)[key])


def read_body_manage(cid: int, key: int) -> int:
    """只读查询角色指定身体管理条目的当前数值。"""
    return int(body_manage.of(cid)[key])


def read_talent(cid: int, key: int) -> int:
    """只读查询角色指定素质编号的当前数值。"""
    return int(abilities.talent(cid)[key])


def read_entertainment_type(cid: int, idx: int) -> int:
    """只读查询角色指定娱乐时段的娱乐活动类型编号。"""
    return int(chara_life.entertainment_type(cid)[idx])


def read_position_id(cid: int) -> int:
    """将角色当前场景坐标元组驻留为进程内确定性整数标识。"""
    pos = activity.position_tuple(cid)
    if not pos:
        return 0
    pid = _POS_IDS.get(pos)
    if pid is None:
        pid = len(_POS_IDS) + 1
        _POS_IDS[pos] = pid
    return pid


def read_body_item_on(cid: int, item_id: int) -> int:
    """只读查询角色指定身体道具是否启用并返回 0/1。"""
    return 1 if h_state.body_item_on(cid, item_id) else 0


def _make_scene_tag_cb(symbols: tuple[str, ...]) -> Callable[[int, int], int]:
    """构造按常量符号表解码场景标签的只读地点标签判定回调。"""

    def _cb(cid: int, sym_idx: int) -> int:
        tag = symbols[sym_idx]
        return (
            1
            if handle_premise_place.common_place_judge_by_SceneTag(cid, tag)
            else 0
        )

    return _cb


def _make_physical_exam_has_cb(
    symbols: tuple[str, ...],
) -> Callable[[int, int], int]:
    """构造按常量符号表解码体检队列键的只读成员检查回调。"""

    def _cb(sym_idx: int, cid: int) -> int:
        return 1 if physical_exam.has(symbols[sym_idx], cid) else 0

    return _cb


def bind_gameplay_escapes(
    env: rulec.CompileEnv, snap: rulec.SchemaSnapshot
) -> None:
    """将玩法层定点原语、结构体视图、向量/表族与地点只读逃逸绑定到 CompileEnv。"""
    ap, ak = rulec.AccessorPattern, rulec.AccessorKind
    empty_rs = rulec.ReadSet()
    for path, fop in _FIXED_OPS:
        env.bind_accessor(ap(path, ak.FIXED_OP, fixed_op=fop))
    env.bind_accessor(
        ap(
            "action_info.get",
            ak.CHAR_COL,
            table=action_info.KEY,
            field_arg_index=1,
            reject_kinds=frozenset(("time",)),
        )
    )
    env.bind_accessor(
        ap("activity.behavior", ak.CHAR_STRUCT, table=activity.BEHAVIOR)
    )
    env.bind_accessor(
        ap(
            "pregnancy.milk_max",
            ak.CHAR_COL,
            table=pregnancy.KEY,
            field="milk_max",
        )
    )
    env.bind_accessor(ap("identity.of", ak.IDENTITY_VIEW, field="cid"))
    env.vec_read_py_fn_id = env.register_py_escape(
        f"{_MOD_QUAL}.read_vec_item",
        read_only=True,
        read_set=empty_rs,
    )
    for path, table, fn_name in _SELF_FAMILY_ESCAPES:
        py_id = env.register_py_escape(
            f"{_MOD_QUAL}.{fn_name}",
            read_only=True,
            read_set=empty_rs,
        )
        env.bind_accessor(
            ap(
                path,
                ak.CHAR_FAMILY,
                table=table,
                py_fn_id=py_id,
                read_only=True,
                return_type=rulec.ValType.INT,
            )
        )
    env.bind_py_escape(
        "activity.position_tuple",
        f"{_MOD_QUAL}.read_position_id",
        read_only=True,
        read_set=empty_rs,
        return_type=rulec.ValType.INT,
        table=activity.POSITION,
        row_arg_index=0,
    )
    env.bind_py_escape(
        "common_place_judge_by_SceneTag",
        f"{_MOD_QUAL}.scene_tag_match",
        read_only=True,
        read_set=empty_rs,
        return_type=rulec.ValType.BOOL,
        table=activity.POSITION,
        row_arg_index=0,
    )
    env.bind_py_escape(
        "h_state.body_item_on",
        f"{_MOD_QUAL}.read_body_item_on",
        read_only=True,
        read_set=empty_rs,
        return_type=rulec.ValType.BOOL,
        table=h_state.KEY,
        field="body_item",
        row_arg_index=0,
    )
    env.bind_py_escape(
        "physical_exam.has",
        f"{_MOD_QUAL}.physical_exam_has",
        read_only=True,
        read_set=rulec.ReadSet(
            global_cols=frozenset(
                snap.global_slot(k).slot_id for k in physical_exam.ID_LISTS
            )
        ),
        return_type=rulec.ValType.BOOL,
    )


_DIRECT_ESCAPES: dict[str, Callable[..., Any]] = {
    f"{_MOD_QUAL}.read_vec_item": read_vec_item,
    f"{_MOD_QUAL}.read_assistant_service": read_assistant_service,
    f"{_MOD_QUAL}.read_body_manage": read_body_manage,
    f"{_MOD_QUAL}.read_talent": read_talent,
    f"{_MOD_QUAL}.read_entertainment_type": read_entertainment_type,
    f"{_MOD_QUAL}.read_position_id": read_position_id,
    f"{_MOD_QUAL}.read_body_item_on": read_body_item_on,
}


def resolve_escape_callback(
    qualname: str, symbols: tuple[str, ...]
) -> Callable[..., Any] | None:
    """将编译产物中的只读逃逸全限定名解析为接收 VM 整数参数的宿主回调。"""
    if qualname == f"{_MOD_QUAL}.scene_tag_match":
        return _make_scene_tag_cb(symbols)
    if qualname == f"{_MOD_QUAL}.physical_exam_has":
        return _make_physical_exam_has_cb(symbols)
    return _DIRECT_ESCAPES.get(qualname)
