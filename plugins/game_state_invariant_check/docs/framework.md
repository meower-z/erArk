# 框架：结构、接口、挂钩与验收

## 包结构

```text
plugins/game_state_invariant_check/
  ├─ plugin.toml ─────────── 声明式插件清单（自动发现并登记为可选插件）
  ├─ __init__.py ─────────── 公开门面；纯函数契约入口与同步运行入口
  ├─ check_registry.py ───── Severity、CheckFailure、CheckReport、CheckDeps、注册表
  ├─ context.py ──────────── 面向不可变 GameState 的只读检查上下文
  ├─ context_views.py ────── 视图与私有解码缓存、实时缓冲区物化
  ├─ state_diff.py ───────── 基于不可变 Map 对象标识的增量差分
  ├─ engine.py ───────────── 无状态冷全扫 check_state 与方向 A 增量引擎
  ├─ checks/__init__.py ──── 逐模块 try/except 导入 checks/check_*.py
  ├─ checks/check_*.py ───── 只读检查，按领域分模块
  ├─ check_log.py ────────── 日志轮转、检查级去重、落盘（record_error_log / write_error_log）
  ├─ snapshot.py ─────────── 不可变 GameState → JSON 安全快照
  ├─ worker.py ───────────── 后台守护线程、有界队列、增量评估与带外诊断通知
  └─ plugin.py ───────────── 正式可选内核插件入口（on_load / on_unload / 钩子）
```

`checks/__init__.py` 对每个检查模块单独 `try/except` 导入：一个模块导入失败不影响其余模块注册。这些 import 写成显式的静态 import，PyInstaller 才能收集到这些模块。

分层判据是输出给谁看：检查包与后台线程严格保持无界面，不导入任何 UI、Tk 或 `io_init` 模块；面向玩家的带外诊断通知通过 `Script.Modules.gameplay_resolution.ui_hooks.emit_diagnostic` 桥接到协议层 `DiagnosticNotice`，面向开发者的详细日志由 `check_log.py` 写盘。

状态语义按层区分：检查层与增量引擎严格只读不可变 `GameState` 快照，同一状态可重复计算；日志层保留跨回合、跨进程的去重记忆；所有读档数据修补均已由对应领域模块在 `save_load.reset` 中直接完成。

## 公开接口

```python
__all__ = [
    "run_all_checks",
    "check_state",
    "IncrementalContractEngine",
    "CheckContext",
    "CheckFailure",
    "CheckReport",
    "CheckDeps",
    "CheckScope",
    "CharacterUniverse",
    "Severity",
    "get_all_checks",
    "get_check_specs",
    "LOG_PATH",
]
```

- `check_state(game, ...)`：无状态纯函数逻辑契约入口，对给定不可变 `GameState` 执行冷全扫并返回 `CheckReport`。
- `IncrementalContractEngine`：方向 A 增量评估引擎，按不可变 Map 对象标识跳过未变域与未变角色，结果与冷全扫严格等价。
- `run_all_checks(game=None) -> list[CheckFailure]`：同步运行全部已注册检查并返回失败列表，不写日志。单条检查抛异常时转成 `CheckFailure(check_id, "检查异常(<检查名>)", traceback, [])`，其余检查继续。
- `LOG_PATH`：从 `check_log` 再导出，表示失败日志路径。

## 可选插件接入与异步工作线程

本包通过 `plugins/game_state_invariant_check/plugin.toml` 自动发现并以纯字符串模块名注册为可选插件 `game_state_invariant_check`（`modules=("plugins.game_state_invariant_check.plugin",)`、`default_enabled=False`、`slot="before_outer"`、`before=("Script.Modules.gameplay_resolution.player_reactions",)`）。未启用时仅存在静态清单，`plugins.game_state_invariant_check` 严格零导入。

玩家在主菜单“插件管理”启用该插件并进入对局时，`PluginSession` 将 `plugins.game_state_invariant_check.plugin` 组装进内核加载顺序（位于 `player_reactions` 内侧与 `tk_ui.player_hook` 外侧，因此待续强制转换在 `player_reactions` 截断，仅在真实玩家决策边界与状态重置后触发检查）：

- `on_plugin_load` / `on_plugin_unload`：管理单个 `StaticCheckWorker` 后台守护线程的启动与回收（并注册 `atexit` 兜底停机）。
- `@core.output_hook(core.reset)`：提交带 `reset_engine=True` 的快照检查任务，始终原样返回 `game`。
- `@core.input_hook(core.pick_next_action)`：仅在 `who == actions.PLAYER` 时提交当前不可变 `core.state()` 快照与最近输入，始终原样放行 `(who,)`。
- `StaticCheckWorker`：O(1) 非阻塞入队，对连续相同快照做同帧去重；队列满（默认上限 16）时淘汰最旧项并保留其 `reset_engine` 标记。后台线程独占一个 `IncrementalContractEngine`，当 `identity.KEY` 缺失或不含玩家 `"0"` 时自动重置引擎并跳过。若 `stop()` 在评估完成前被调用，过期结果直接丢弃，不写日志也不发通知。
- 发现新失败且落盘后，通过 `ui_hooks.emit_diagnostic` 发布带外 `DiagnosticNotice`（含 `error` 或 `warning` 级别、最多 3 个检查编号预览、首项名称与日志路径，来源 `"静态自检"`）。

## 异常边界

1. 引擎逐检查隔离，单条检查异常转为 `ERROR` 级别 `CheckFailure`，其余检查继续。
2. 插件生命周期回调与钩子、后台工作线程的任务执行、日志落盘与通知发布均包在异常隔离层内，任何异常仅尝试写入 `check_log.write_self_error_log(exc)`，绝不逃逸到内核或杀死工作线程。
3. `check_log.write_self_error_log(exc)` 自身在任何情况下都不抛出。

## 验收标准

1. 完成基础配置初始化后导入门面，已注册检查可正常执行且无检查异常。
2. 未启用 `game_state_invariant_check` 可选插件时，导入 `Script.Modules.plugins` 与进出对局均对 `plugins.game_state_invariant_check` 零导入。
3. 启用 `game_state_invariant_check` 后可在无界面环境正常进出对局并执行异步增量检查、日志去重写盘与带外 `DiagnosticNotice` 投递；重复进出对局零线程泄漏。
4. `tests/static/test_backend_ui_boundary_guard.py` 守卫通过，`plugins/game_state_invariant_check/` 与 `Script/Modules/plugins/` 保持严格无界面。
