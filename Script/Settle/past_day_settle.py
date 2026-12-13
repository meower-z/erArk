"""新一天的刷新，以及陷落角色给予粉红凭证"""

from collections.abc import Callable
import random
from types import FunctionType

from plugins import new_day_registry
from Script.Core import get_text
from Script.Design import (
    game_time,
    handle_premise,
    handle_npc_ai,
    attr_calculation,
    basement,
)
from Script.Config import normal_config
from Script.Kernel import contract, core
from Script.Modules.domains import abilities, flags, growth, history, needs
from Script.Modules.domains import pregnancy, roster, tallies, relations
from Script.Modules.domains import identity
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Protocol.narrative_payloads import StoryPayload, SummaryPayload
from Script.Protocol.narrative_payloads import Text

_: FunctionType = get_text._
""" 翻译api """


def _summary(text: str) -> None:
    narrative_hooks.emit_summary(
        SummaryPayload((Text(text, use_text_width=True),))
    )


def _settle_day_pre() -> None:
    from Script.System.Cooking_System import cooking
    from Script.System.Education_System import (
        growth_event_handle,
        schedule_template_handle,
        semester_handle,
        sex_class_handle,
    )
    from Script.System.Pregnancy_System import egg_handle, pregnancy_handle

    sex_class_handle.clean_expired_temp_class()

    all_chara_id_set = roster.active()
    all_chara_id_set.add(0)
    for character_id in all_chara_id_set:
        character_data: identity.Identity = identity.of(character_id)
        if normal_config.system_setting.base_setting.get(10, 1):
            expired_food_num = cooking.handle_food_deterioration(character_id)
            if expired_food_num > 0 and character_id == 0:
                _summary(
                    _("你持有的{0}个食物因过期变质而自动丢弃了\n").format(
                        expired_food_num
                    )
                )
        flags.set(character_data.cid, aromatherapy=0)
        with growth.editing(character_id, create=False) as growth_data:
            if (
                growth_data is not None
                and growth_data.skip_class_flag
                and growth_data.skip_class_day < game_time.now().toordinal()
            ):
                growth_data.skip_class_flag = False
        if character_id:
            if pregnancy.of(character_id).ovulation_flag:
                pregnancy_handle.get_fertilization_rate(character_id)
                pregnancy_handle.check_fertilization(character_id)
                egg_handle.check_ovulation(character_id)
            handle_npc_ai.get_chara_entertainment(character_id)
            egg_handle.replace_entertainment_for_eggs(character_id)
            schedule_template_handle.apply_schedule_for_child(character_id)
            pregnancy_handle.update_reproduction_period(character_id)
            if (
                flags.get(character_data.cid, "morning_salutation") == 2
                or relations.assistant_services(character_id)[5] == 0
            ):
                flags.set(character_data.cid, morning_salutation=0)
            if (
                flags.get(character_data.cid, "night_salutation") == 2
                or relations.assistant_services(character_id)[6] == 0
            ):
                flags.set(character_data.cid, night_salutation=0)
            flags.set(character_data.cid, find_food_weird=False)
            needs.add(
                character_id,
                "desire",
                random.randint(
                    abilities.ability(character_id)[33],
                    abilities.ability(character_id)[33] * 2,
                ),
            )
            if game_time.now().weekday() == 6:
                fall_chara_give_pink_voucher(character_id)

    report_character_list = semester_handle.settle_semester_change()
    if report_character_list:
        growth_event_handle.push_semester_event_for_list(report_character_list)
        text = _(
            "\n【学期结束】{0}的成绩单出来了，可以用「检查成绩单」指令查看\n"
        ).format(
            "、".join(identity.of(one).name for one in report_character_list)
        )
        narrative_hooks.emit_story(
            StoryPayload(
                notice=(Text(text, style="gold_enrod", use_text_width=True),)
            )
        )


def _settle_day_basement() -> None:
    basement.update_base_resouce_newday()


def _settle_day_post() -> None:
    from Script.Modules.gameplay_resolution import (
        assistant_service,
        diplomacy_service,
        navigation_service,
    )

    navigation_service.judge_arrive()
    if game_time.now().weekday() == 6:
        diplomacy_service.judge_diplomatic_policy()
        diplomacy_service.settle_all_country_infection_rate()
    if (
        game_time.now().weekday() == 0
        and handle_premise.handle_pl_assistant_change_every_week_on(0)
    ):
        assistant_service.select_random_assistant()


def _wrap_day_step(fn: Callable[[], object]) -> new_day_registry.NewDayHandler:
    def _run(
        _view: contract.BaseView, _context: new_day_registry.NewDayContext
    ) -> contract.Changes:
        fn()
        return ()

    return _run


_LEGACY_DAY_STEPS: tuple[tuple[str, int, Callable[[], object]], ...] = (
    ("legacy.day.pre_base", 10, _settle_day_pre),
    ("legacy.day.basement", 20, _settle_day_basement),
    ("legacy.day.post_base", 30, _settle_day_post),
)

for _step_name, _step_order, _step_fn in _LEGACY_DAY_STEPS:
    new_day_registry.register_hook(
        _step_name,
        _wrap_day_step(_step_fn),
        phase=new_day_registry.PHASE_DAY,
        owner=__name__,
        order=_step_order,
        always_on=True,
    )


def update_new_day() -> None:
    """按跨日结算登记表执行新一天的刷新，并在结算后派发生日与公务事件。"""
    from Script.System.Education_System import growth_event_handle
    from Script.System.Official_Event_System import official_event_handle

    _summary(_("\n已过24点，开始结算各种数据\n\n"))
    clock = core.clock()
    context = new_day_registry.NewDayContext(
        day=game_time.day(clock),
        weekday=game_time.clock_day_of_week(clock),
    )
    new_day_registry.run_phase(new_day_registry.PHASE_DAY, context)
    growth_event_handle.push_birthday_event()
    official_event_handle.check_new_day_official_event()
    history.clear_today()
    history.add_daily("\n\n" + game_time.get_date_until_day() + "\n\n")


def fall_chara_give_pink_voucher(character_id: int) -> None:
    """
    陷落角色给予粉红凭证\n
    Keyword arguments:\n
    character_id -- 角色id
    """
    # 如果已陷落则给予粉红凭证
    character_fall_level = attr_calculation.get_character_fall_level(
        character_id
    )
    if character_fall_level <= 3:
        tallies.add(tallies.FALLEN, character_fall_level * 20)
    else:
        tallies.add(tallies.FALLEN, 100)
