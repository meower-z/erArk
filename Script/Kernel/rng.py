"""
内核原生 MT19937 随机源与标准库 random 模块重绑定
================================================
提供基于 Script.Kernel._erark_rust.Mt19937Rng 的 random.Random 子类，
仅覆写底层 5 个核心方法以继承标准库全部派生分布与采样方法，
并支持将标准库 random 模块的全局默认实例与顶层绑定函数无侵入切换到同一原生随机流。
"""

from __future__ import annotations

import contextlib
import random
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from Script.Kernel import _native

if TYPE_CHECKING:
    from Script.Kernel._erark_rust import Mt19937Rng

__all__ = (
    "NativeMt19937Random",
    "active_native_rng",
    "install_native_rng",
    "native_rng_scope",
    "uninstall_native_rng",
)

_saved_inst: random.Random | None = None
""" 安装原生随机源前保存的标准库 random._inst 原始实例 """
_saved_bindings: dict[str, Any] | None = None
""" 安装原生随机源前保存的标准库 random 模块顶层绑定函数快照 """
_active_rng: NativeMt19937Random | None = None
""" 当前已安装到标准库 random 模块上的原生随机源实例 """


class NativeMt19937Random(random.Random):
    """由 Rust Mt19937Rng 驱动的 random.Random 子类，与 CPython 3.12 逐位一致"""

    _native: Mt19937Rng

    def __new__(
        cls,
        x: int | float | str | bytes | bytearray | None = None,
        *,
        native: Mt19937Rng | None = None,
    ) -> NativeMt19937Random:
        return super().__new__(cls)

    def __init__(
        self,
        x: int | float | str | bytes | bytearray | None = None,
        *,
        native: Mt19937Rng | None = None,
    ) -> None:
        """初始化原生 MT19937 随机源，可选复用外部已创建的 Mt19937Rng 实例"""
        if native is not None:
            self._native = native
            if x is not None:
                self.seed(x)
            return
        mod = _native.require_native()
        self._native = mod.Mt19937Rng()
        super().__init__(x)

    @property
    def native(self) -> Mt19937Rng:
        """返回底层 Rust Mt19937Rng 实例，便于与 VmEngine 共享同一随机流"""
        return self._native

    @property
    def gauss_next(self) -> float | None:
        """直接读写底层原生随机源的高斯缓存，保证与 VmEngine 检查点恢复严格一致"""
        return self._native.gauss_next

    @gauss_next.setter
    def gauss_next(self, value: float | None) -> None:
        self._native.gauss_next = value

    def random(self) -> float:
        """生成与 CPython 3.12 逐位一致的 53 位精度均匀浮点数"""
        return self._native.random()

    def getrandbits(self, k: int) -> int:
        """生成任意非负位宽 k 的无符号随机整数"""
        return self._native.getrandbits(k)

    def seed(
        self,
        a: int | float | str | bytes | bytearray | None = None,
        version: int = 2,
    ) -> None:
        """按 CPython 3.12 语义以任意种子重设内部状态并清空高斯缓存"""
        self._native.seed(a, version)

    def getstate(self) -> tuple[int, tuple[int, ...], float | None]:
        """返回与标准库 random.getstate() 完全兼容的 3 元组状态快照"""
        return self._native.getstate()

    def setstate(self, state: tuple[Any, ...]) -> None:
        """校验并恢复标准库 3 元组状态快照至原生 MT19937 与高斯缓存"""
        self._native.setstate(state)


def _bound_module_names(inst: random.Random) -> dict[str, Any]:
    """扫描标准库 random.__all__ 中绑定到指定实例的所有顶层函数"""
    found: dict[str, Any] = {}
    for name in random.__all__:
        obj = getattr(random, name, None)
        if getattr(obj, "__self__", None) is inst:
            found[name] = obj
    return found


def _rebind_random_module(inst: random.Random, names: dict[str, Any]) -> None:
    """将标准库 random._inst 与已记录的顶层函数名批量重绑定到目标实例"""
    mod: Any = random
    mod._inst = inst
    for name in names:
        setattr(random, name, getattr(inst, name))


def active_native_rng() -> NativeMt19937Random | None:
    """返回当前安装在标准库 random 模块上的原生随机源，未安装时返回 None"""
    return _active_rng


def install_native_rng(
    rng_inst: NativeMt19937Random | None = None,
    *,
    copy_state: bool = True,
) -> NativeMt19937Random:
    """将标准库 random 模块重绑定到 NativeMt19937Random，默认同步当前 random.getstate()"""
    global _saved_inst, _saved_bindings, _active_rng
    target = NativeMt19937Random() if rng_inst is None else rng_inst
    current_state = random.getstate()
    if _saved_bindings is None:
        mod: Any = random
        orig_inst: random.Random = mod._inst
        _saved_inst = orig_inst
        _saved_bindings = _bound_module_names(orig_inst)
    if copy_state:
        target.setstate(current_state)
    _rebind_random_module(target, _saved_bindings)
    _active_rng = target
    return target


def uninstall_native_rng(*, sync_state: bool = True) -> None:
    """还原标准库 random._inst 与全部顶层绑定函数，可选同步当前状态回原实例"""
    global _saved_inst, _saved_bindings, _active_rng
    if _saved_inst is None or _saved_bindings is None:
        return
    orig_inst = _saved_inst
    orig_bindings = _saved_bindings
    prev_active = _active_rng
    if sync_state and prev_active is not None:
        orig_inst.setstate(prev_active.getstate())
    mod: Any = random
    mod._inst = orig_inst
    for name, fn in orig_bindings.items():
        setattr(random, name, fn)
    _saved_inst = None
    _saved_bindings = None
    _active_rng = None


def _restore_active_rng(
    prev_active: NativeMt19937Random,
    installed: NativeMt19937Random,
    sync_state: bool,
) -> None:
    global _active_rng
    if sync_state:
        prev_active.setstate(installed.getstate())
    if _saved_bindings is not None:
        _rebind_random_module(prev_active, _saved_bindings)
        _active_rng = prev_active


@contextlib.contextmanager
def native_rng_scope(
    rng_inst: NativeMt19937Random | None = None,
    *,
    copy_state: bool = True,
    sync_state: bool = True,
) -> Generator[NativeMt19937Random]:
    """临时安装原生随机源的上下文管理器，支持嵌套并在退出时自动还原"""
    prev_active = _active_rng
    installed = install_native_rng(rng_inst, copy_state=copy_state)
    try:
        yield installed
    finally:
        if prev_active is not None:
            _restore_active_rng(prev_active, installed, sync_state)
        else:
            uninstall_native_rng(sync_state=sync_state)
