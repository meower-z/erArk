# -*- coding: UTF-8 -*-
"""
静态检查系统 - 失败日志写入
将静态检查失败结果（含结构化 severity）连同调试上下文与状态快照追加写入 static_check_error.log，
支持纯不可变 GameState 快照与外部传入的最近输入序列，避免后台线程读取实时全局状态。
"""

from __future__ import annotations

from collections.abc import Sequence
import datetime
import json
import os
import traceback
from typing import TYPE_CHECKING

from Script.Config import game_config, normal_config
from Script.Core import input_cache
from Script.Design import game_time
from Script.Modules.domains import history, identity, playthrough
from . import snapshot as snapshot_module
from .check_registry import CheckFailure, Severity, get_all_checks
from .context import CheckContext

if TYPE_CHECKING:
    from Script.Kernel import core

LOG_PATH = os.path.join("static_check_error.log")
OLD_LOG_PATH = LOG_PATH + ".old"
SEEN_STATE_PATH = os.path.join("static_check_seen.json")

_VERSION_HEADER_PREFIX = "[静态检查日志] 游戏版本: "

_MAX_LOG_BYTES: int = 50 * 1024 * 1024
_log_cap_notice_written: bool = False

_seen_check_ids: set[str] | None = None


def _get_version_text() -> str:
    """读取当前游戏版本号文本，读取失败时返回未知。"""
    return str(getattr(normal_config.config_normal, "verson", "未知"))


def _load_seen_state() -> set[str]:
    """读取 static_check_seen.json 并校验版本一致，异常时按空集合处理。"""
    try:
        with open(SEEN_STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
        if state.get("version") == _get_version_text() and isinstance(
            state.get("seen"), list
        ):
            return set(state["seen"])
    except Exception:
        pass
    return set()


def _save_seen_state(seen: set[str]) -> None:
    """将当前版本已详写检查 id 集合持久化到旁车状态文件。"""
    try:
        with open(SEEN_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(
                {"version": _get_version_text(), "seen": sorted(seen)},
                f,
                ensure_ascii=False,
            )
    except Exception:
        pass


def _read_log_version() -> str | None:
    """解析日志文件首行的版本头。"""
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            first_line = f.readline().strip()
        if first_line.startswith(_VERSION_HEADER_PREFIX):
            return first_line[len(_VERSION_HEADER_PREFIX) :]
    except Exception:
        pass
    return None


def _ensure_log_file() -> None:
    """保证日志文件存在且版本头与当前游戏版本一致，不一致时轮转为 .old。"""
    version_text = _get_version_text()
    if os.path.exists(LOG_PATH):
        if _read_log_version() == version_text:
            return
        try:
            os.replace(LOG_PATH, OLD_LOG_PATH)
        except Exception:
            pass
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        f.write(_VERSION_HEADER_PREFIX + version_text + "\n")


def _init_if_needed() -> None:
    """首次写入前先做日志版本轮转，再加载已记录检查集合。"""
    global _seen_check_ids
    if _seen_check_ids is None:
        _ensure_log_file()
        _seen_check_ids = _load_seen_state()


def _build_recent_input_text(
    recent_inputs: Sequence[str] | None = None,
) -> str:
    """取最近最多 10 条原始输入并格式化为日志展示文本。"""
    source = (
        recent_inputs
        if recent_inputs is not None
        else input_cache.input_cache[-10:]
    )
    return str(list(source[-10:]))


def _build_recent_behavior_text(game: core.GameState | None = None) -> str:
    """将玩家最近行为 id 翻译为 id(中文名) 拼接文本。"""
    if game is not None:
        behavior_id_list: Sequence[str] = CheckContext(game).history_recent()
    else:
        behavior_id_list = history.recent()
    text_list = []
    for behavior_id in behavior_id_list:
        try:
            behavior_data = game_config.config_behavior[behavior_id]
            text_list.append(f"{behavior_id}({behavior_data.name})")
        except Exception:
            text_list.append(f"{behavior_id}(未知行为)")
    return "，".join(text_list)


def _build_involved_character_text(
    involved_character_ids: list[int],
    game: core.GameState | None = None,
) -> str:
    """将涉及角色 id 列表转换为 id(角色名) 可读文本。"""
    ctx = CheckContext(game) if game is not None else None
    text_list = []
    for character_id in involved_character_ids:
        try:
            if ctx is not None:
                if ctx.exists(character_id):
                    character_name = ctx.char_name(character_id)
                else:
                    raise KeyError(character_id)
            else:
                character_name = identity.of(character_id).name
            text_list.append(f"{character_id}({character_name})")
        except Exception:
            text_list.append(f"{character_id}(未知角色)")
    return "，".join(text_list)


def _log_size_exceeded() -> bool:
    """检查日志文件是否已达到 50MB 硬上限，超限时仅追加一次说明行。"""
    global _log_cap_notice_written
    try:
        if (
            os.path.exists(LOG_PATH)
            and os.path.getsize(LOG_PATH) >= _MAX_LOG_BYTES
        ):
            if not _log_cap_notice_written:
                _log_cap_notice_written = True
                with open(LOG_PATH, "a", encoding="utf-8") as f:
                    f.write(
                        f"[静态检查] 日志已超过{_MAX_LOG_BYTES // (1024 * 1024)}MB体积上限，本进程停止写入。"
                        f"如需继续记录请清空或另存本文件后重启游戏\n"
                    )
            return True
    except Exception:
        pass
    return False


def _build_entry_header_lines(
    now_text: str,
    game: core.GameState | None = None,
    recent_inputs: Sequence[str] | None = None,
) -> list[str]:
    """构造日志条目公共头部（时间、周目、最近输入与最近行为指令）。"""
    if game is not None:
        ctx = CheckContext(game)
        game_time_text: object = ctx.now
        game_round_text = ctx.game_round()
    else:
        game_time_text = game_time.now()
        game_round_text = playthrough.game_round()
    lines: list[str] = []
    lines.append("=" * 80)
    lines.append(
        f"[静态检查] 现实时间: {now_text} | 游戏时间: {game_time_text} | 周目: {game_round_text} | 已注册检查项: "
        f"{len(get_all_checks())}"
    )
    lines.append(
        f"最近输入(input_cache 末尾10条): {_build_recent_input_text(recent_inputs)}"
    )
    lines.append(
        f"最近行为指令(pl_pre_behavior_instruce, id+名称): {_build_recent_behavior_text(game)}"
    )
    return lines


def write_error_log(
    failures: list[CheckFailure],
    context: dict | None = None,
    *,
    game: core.GameState | None = None,
    recent_inputs: Sequence[str] | None = None,
) -> bool:
    """
    按检查级去重将本版本首次失败写入 static_check_error.log 并附涉事角色快照。
    传入 game 与 recent_inputs 时全程只读不可变快照，绝不触碰实时全局状态。
    """
    if not failures:
        return False
    _init_if_needed()
    if _log_size_exceeded():
        return False
    assert _seen_check_ids is not None

    new_failures: dict[str, CheckFailure] = {}
    for failure in failures:
        if (
            failure.check_id not in _seen_check_ids
            and failure.check_id not in new_failures
        ):
            new_failures[failure.check_id] = failure
    if not new_failures:
        return False

    now_text = datetime.datetime.now().isoformat()
    lines = _build_entry_header_lines(
        now_text, game=game, recent_inputs=recent_inputs
    )
    if context:
        try:
            context_text = json.dumps(context, ensure_ascii=False, default=repr)
        except Exception as e:
            context_text = f"<上下文包序列化失败: {e}>"
        lines.append(f"上下文包(context packet): {context_text}")
    lines.append(
        f"新记录失败检查 {len(new_failures)} 项（每检查只记录首个失败instance，本版本内不再重复记录）:"
    )
    involved_ids: set[int] = set()
    for failure in new_failures.values():
        involved_text = _build_involved_character_text(
            failure.involved_character_ids, game=game
        )
        tag = (
            f"[{failure.check_id}][warning]"
            if failure.severity is Severity.WARNING
            else f"[{failure.check_id}]"
        )
        lines.append(
            f"  - {tag} {failure.check_name}: {failure.message} (涉及角色: {involved_text})"
        )
        involved_ids.update(failure.involved_character_ids)
    lines.append("快照(仅涉事角色与玩家):")
    lines.append(snapshot_module.dump_snapshot_json(involved_ids, game=game))

    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    _seen_check_ids.update(new_failures.keys())
    _save_seen_state(_seen_check_ids)
    return True


def write_repair_log(repair_records: list[dict]) -> None:
    """将载入存档自动修复记录逐条追加写入日志。"""
    if not repair_records:
        return
    _init_if_needed()
    if _log_size_exceeded():
        return
    now_text = datetime.datetime.now().isoformat()
    lines = _build_entry_header_lines(now_text)
    lines.append(
        f"载入存档自动修复 {len(repair_records)} 项（旧值→新值均已留痕）:"
    )
    for record in repair_records:
        lines.append(
            f"  * [{record.get('check_id', '?')}] {record.get('target', '?')} 字段={record.get('field', '?')} "
            f"旧值={record.get('old_value')!r} 新值={record.get('new_value')!r}"
        )
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def write_self_error_log(exc: Exception) -> None:
    """记录检查器自身异常，任何写入失败均静默吞掉。"""
    try:
        now_text = datetime.datetime.now().isoformat()
        trace_text = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("=" * 80 + "\n")
            f.write(f"[静态检查] {now_text} 检查器自身异常:\n")
            f.write(trace_text + "\n")
    except Exception:
        pass
