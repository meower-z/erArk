"""
旧版基地跨日结算步骤登记（_basement_new_day）
=============================================
将 Script/Design/basement.py 的 14 项既有基地每日刷新步骤登记到
plugins.new_day_registry 的 base 阶段，保持既有执行顺序、延迟导入与动态属性查找。
"""

from __future__ import annotations

from collections.abc import Callable

from plugins import new_day_registry
from Script.Kernel import contract
from Script.Modules.domains import facility


def _work_people() -> None:
    from Script.Design import basement

    basement.update_work_people()


def _office_work() -> None:
    from Script.Design import basement

    basement.settle_office_work()


def _semen() -> None:
    from Script.Design import basement

    basement.settle_semen()


def _milk() -> None:
    from Script.Design import basement

    basement.settle_milk()


def _medical() -> None:
    from Script.System.Medical_System import medical_service

    medical_service.settle_medical_department()


def _agriculture() -> None:
    from Script.Modules.gameplay_resolution import agriculture_service

    agriculture_service.settle_agriculture_line()


def _assembly() -> None:
    from Script.Modules.gameplay_resolution import assembly_service

    assembly_service.settle_assembly_line(newdayflag=True)


def _visitors() -> None:
    from Script.Modules.gameplay_resolution import visitor_service

    visitor_service.settle_visitor_arrivals_and_departures()


def _trade() -> None:
    from Script.Design import basement

    basement._settle_trade()


def _aromatherapy() -> None:
    facility.refill_aromatherapy()


def _pink_certificate() -> None:
    from Script.Design import basement

    basement.settle_pink_certificate()


def _health_check() -> None:
    from Script.Modules.gameplay_resolution import daily_base_service

    daily_base_service.settle_health_check()


def _food_shop() -> None:
    from Script.System.Cooking_System import cooking

    cooking.init_food_shop_data(new_day_flag=True)


def _prisoners() -> None:
    from Script.Design import basement

    basement._settle_prisoners()


_LEGACY_BASE_STEPS: tuple[tuple[str, int, Callable[[], object]], ...] = (
    ("legacy.basement.work_people", 10, _work_people),
    ("legacy.basement.office_work", 20, _office_work),
    ("legacy.basement.semen", 30, _semen),
    ("legacy.basement.milk", 40, _milk),
    ("legacy.basement.medical", 50, _medical),
    ("legacy.basement.agriculture", 60, _agriculture),
    ("legacy.basement.assembly", 70, _assembly),
    ("legacy.basement.visitors", 80, _visitors),
    ("legacy.basement.trade", 90, _trade),
    ("legacy.basement.aromatherapy", 100, _aromatherapy),
    ("legacy.basement.pink_certificate", 110, _pink_certificate),
    ("legacy.basement.health_check", 120, _health_check),
    ("legacy.basement.food_shop", 130, _food_shop),
    ("legacy.basement.prisoners", 140, _prisoners),
)


def _wrap_step(fn: Callable[[], object]) -> new_day_registry.NewDayHandler:
    def _run(
        _view: contract.BaseView, _context: new_day_registry.NewDayContext
    ) -> contract.Changes:
        fn()
        return ()

    return _run


def register_legacy_hooks(owner: str) -> None:
    """按固定排序位将旧版 14 项基地跨日结算步骤注册为 base 阶段常驻钩子。"""
    for name, order, step in _LEGACY_BASE_STEPS:
        new_day_registry.register_hook(
            name,
            _wrap_step(step),
            phase=new_day_registry.PHASE_BASE,
            owner=owner,
            order=order,
            always_on=True,
        )
