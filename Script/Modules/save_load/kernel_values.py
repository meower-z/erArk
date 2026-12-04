"""
save_load 的内核值编解码：Fraction 标签与持久化 Map 路径表
==========================================================
将内核冻结的 JSON 值与磁盘 JSON 互相转换：
- Fraction 写为 {"$frac": str(分数)}，单键 "$frac" 且值为字符串的映射拒绝编码；
- 非字符串映射键在编码阶段立即抛 TypeError，避免 json.dumps 静默强转丢项；
- 编码时按文档路径记录每个 immutables.Map 的位置，不引入内联标签；
- 解码时校验 map_paths 并构建前缀树，命中路径还原为已校验持久化 Map，
  其余普通对象还原为保序 MappingProxyType；非法、重复或无法解析的路径抛 SaveRefused。
"""

from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from fractions import Fraction
from types import MappingProxyType
from typing import Any, cast

from immutables import Map

from Script.Kernel import core, state as kernel_state_mod
from Script.Modules.save_load import index

FRAC = "$frac"
""" 存档里 Fraction 的标签 """
MAP_PATHS = "map_paths"
""" 存档顶层记录持久化 Map 路径表的键名 """

type PathSegment = str | int
""" JSON 路径单段：对象字符串键或非负数组下标 """
type JsonPath = tuple[PathSegment, ...]
""" 不可变 JSON 路径元组 """


class MapPathNode:
    """持久化 Map 路径前缀树节点，用于在解码阶段按路径 O(1) 判定映射类型"""

    __slots__ = ("is_map", "children")

    def __init__(self) -> None:
        """初始化空的路径前缀树节点"""
        self.is_map: bool = False
        self.children: dict[PathSegment, MapPathNode] = {}

    def child(self, segment: PathSegment) -> "MapPathNode | None":
        """
        按单段键名或下标查找子节点，不存在时返回 None
        Keyword arguments:
        segment -- 对象键名或非负数组下标
        Return arguments:
        MapPathNode | None -- 命中的子节点或 None
        """
        return self.children.get(segment)

    def walk(self, *segments: PathSegment) -> "MapPathNode | None":
        """
        沿多段路径向下查找子节点，任一段缺失时返回 None
        Keyword arguments:
        segments -- 依次向下查找的路径段
        Return arguments:
        MapPathNode | None -- 命中的子节点或 None
        """
        node: MapPathNode | None = self
        for segment in segments:
            if node is None:
                return None
            node = node.children.get(segment)
        return node

    def mark(self, path: Sequence[PathSegment]) -> None:
        """
        将规范化路径写入前缀树并将末端节点标记为持久化 Map
        Keyword arguments:
        path -- 已校验的非空路径段序列
        """
        node = self
        for segment in path:
            nxt = node.children.get(segment)
            if nxt is None:
                nxt = MapPathNode()
                node.children[segment] = nxt
            node = nxt
        node.is_map = True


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


def _path_sort_key(
    path: Sequence[PathSegment],
) -> tuple[tuple[int, int, str], ...]:
    """
    为路径生成确定的排序键，保证字符串段与整型下标可稳定比较
    Keyword arguments:
    path -- 路径段序列
    Return arguments:
    tuple -- 可直接比较的三元组序列
    """
    return tuple(
        (0, 0, segment) if type(segment) is str else (1, cast(int, segment), "")
        for segment in path
    )


def sort_paths(paths: list[list[PathSegment]]) -> list[list[PathSegment]]:
    """
    将记录的持久化 Map 路径列表按规范字典序原地排序并返回
    Keyword arguments:
    paths -- 路径列表
    Return arguments:
    list -- 排好序的路径列表
    """
    paths.sort(key=_path_sort_key)
    return paths


def _encode(
    value: object,
    path: list[PathSegment],
    map_paths: list[list[PathSegment]] | None,
) -> object:
    """
    递归编码单个值，将 Fraction 转为标签对象并记录遇到的每个 immutables.Map 路径
    Keyword arguments:
    value -- 待编码值
    path -- 当前复用的路径栈
    map_paths -- 可选输出列表，为 None 时不记录路径
    Return arguments:
    object -- dict、list 或基本类型
    """
    if isinstance(value, Fraction):
        return {FRAC: str(value)}
    if isinstance(value, Mapping):
        if is_frac_object(value):
            raise TypeError(f"{value!r} reads back as a Fraction")
        if map_paths is not None and isinstance(value, Map):
            map_paths.append(list(path))
        out: dict[str, object] = {}
        for raw_key, item in value.items():
            key = str_key(raw_key)
            path.append(key)
            try:
                out[key] = _encode(item, path, map_paths)
            finally:
                path.pop()
        return out
    if isinstance(value, tuple | list):
        items: list[object] = []
        for idx, item in enumerate(value):
            path.append(idx)
            try:
                items.append(_encode(item, path, map_paths))
            finally:
                path.pop()
        return items
    return value


def encode_value(
    value: core.JSON,
    prefix: Sequence[PathSegment] = (),
    map_paths: list[list[PathSegment]] | None = None,
) -> object:
    """
    将冻结的 JSON 值编码为 json 可写对象，并可选向 map_paths 追加所有持久化 Map 路径
    Keyword arguments:
    value -- 待编码的冻结 JSON 值
    prefix -- 当前值在存档文档中的路径前缀
    map_paths -- 可选输出列表，记录每个 immutables.Map 的完整路径
    Return arguments:
    object -- dict、list 或基本类型
    """
    return _encode(value, list(prefix), map_paths)


def encode_data(
    table: Mapping[str, core.JSON],
    prefix: Sequence[PathSegment],
    map_paths: list[list[PathSegment]],
    skip: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """
    将角色或全局数据表编码为 JSON 字典，跳过 skip 中的派生键并记录值中的 Map 路径
    Keyword arguments:
    table -- 角色或全局持久化数据表
    prefix -- 数据表在文档中的路径前缀
    map_paths -- 记录所有 immutables.Map 路径的输出列表
    skip -- 不落盘且不记录路径的派生键名集合
    Return arguments:
    dict -- 编码后的 JSON 字典
    """
    out: dict[str, object] = {}
    for raw_key, item in table.items():
        key = str_key(raw_key)
        if key in skip:
            continue
        out[key] = encode_value(item, (*prefix, key), map_paths)
    return out


def decode_data(
    value: object,
    tagged: bool,
    node: MapPathNode | None = None,
    normalizer: Callable[[str, core.JSON], core.JSON] | None = None,
) -> core.StateData:
    """
    将 json 读回的数据表冻结为已校验持久化 Map，缺 map_paths 时可用 normalizer 推断类型
    Keyword arguments:
    value -- json 读回的 dict
    tagged -- 文件版本 1 起为真
    node -- 该数据表对应的持久化 Map 前缀树节点
    normalizer -- 可选键值归一化回调，仅对无 map_paths 的旧存档提供
    Return arguments:
    StateData -- 已校验持久化映射
    """
    if not isinstance(value, dict):
        raise TypeError(f"{value!r} is not a JSON object")
    batch = kernel_state_mod.MapBatch()
    for raw_key, item in value.items():
        key = str_key(raw_key)
        child = node.child(key) if node is not None else None
        decoded = decode_value(item, tagged, child)
        batch[key] = decoded if normalizer is None else normalizer(key, decoded)
    return batch.finish()


def decode_value(
    value: object,
    tagged: bool,
    node: MapPathNode | None = None,
) -> core.JSON:
    """
    将 json 读回的值冻结为内核表示：dict 依前缀树还原为已校验 Map 或保序 MappingProxyType，
    list 转为 tuple，tagged 为真时将 Fraction 标签对象换回 Fraction
    Keyword arguments:
    value -- json 读回的原始值
    tagged -- 文件版本 1 起为真
    node -- 当前路径对应的持久化 Map 前缀树节点，为 None 表示子树中无持久化 Map
    Return arguments:
    core.JSON -- 冻结后的内核值
    """
    if isinstance(value, dict):
        if tagged and is_frac_object(value):
            return Fraction(value[FRAC])
        is_map = node is not None and node.is_map
        if is_map and not value:
            return kernel_state_mod.EMPTY_DATA
        children = node.children if node is not None else None
        decoded: dict[str, core.JSON] = {}
        for raw_key, item in value.items():
            key = str_key(raw_key)
            child = children.get(key) if children is not None else None
            decoded[key] = decode_value(item, tagged, child)
        return (
            kernel_state_mod.frozen_data(decoded)
            if is_map
            else MappingProxyType(decoded)
        )
    if isinstance(value, list):
        children = node.children if node is not None else None
        if children is None:
            return tuple(decode_value(item, tagged, None) for item in value)
        return tuple(
            decode_value(item, tagged, children.get(idx))
            for idx, item in enumerate(value)
        )
    if value is None or isinstance(value, bool | int | float | str):
        return value
    raise TypeError(f"{value!r} is not JSON")


def _is_valid_document_prefix(path: JsonPath) -> bool:
    """
    判断路径是否位于受管持久化值子树下（全局数据键、角色数据键或角色行动载荷）
    Keyword arguments:
    path -- 已校验段类型的非空路径元组
    Return arguments:
    bool -- 属于合法持久化值前缀时为 True
    """
    if len(path) >= 2 and path[0] == "data" and type(path[1]) is str:
        return True
    if len(path) >= 4 and path[0] == "characters" and type(path[1]) is str:
        if path[2] == "data" and type(path[3]) is str:
            return True
        if path[2] == "action" and path[3] == "action_data":
            return True
    return False


def _parse_path(raw_path: object) -> JsonPath:
    """
    校验单条 map_paths 路径项为非空列表且每段为 str 或非负精确 int（拒绝 bool）
    Keyword arguments:
    raw_path -- 原始路径项
    Return arguments:
    JsonPath -- 规范化后的不可变路径元组
    """
    if not isinstance(raw_path, list) or not raw_path:
        raise index.SaveRefused(f"map_paths 路径项无效：{raw_path!r}")
    segments: list[PathSegment] = []
    for segment in raw_path:
        if type(segment) is str:
            segments.append(segment)
        elif type(segment) is int and segment >= 0:
            segments.append(segment)
        else:
            raise index.SaveRefused(f"map_paths 路径段无效：{segment!r}")
    return tuple(segments)


def _resolve_map_target(
    document: dict[str, Any], path: JsonPath, tagged: bool
) -> None:
    """
    沿 path 校验文档逐层容器与键/下标存在性，并确认目标为非 Fraction 的 JSON 对象
    Keyword arguments:
    document -- 存档顶层 JSON 字典
    path -- 已校验段类型的路径元组
    tagged -- 文件版本 1 起为真，此时拒绝指向 Fraction 标签对象的路径
    """
    current: object = document
    for segment in path:
        if type(segment) is str:
            if not isinstance(current, dict) or segment not in current:
                raise index.SaveRefused(
                    f"map_paths 路径无法解析：{list(path)!r}"
                )
            current = current[segment]
        else:
            idx = cast(int, segment)
            if not isinstance(current, list) or idx < 0 or idx >= len(current):
                raise index.SaveRefused(
                    f"map_paths 路径无法解析：{list(path)!r}"
                )
            current = current[idx]
    if not isinstance(current, dict):
        raise index.SaveRefused(
            f"map_paths 路径未指向 JSON 对象：{list(path)!r}"
        )
    if tagged and is_frac_object(current):
        raise index.SaveRefused(
            f"map_paths 路径指向了 Fraction 标签对象：{list(path)!r}"
        )


def build_map_trie(
    document: dict[str, Any],
    raw_paths: object,
    tagged: bool,
    skip_data_keys: frozenset[str] = frozenset(),
) -> MapPathNode:
    """
    严格校验存档顶层 map_paths 并构建解码前缀树，任何非法、重复、指向派生键或无法解析项均抛 SaveRefused
    Keyword arguments:
    document -- 存档顶层 JSON 字典
    raw_paths -- 存档中的 map_paths 字段原始值
    tagged -- 文件版本 1 起为真
    skip_data_keys -- 需拒绝指向的顶层派生键名集合
    Return arguments:
    MapPathNode -- 根前缀树节点
    """
    if not isinstance(raw_paths, list):
        raise index.SaveRefused("map_paths 必须为列表")
    root = MapPathNode()
    seen: set[JsonPath] = set()
    for raw_path in raw_paths:
        path = _parse_path(raw_path)
        if path in seen:
            raise index.SaveRefused(f"map_paths 包含重复路径：{raw_path!r}")
        if not _is_valid_document_prefix(path):
            raise index.SaveRefused(f"map_paths 路径前缀无效：{raw_path!r}")
        if path[0] == "data" and path[1] in skip_data_keys:
            raise index.SaveRefused(f"map_paths 路径指向派生键：{raw_path!r}")
        _resolve_map_target(document, path, tagged)
        seen.add(path)
        root.mark(path)
    return root
