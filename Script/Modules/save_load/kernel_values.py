"""
save_load 的内核值编解码：Fraction 标签与全树持久化 Map 往返
============================================================
将内核冻结的 JSON 值与磁盘 JSON 互相转换：
- Fraction 写为 {"$frac": str(分数)}，单键 "$frac" 且值为字符串的映射拒绝编码；
- 非字符串映射键在编码阶段立即抛 TypeError，避免 json.dumps 静默强转丢项；
- 解码时整棵 JSON 树中除 Fraction 标签对象外的所有 JSON 对象统一还原为已校验持久化 Map，
  数组还原为元组；不再依赖外挂 map_paths 路径表或按需归一化白名单。
"""

from collections.abc import Mapping
from enum import Enum
from fractions import Fraction
from typing import Any

from Script.Kernel import core, state as kernel_state_mod

FRAC = "$frac"
""" 存档里 Fraction 的标签 """


def is_frac_object(value: Mapping[Any, Any]) -> bool:
    """
    判断映射是否为存档 Fraction 标签对象（唯一键为 "$frac" 且值为字符串）
    Keyword arguments:
    value -- 待检查的映射
    Return arguments:
    bool -- 匹配 Fraction 标签形状时为 True
    """
    return len(value) == 1 and FRAC in value and isinstance(value[FRAC], str)


def str_key(key: object) -> str:
    """
    校验映射键为字符串（或字符串枚举）并返回原生 str，其余键类型抛 TypeError
    Keyword arguments:
    key -- 待校验的映射键
    Return arguments:
    str -- 原生字符串键
    """
    if type(key) is str:
        return key
    if isinstance(key, Enum) and isinstance(key, str):
        return str.__str__(key)
    raise TypeError(f"JSON key {key!r} is not a str")


def encode_value(value: core.JSON) -> object:
    """
    将冻结的 JSON 值递归编码为 json 可写对象，把 Fraction 转为标签对象
    Keyword arguments:
    value -- 待编码的冻结 JSON 值
    Return arguments:
    object -- dict、list 或基本类型
    """
    if isinstance(value, Fraction):
        return {FRAC: str(value)}
    if isinstance(value, Mapping):
        if is_frac_object(value):
            raise TypeError(f"{value!r} reads back as a Fraction")
        return {str_key(k): encode_value(v) for k, v in value.items()}
    if isinstance(value, tuple | list):
        return [encode_value(item) for item in value]
    return value


def encode_data(
    table: Mapping[str, core.JSON],
) -> dict[str, object]:
    """
    将角色或全局持久化数据表编码为 JSON 字典
    Keyword arguments:
    table -- 角色或全局持久化数据表
    Return arguments:
    dict -- 编码后的 JSON 字典
    """
    return {
        str_key(raw_key): encode_value(item) for raw_key, item in table.items()
    }


def encode_world_data(world: core.World, who: str | None) -> dict[str, object]:
    """直接从列式 World 编码全局或单个角色的持久化数据表为 JSON 字典"""
    table = world.global_data() if who is None else world.character_data(who)
    return encode_data(table)


def decode_into_world(
    world: core.World,
    who: str | None,
    value: object,
    tagged: bool,
    skip_keys: frozenset[str] = frozenset(),
) -> None:
    """将 JSON 数据对象逐表解码并直接写入列式 World（跳过 skip_keys 中的运行态派生键）"""
    if not isinstance(value, dict):
        raise TypeError(f"{value!r} is not a JSON object")
    for raw_key, item in value.items():
        key = str_key(raw_key)
        if skip_keys and key in skip_keys:
            continue
        world.set_table(who, key, decode_value(item, tagged))


def decode_data(value: object, tagged: bool) -> core.StateData:
    """
    将 json 读回的数据表递归冻结为已校验持久化 Map
    Keyword arguments:
    value -- json 读回的 dict
    tagged -- 文件版本 1 起为真
    Return arguments:
    StateData -- 已校验持久化映射
    """
    if not isinstance(value, dict):
        raise TypeError(f"{value!r} is not a JSON object")
    if not value:
        return kernel_state_mod.EMPTY_DATA
    batch = kernel_state_mod.MapBatch()
    for raw_key, item in value.items():
        batch[str_key(raw_key)] = decode_value(item, tagged)
    return batch.finish()


def decode_value(value: object, tagged: bool) -> core.JSON:
    """
    将 json 读回的值递归冻结为内核持久化表示：除 Fraction 标签外所有 dict 转为已校验持久化 Map，
    list 转为 tuple，tagged 为真时将 Fraction 标签对象换回 Fraction
    Keyword arguments:
    value -- json 读回的原始值
    tagged -- 文件版本 1 起为真
    Return arguments:
    core.JSON -- 冻结后的内核值
    """
    if isinstance(value, dict):
        if tagged and is_frac_object(value):
            return Fraction(value[FRAC])
        if not value:
            return kernel_state_mod.EMPTY_DATA
        batch = kernel_state_mod.MapBatch()
        for raw_key, item in value.items():
            batch[str_key(raw_key)] = decode_value(item, tagged)
        return batch.finish()
    if isinstance(value, list):
        return tuple(decode_value(item, tagged) for item in value)
    if value is None or isinstance(value, bool | int | float | str):
        return value
    raise TypeError(f"{value!r} is not JSON")
