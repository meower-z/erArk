"""富文本标签解析、增量流式解析、标签清除与角色状态颜色映射"""

import functools
from collections.abc import Iterator

from Script.Config import game_config

type RichStyle = str | tuple[str, ...]

MODIFIER_NAMES: frozenset[str] = frozenset({"bold", "underline", "italic"})
"""支持的富文本字形修饰符名称集合"""

MODIFIER_ORDER: tuple[str, ...] = ("bold", "underline", "italic")
"""修饰符拼接顺序，与 Script/Core/io_style.py 注册顺序保持一致"""


def _normalize_escaped_newlines(text: str) -> str:
    """将文本中的字面转义换行符统一替换为真实换行符。"""
    if "\\n" in text:
        return text.replace("\\n", "\n")
    return text


def _is_batch_markup_tag(
    raw_tag: str, style_names: frozenset[str] | None = None
) -> bool:
    """判断批量模式下的尖括号内部文本是否为合法富文本标签。"""
    name = raw_tag[1:] if raw_tag.startswith("/") else raw_tag
    if not name:
        return False
    if style_names is not None and name in style_names:
        return True
    if "<" in name or "/" in name:
        return False
    return not any(ch.isspace() for ch in name)


def _tokenize_batch(text: str) -> Iterator[tuple[bool, str]]:
    """将批量富文本切分为字面文本与标签两类词元流。"""
    normalized = _normalize_escaped_newlines(text)
    if "<" not in normalized:
        if normalized:
            yield (False, normalized)
        return
    style_names = frozenset(game_config.config_font_data.keys())
    i = 0
    length = len(normalized)
    literal_start = 0
    while i < length:
        lt = normalized.find("<", i)
        if lt == -1:
            break
        gt = normalized.find(">", lt + 1)
        if gt == -1:
            break
        raw_tag = normalized[lt + 1 : gt]
        if _is_batch_markup_tag(raw_tag, style_names):
            if lt > literal_start:
                yield (False, normalized[literal_start:lt])
            yield (True, raw_tag)
            i = gt + 1
            literal_start = i
        else:
            last_lt = normalized.rfind("<", lt + 1, gt)
            i = last_lt if last_lt != -1 else gt + 1
    if literal_start < length:
        yield (False, normalized[literal_start:])


class _StyleReducer:
    """维护富文本基础样式栈与修饰符栈，并按注册表解析当前有效样式。"""

    def __init__(
        self,
        default_style: str,
        style_names: frozenset[str] | None = None,
    ) -> None:
        """初始化基础样式栈与修饰符栈。"""
        self._style_names = (
            frozenset(game_config.config_font_data.keys())
            if style_names is None
            else style_names
        )
        self._base_stack: list[str] = [default_style]
        self._modifier_stack: list[set[str]] = [set()]

    def apply_tag(self, tag: str) -> bool:
        """根据已注册样式与修饰符标签更新样式栈，识别成功返回 True。"""
        if tag.startswith("/"):
            name = tag[1:]
            if name in self._style_names:
                if len(self._base_stack) > 1:
                    self._base_stack.pop()
                return True
            if name in MODIFIER_NAMES:
                if len(self._modifier_stack) > 1:
                    self._modifier_stack.pop()
                return True
            return False
        if tag in self._style_names:
            self._base_stack.append(tag)
            return True
        if tag in MODIFIER_NAMES:
            new_set = set(self._modifier_stack[-1])
            new_set.add(tag)
            self._modifier_stack.append(new_set)
            return True
        return False

    def current_style(self) -> RichStyle:
        """按当前栈顶基础样式与修饰符组合返回有效样式。"""
        current_base = self._base_stack[-1]
        current_mods = self._modifier_stack[-1]
        if not current_mods:
            return current_base
        combo_parts = [m for m in MODIFIER_ORDER if m in current_mods]
        if current_base in self._style_names:
            return current_base + "_" + "_".join(combo_parts)
        return (current_base, *combo_parts)


@functools.lru_cache(maxsize=8)
def _registered_tag_tables(
    style_names: frozenset[str],
) -> tuple[frozenset[str], frozenset[str]]:
    """构建已注册开关标签集合及其所有真前缀集合。"""
    tags: set[str] = set()
    prefixes: set[str] = set()
    for name in style_names | MODIFIER_NAMES:
        if not name or "<" in name or ">" in name:
            continue
        for tag in (f"<{name}>", f"</{name}>"):
            tags.add(tag)
            for end in range(1, len(tag)):
                prefixes.add(tag[:end])
    return frozenset(tags), frozenset(prefixes)


def _append_run(
    runs: list[tuple[str, RichStyle]], text: str, style: RichStyle
) -> None:
    """将带样式的文本段追加到输出列表并合并相邻同样式段。"""
    if not text:
        return
    if runs and runs[-1][1] == style:
        runs[-1] = (runs[-1][0] + text, style)
    else:
        runs.append((text, style))


class IncrementalRichTextParser:
    """面向流式输出的增量富文本解析器，复用核心样式栈并保证任意分块切分结果一致。"""

    def __init__(self, base_style: str = "standard") -> None:
        """
        初始化增量富文本解析器。
        Keyword arguments:
        base_style -- str，默认基础样式名，默认为 "standard"
        Return arguments:
        None -- 无返回值
        """
        style_names = frozenset(game_config.config_font_data.keys())
        self._registered_tags, self._tag_prefixes = _registered_tag_tables(
            style_names
        )
        self._reducer = _StyleReducer(base_style, style_names)
        self._buffer = ""

    def feed(self, chunk: str) -> list[tuple[str, RichStyle]]:
        """
        接收一段流式文本并立即产出已确定样式的片段列表，仅在末尾保留已注册标签的真前缀缓冲。
        Keyword arguments:
        chunk -- str，新到达的文本片段
        Return arguments:
        list[tuple[str, RichStyle]] -- 已确定样式的 (文本, 样式) 片段列表
        """
        if not chunk:
            return []
        data = self._buffer + chunk
        self._buffer = ""
        runs: list[tuple[str, RichStyle]] = []
        i = 0
        length = len(data)
        while i < length:
            lt = data.find("<", i)
            if lt == -1:
                _append_run(runs, data[i:], self._reducer.current_style())
                break
            if lt > i:
                _append_run(runs, data[i:lt], self._reducer.current_style())
                i = lt
            end = i + 1
            matched_tag: str | None = None
            while end <= length:
                candidate = data[i:end]
                if candidate in self._registered_tags:
                    matched_tag = candidate
                    break
                if candidate in self._tag_prefixes:
                    if end == length:
                        self._buffer = candidate
                        return runs
                    end += 1
                else:
                    break
            if matched_tag is not None:
                self._reducer.apply_tag(matched_tag[1:-1])
                i = end
            else:
                _append_run(runs, "<", self._reducer.current_style())
                i += 1
        return runs

    def finish(self) -> list[tuple[str, RichStyle]]:
        """
        结束流式输入，将残留的未完成标签前缀按当前样式作为字面文本刷出。
        Return arguments:
        list[tuple[str, RichStyle]] -- 剩余字面文本对应的 (文本, 样式) 片段列表
        """
        if not self._buffer:
            return []
        leftover = self._buffer
        self._buffer = ""
        return [(leftover, self._reducer.current_style())]


def get_rich_text_print(text_message: str, default_style: str) -> list:
    """
    获取文本的富文本样式列表，与 remove_rich_cache 共享同一词法切分结果。
    Keyword arguments:
    text_message -- str，原始文本
    default_style -- str，无富文本样式时的默认样式
    Return arguments:
    list -- 与清除标签后文本等长的逐字符样式列表
    """
    reducer = _StyleReducer(default_style)
    style_list: list[RichStyle] = []
    for is_markup, value in _tokenize_batch(text_message):
        if is_markup:
            reducer.apply_tag(value)
        else:
            style_list.extend([reducer.current_style()] * len(value))
    return style_list


def remove_rich_cache(string: str) -> str:
    """
    移除文本中的合法富文本标签，与 get_rich_text_print 共享同一词法切分结果。
    Keyword arguments:
    string -- str，原始文本
    Return arguments:
    str -- 清除标签并展开转义换行后的纯文本
    """
    return "".join(
        value for is_markup, value in _tokenize_batch(string) if not is_markup
    )


def get_chara_state_rich_color(state_id: int) -> str:
    """
    获取角色状态的富文本颜色
    Keyword arguments:
    state_id -- int，状态ID
    Return arguments:
    str -- 状态对应的颜色名称
    """
    now_status_data = game_config.config_character_state[state_id]
    if now_status_data.type == 0:
        return "persian_pink"
    if state_id in {12, 13}:
        return "rose_pink"
    if state_id in {14, 15, 16}:
        return "deep_pink"
    if state_id == 17:
        return "crimson"
    if state_id in {18, 19, 20}:
        return "slate_blue"
    return "pale_cerulean"


def get_chara_unconscious_rich_color(unconscious_flag: int) -> str:
    """
    获取角色无意识状态的富文本颜色
    Keyword arguments:
    unconscious_flag -- int，无意识状态标志
    Return arguments:
    str -- 无意识状态对应的颜色名称
    """
    if unconscious_flag == 1:
        return "little_dark_slate_blue"
    if unconscious_flag == 3:
        return "light_sky_blue"
    return "standard"
