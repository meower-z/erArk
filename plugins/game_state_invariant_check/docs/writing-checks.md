# 新增一条检查

在 `checks/` 下新增模块，或在既有领域模块中注册，并尽量提供 `CheckDeps` 依赖元数据以接入方向 A 增量评估：

```python
@register_check("GROUPSEX-01", "群交参与人数一致性", deps=CheckDeps(...))
def check_group_sex_member_count(ctx: CheckContext) -> list[CheckFailure]:
    """校验群交场景中登记的参与人数与实际参与角色数量一致。"""
    failures: list[CheckFailure] = []
    return failures
```

规则：

1. 检查函数严格只读不写，优先接收 `CheckContext` 从传入的不可变 `GameState` 读取状态，绝不在后台线程中直接依赖可变的界面状态。
2. 不在模块导入期缓存运行期 `GameState` 数据，每次检查都按当前传入状态计算。
3. `make_failure` 的前两个参数与 `@register_check(check_id, check_name)` 逐字一致，以装饰器为准。
4. `check_id` 全局唯一。另一个函数注册已有 id 时，该模块导入时抛 `ValueError`，该模块剩余检查不会注册；其他模块不受影响。同一函数（`__module__` 与 `__qualname__` 都相同）再次注册时替换原条目。
5. 检查不得修改状态，也不得调用会写状态的前提函数（`Script/Design/handle_premise`）。
6. 每条检查的文档字符串须说明健康存档为何恒不命中。说不清就不注册。
7. 只读现有数据，不调用会惰性创建数据的 getter。
8. 注册表、配置表、时钟和静态集合直接读取；它们各自只有一种实现，不必加注入层。
9. 严格契约违例使用 `Severity.ERROR`，启发式警示级诊断使用 `Severity.WARNING`（历史 `[warning] ` 消息前缀也会自动归一化为 `Severity.WARNING`）。
10. 每个违规元素单独报告 cid、键与原值；容器缺失或外层类型错误时跳过，检查目标本身就是容器时则报告。

需要自动修复的历史存档损坏应作为领域模块的读档复位步骤挂到 `save_load.reset`，而非放入静态检查包。
