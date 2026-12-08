# 日志与快照

## 文件

三个文件都相对于游戏进程工作目录，与 `error.log` 的约定一致：

- `static_check_error.log`：静态检查失败记录与检查器自身异常记录。
- `static_check_error.log.old`：最近一次轮转前的日志。
- `static_check_seen.json`：已详写过的检查编号集合（跨进程去重用）。

失败记录写入前，日志首行的版本头必须等于当前游戏版本。版本变化或首行损坏时，当前日志改名为 `.old`，再新建日志并写入当前版本头；改名失败时直接覆盖原文件。检查器自身异常的记录不做版本检查，直接追加。任何异常不向游戏传播。

失败记录写入前检查日志体积，达到 50MB 时本进程只写一次说明行，之后跳过常规失败写入；自身异常记录不受此限。

## 条目格式

失败条目头部如下：

```text
================================================================================
[静态检查] 现实时间: <ISO> | 游戏时间: <game_time> | 周目: <game_round> | 已注册检查项: <实际数量>
最近输入(input_cache 末尾10条): ...
最近行为指令(pl_pre_behavior_instruce, id+名称): ...
```

头部写的是实际注册数量，注册表残缺时从这一行就能看出来。后台工作线程调用 `check_log.record_error_log(..., game=task.game, recent_inputs=task.recent_inputs)`，全程仅读取随任务捕获的不可变 `GameState` 快照与输入元组，不触碰实时全局状态。只有调用方显式传入非空 `context` 时才追加“上下文包”一行。

## 检查级去重

同一 `check_id` 每个游戏版本只详写首个失败实例，已详写的编号集合存在 `static_check_seen.json` 里。`record_error_log()` 返回本轮实际新写入的 `CheckFailure` 元组（`write_error_log()` 为其布尔封装）；后台工作线程仅在返回非空元组时经 `ui_hooks.emit_diagnostic` 发送一次带外诊断通知，重复失败既不重复写盘也不重复弹窗。`static_check_seen.json` 写入失败或丢失时，下一个进程会重新详写。去重只看 `check_id`，不看失败消息，因为消息里的数值随游玩变化。

`check_log` 有三项相互关联的进程运行态：`_seen_check_ids`、`_log_cap_notice_written`，以及 `LOG_PATH`/`OLD_LOG_PATH`/`SEEN_STATE_PATH` 三个路径常量。在同一进程内多次验证日志行为时，必须重置前两个变量，并成组改向三个路径；只改其中一个路径，验证会被旧状态污染。门面的 `LOG_PATH` 是按值再导出的独立名字，改向 `check_log.LOG_PATH` 后门面的值不会跟着变。

## 状态快照

`snapshot.dump_snapshot_json(ids, game=...)` 基于传入的不可变 `GameState` 快照构建 JSON，角色身份写在 `identity.characters` 键下。未传入涉事角色 id 时全量转储；传入涉事角色 id 时只转储玩家与存在的涉事角色（最多 30 人），并附 `identity.characters_omitted` 说明转储与未转储的 id。场景节按 `constant.scene_data` 顺序只记录有在场角色或门锁非 0 的场景（含 `character_list` 与 `close_flag`）。

排除静态配置字段与流水字段；界面临时状态不在内核状态中。转换遇到循环引用时写占位文本，达到 15 层或对象不可序列化时用 `repr` 兜底。
