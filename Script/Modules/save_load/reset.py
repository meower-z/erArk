"""
save_load 的 Reset 步骤
=======================
换掉整个 World（读档、新周目、新游戏）时要做的修补、初始化与投影，
按 STEPS 的顺序在 kernel.Reset 的输入钩子里直接就地修改 core.world()。
这时 core.world() 与 game_time.now() 已是换入的 World 与它的时钟。
每一步只在 why["cause"] 属于它的 causes 时运行，直接就地修改换入的 World。
读档时另跑一次各模块用 repair 登记的旧存档修补（面板打开时只读，旧存档的修补放在这里）。
panel 步骤须由界面经 frontend 登记，否则在任何步骤运行前报 RuntimeError。
本模块排在 LOAD_ORDER 的最后，它的输入钩子最先运行。本模块不登记行动、事件或规则。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from Script.Kernel import contract, core
from Script.Modules.domains import _store
from Script.Modules.gameplay_resolution import derived_registry
from Script.Modules.save_load import plugin_migrations

type Step = Callable[[core.World, Mapping[str, core.JSON]], None]
type Repair = Callable[[], None]

_repairs: list[Repair] = []
""" 读档后依次运行的旧存档修补 """
_frontend: dict[str, Step] = {}
""" 界面登记的步骤映射，键为 STEPS 中的步骤名，值为步骤函数 """


def repair(fn: Repair) -> Repair:
    """装饰器：登记一个旧存档修补，读档时在完成存档导入与投影之后每次 Reset 运行一次"""
    _repairs.append(fn)
    return fn


def frontend(name: str) -> Callable[[Step], Step]:
    """返回把步骤函数登记到 _frontend[name] 的装饰器；同名步骤重复登记时覆盖前者"""

    def register(fn: Step) -> Step:
        _frontend[name] = fn
        return fn

    return register


@dataclass(frozen=True)
class _FrontendStep:
    name: str

    def __call__(self, world: core.World, why: Mapping[str, core.JSON]) -> None:
        _frontend[self.name](world, why)


@dataclass(frozen=True)
class ResetStep:
    """Reset 的一步"""

    name: str
    """ 步骤名 """
    causes: frozenset[str]
    """ 运行这一步的 why["cause"] """
    run: Step
    """ 这一步：直接就地修改换入的 World """


def _install_save(world: core.World, why: Mapping[str, core.JSON]) -> None:
    """调用 save_handle.install_save 导入存档数据并执行读档迁移"""
    from Script.Core import save_handle

    version = why.get("version", 0)
    if not isinstance(version, int):
        raise TypeError(f"version {version!r} is not an int")
    save_handle.install_save(str(why["save"]), version)


def _exact_stats(world: core.World, why: Mapping[str, core.JSON]) -> None:
    """装好的缓存里 float 数值换成精确值"""
    from Script.Core import save_handle

    save_handle.exact_stats()


def _new_round(world: core.World, why: Mapping[str, core.JSON]) -> None:
    """校验 inherit 映射并调用 new_round_inherit_service.build 重建新周目"""
    from Script.Modules.gameplay_resolution import new_round_inherit_service

    inherit = why["inherit"]
    if not isinstance(inherit, Mapping):
        raise TypeError(f"inherit {inherit!r} is not a mapping")
    new_round_inherit_service.build(inherit)


def _project(world: core.World, why: Mapping[str, core.JSON]) -> None:
    """没有角色时由领域数据投影出角色，已有角色时校验资格并清理历史 open 键"""
    from Script.Modules.gameplay_resolution import actions

    actions.project_world(world)


def _repairs_registered(
    world: core.World, why: Mapping[str, core.JSON]
) -> None:
    """依次运行 repair 登记的旧存档修补"""
    for fn in _repairs:
        fn()


def _reconcile_roster_data(
    world: core.World, why: Mapping[str, core.JSON]
) -> None:
    """在 World 上就地对齐 roster.offstage：在编角色搬回数据，无身份离场项丢弃"""
    from Script.Modules.domains import identity

    def _has_identity(who: str, target: core.World) -> bool:
        stored = _store.stored_value(None, identity.KEY, target)
        return isinstance(stored, Mapping) and who in stored

    _store.reconcile_world(world, _has_identity)


def _plugin_claim_pre(world: core.World, why: Mapping[str, core.JSON]) -> None:
    """读档导入前先校验在编与离场双处重键，再执行活跃契约插件的旧档键认领迁移"""
    _store.reconcile_world(world)
    plugin_migrations.run_claim_and_adopt(world)


def _plugin_claim_adopt(
    world: core.World, why: Mapping[str, core.JSON]
) -> None:
    """按拓扑序执行活跃契约插件的旧档键认领迁移（含离场停放表）与幂等接管"""
    plugin_migrations.run_claim_and_adopt(world)


def _rebuild_derived(world: core.World, why: Mapping[str, core.JSON]) -> None:
    """按登记顺序直接在 World 上就地重建全部运行态派生索引"""
    derived_registry.rebuild_world(world)
    contract.refresh_indexes(world, force_rebuild=True)


def _settle_player_target(
    world: core.World, why: Mapping[str, core.JSON]
) -> None:
    """读档时按当前场景在场角色重定玩家的交互对象（character_behavior.settle_player_target）"""
    from Script.Design import character_behavior

    character_behavior.settle_player_target()


STEPS: tuple[ResetStep, ...] = (
    ResetStep("plugin_claim_pre", frozenset({"load"}), _plugin_claim_pre),
    ResetStep("install_save", frozenset({"load"}), _install_save),
    ResetStep("exact_stats", frozenset({"load"}), _exact_stats),
    ResetStep("new_round", frozenset({"new_round"}), _new_round),
    ResetStep(
        "project", frozenset({"load", "new_round", "new_game"}), _project
    ),
    ResetStep(
        "reconcile_projected", frozenset({"load"}), _reconcile_roster_data
    ),
    ResetStep(
        "plugin_claim_adopt",
        frozenset({"load", "new_round", "new_game"}),
        _plugin_claim_adopt,
    ),
    ResetStep("repairs", frozenset({"load"}), _repairs_registered),
    ResetStep(
        "reconcile_roster_data",
        frozenset({"load", "new_round", "new_game"}),
        _reconcile_roster_data,
    ),
    ResetStep(
        "rebuild_derived",
        frozenset({"load", "new_round", "new_game"}),
        _rebuild_derived,
    ),
    ResetStep(
        "settle_player_target", frozenset({"load"}), _settle_player_target
    ),
    ResetStep(
        "panel", frozenset({"load", "new_round"}), _FrontendStep("panel")
    ),
)
""" Reset 的步骤，按运行顺序 """


@core.input_hook(core.reset)
def run_steps(
    new: core.GameState, why: Mapping[str, core.JSON]
) -> tuple[core.GameState, Mapping[str, core.JSON]]:
    """
    先检查当前 cause 命中的界面步骤是否均已登记，缺失则在运行任何步骤前报 RuntimeError。
    校验通过后，按 STEPS 顺序直接在 core.world() 上依次运行命中的各步骤。
    Keyword arguments:
    new -- 换入的初始状态快照
    why -- 换入的原因，{"cause": ...} 加上这个原因的键
    Return arguments:
    tuple -- 同步全部步骤改动后的 World 快照与 why
    """
    steps = [step for step in STEPS if why.get("cause") in step.causes]
    for step in steps:
        if (
            isinstance(step.run, _FrontendStep)
            and step.run.name not in _frontend
        ):
            raise RuntimeError(
                f"no frontend registered the Reset step {step.run.name!r}"
            )
    if not steps:
        return (new, why)
    world = core.world()
    for step in steps:
        step.run(world, why)
    return (world.snapshot_with_index(), why)
