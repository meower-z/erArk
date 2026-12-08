"""
零依赖标准洋葱钩子点模块
========================
纯标准库实现与内核一致的洋葱钩子派发语义：
- 输入钩子由外到内运行（后登记层先跑；同归属层内后登记先跑）；
- 输入钩子返回 Intercept(value) 时跳过本体与同层及更内层输出钩子，只跑更外层输出钩子；
- 输出钩子由内到外运行（先登记层先跑；同归属层内先登记先跑）；
- 每次登记返回幂等可卸载句柄 HookHandle，支持按句柄或按 owner 彻底清理。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

type HookPhase = Literal["input", "output"]
""" 洋葱钩子的挂载阶段：输入侧 input 或输出侧 output。 """


@dataclass(frozen=True, slots=True)
class Intercept[R]:
    """输入钩子返回此包装时，跳过本体与同层及更内层钩子，由更外层输出钩子承接 value。"""

    value: R


@dataclass(frozen=True, slots=True)
class _HookEntry:
    token: int
    owner: str
    layer: int
    phase: HookPhase
    callback: Callable[..., Any]


class HookHandle:
    """已挂载洋葱钩子的幂等卸载句柄，同时支持 with 上下文自动清理。"""

    def __init__(self, uninstall_fn: Callable[[], bool]) -> None:
        """初始化卸载句柄并绑定单次卸载回调。"""
        self._uninstall_fn = uninstall_fn
        self._active = True

    @property
    def active(self) -> bool:
        """返回该钩子当前是否仍处于已挂载状态。"""
        return self._active

    def uninstall(self) -> bool:
        """幂等卸载对应钩子，首次实际移除时返回 True，重复调用返回 False。"""
        if not self._active:
            return False
        self._active = False
        return self._uninstall_fn()

    def __enter__(self) -> HookHandle:
        """进入上下文时返回句柄本身。"""
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        """退出上下文时自动卸载钩子。"""
        self.uninstall()


class OnionHookPoint[*Ts, R]:
    """
    零依赖洋葱钩子点。
    封装默认本体与按层级排序的输入/输出钩子链，无钩子时 O(1) 直调默认本体。
    """

    def __init__(self, name: str, body: Callable[[*Ts], R]) -> None:
        """
        初始化洋葱钩子点。
        Keyword arguments:
        name -- 钩子点唯一名称
        body -- 无钩子或未被拦截时执行的默认本体函数
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("钩子点名称必须为非空字符串")
        if not callable(body):
            raise TypeError("body 必须为可调用对象")
        self._name = name
        self._body = body
        self._next_token = 0
        self._next_layer = 0
        self._owner_layers: dict[str, int] = {}
        self._entries: list[_HookEntry] = []

    @property
    def name(self) -> str:
        """返回钩子点名称。"""
        return self._name

    @property
    def has_hooks(self) -> bool:
        """返回当前是否挂载了任意输入或输出钩子。"""
        return bool(self._entries)

    def _resolve_owner_and_layer(self, owner: str | None) -> tuple[str, int]:
        if owner is not None:
            if not isinstance(owner, str) or not owner.strip():
                raise ValueError("owner 必须为非空字符串或 None")
            layer = self._owner_layers.get(owner)
            if layer is None:
                layer = self._next_layer
                self._next_layer += 1
                self._owner_layers[owner] = layer
            return owner, layer
        layer = self._next_layer
        self._next_layer += 1
        return f"__anon_{layer}", layer

    def _add(
        self,
        phase: HookPhase,
        fn: Callable[..., Any],
        owner: str | None,
    ) -> HookHandle:
        if not callable(fn):
            raise TypeError("钩子回调必须为可调用对象")
        resolved_owner, layer = self._resolve_owner_and_layer(owner)
        token = self._next_token
        self._next_token += 1
        self._entries.append(
            _HookEntry(
                token=token,
                owner=resolved_owner,
                layer=layer,
                phase=phase,
                callback=fn,
            )
        )
        return HookHandle(lambda: self._remove_token(token))

    def _prune_owner_layer(self, owner: str) -> None:
        if not any(entry.owner == owner for entry in self._entries):
            self._owner_layers.pop(owner, None)

    def _remove_token(self, token: int) -> bool:
        for idx, entry in enumerate(self._entries):
            if entry.token == token:
                removed = self._entries.pop(idx)
                self._prune_owner_layer(removed.owner)
                return True
        return False

    def add_input_hook(
        self,
        fn: Callable[[*Ts], tuple[*Ts] | Intercept[R]],
        *,
        owner: str | None = None,
    ) -> HookHandle:
        """
        挂载输入钩子并返回可卸载句柄。
        Keyword arguments:
        fn -- 输入钩子，返回新参数元组或 Intercept(result)
        owner -- 可选归属标识；同 owner 共享洋葱层级并可批量卸载
        Return arguments:
        HookHandle -- 可幂等卸载的钩子句柄
        """
        return self._add("input", fn, owner)

    def add_output_hook(
        self,
        fn: Callable[[R], R],
        *,
        owner: str | None = None,
    ) -> HookHandle:
        """
        挂载输出钩子并返回可卸载句柄。
        Keyword arguments:
        fn -- 输出钩子，接收内层结果并返回处理后的结果
        owner -- 可选归属标识；同 owner 共享洋葱层级并可批量卸载
        Return arguments:
        HookHandle -- 可幂等卸载的钩子句柄
        """
        return self._add("output", fn, owner)

    def remove_owner(self, owner: str) -> int:
        """
        按归属标识批量卸载该 owner 在本钩子点上的全部输入与输出钩子。
        Keyword arguments:
        owner -- 钩子归属标识
        Return arguments:
        int -- 实际移除的钩子数量
        """
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("owner 必须为非空字符串")
        before = len(self._entries)
        self._entries = [
            entry for entry in self._entries if entry.owner != owner
        ]
        self._owner_layers.pop(owner, None)
        return before - len(self._entries)

    def clear_hooks(self) -> None:
        """清空本钩子点上的全部输入与输出钩子并重置层级表。"""
        self._entries.clear()
        self._owner_layers.clear()

    def _ordered_inputs(self) -> tuple[_HookEntry, ...]:
        return tuple(
            sorted(
                (entry for entry in self._entries if entry.phase == "input"),
                key=lambda entry: (entry.layer, entry.token),
                reverse=True,
            )
        )

    def _ordered_outputs(self) -> tuple[_HookEntry, ...]:
        return tuple(
            sorted(
                (entry for entry in self._entries if entry.phase == "output"),
                key=lambda entry: (entry.layer, entry.token),
            )
        )

    def __call__(self, *args: *Ts) -> R:
        """按洋葱顺序执行输入钩子、默认本体与输出钩子并返回最终结果。"""
        if not self._entries:
            return self._body(*args)
        inputs = self._ordered_inputs()
        outputs = self._ordered_outputs()
        current_args: tuple[Any, ...] = args
        after_layer = -1
        intercepted = False
        result: Any = None
        for entry in inputs:
            outcome = entry.callback(*current_args)
            if isinstance(outcome, Intercept):
                result = outcome.value
                after_layer = entry.layer
                intercepted = True
                break
            if not isinstance(outcome, tuple):
                raise TypeError(
                    f"输入钩子必须返回参数元组或 Intercept，实际返回 {type(outcome).__name__}"
                )
            current_args = outcome
        if not intercepted:
            result = self._body(*current_args)
        for entry in outputs:
            if entry.layer > after_layer:
                result = entry.callback(result)
        return result
