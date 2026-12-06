"""
持久化值归一化登记表
====================
为无 map_paths 旧档解码与离场数据对齐提供按数据键分派的持久化映射归一化回调。
各领域模块在导入时为自身拥有的持久化 Map 键登记归一化回调，未登记键按原对象透传。
"""

from collections.abc import Callable, Mapping

from Script.Kernel import core, state as kernel_state

type Normalizer = Callable[[core.JSON], core.JSON]
""" 单个数据键的持久化映射归一化回调函数类型别名 """

_normalizers: dict[str, Normalizer] = {}
""" 已登记数据键到持久化值归一化回调的映射 """


def register(key: str, callback: Normalizer) -> None:
    """
    为数据键登记持久化值归一化回调；同一键重复登记时抛 RuntimeError
    Keyword arguments:
    key -- 全局或角色数据键名
    callback -- 将冻结 JSON 值归一化为预期持久化形状的回调
    """
    if key in _normalizers:
        raise RuntimeError(f"{key} is registered twice")
    _normalizers[key] = callback


def normalize(key: str, value: core.JSON) -> core.JSON:
    """
    按已登记的键归一化回调处理值；未登记的键按对象同一性原样返回
    Keyword arguments:
    key -- 全局或角色数据键名
    value -- 待归一化的冻结 JSON 值
    Return arguments:
    core.JSON -- 归一化后的值或原对象
    """
    callback = _normalizers.get(key)
    return value if callback is None else callback(value)


def as_map(value: core.JSON) -> core.JSON:
    """
    将一层映射归一化为已校验持久化 Map（已校验 Map O(1) 原样返回，保留保序子映射），
    非映射值按原对象返回
    Keyword arguments:
    value -- 待归一化的冻结 JSON 值
    Return arguments:
    core.JSON -- 已校验持久化 Map 或非映射原值
    """
    if not isinstance(value, Mapping):
        return value
    return kernel_state.frozen_data(value)
