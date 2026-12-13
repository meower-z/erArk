"""
无界面后端插件模块在内核里的加载顺序
====================================
按由内到外拆分为内层后端（INNER_BACKEND_ORDER，位于界面钩子内侧）与外层后端
（OUTER_BACKEND_ORDER，位于界面钩子外侧），并合并为 BACKEND_LOAD_ORDER。
无界面进程可直接 core.load(BACKEND_LOAD_ORDER) 载入全部后端插件而不导入 Tk 或界面模块；
完整客户端的 Script.Modules.load_order 将界面模块插入内外两段之间保持既有拓扑序。
"""

from types import ModuleType

from Script.Modules.domains import abilities, achievement, action_info, activity
from Script.Modules.domains import body_manage, chara_life, chara_profile
from Script.Modules.domains import bookmarks, commission, country, diplomacy
from Script.Modules.domains import dirty, dormitory, economy, education
from Script.Modules.domains import entertainment, facility, first_record, flags
from Script.Modules.domains import fridge, growth, h_meters, h_state, history
from Script.Modules.domains import hypnosis, identity, inventory, kitchen
from Script.Modules.domains import library, location, maintenance, medical
from Script.Modules.domains import modes, needs, npc_constraints, npc_template
from Script.Modules.domains import official
from Script.Modules.domains import physical_exam, plan, player_ability
from Script.Modules.domains import (
    player_collection,
    player_pending,
    playthrough,
)
from Script.Modules.domains import power
from Script.Modules.domains import pregnancy, prison, production, recruit
from Script.Modules.domains import relations, room_interaction, roster
from Script.Modules.domains import scene_state, status
from Script.Modules.domains import tallies, visitor, waiting_talk, wardrobe
from Script.Modules.domains import warehouse, work
from Script.Modules.gameplay_resolution import (
    actions,
    cloth_see,
    edits,
    events,
    hidden_sex_service,
    locker_service,
    npc_reactions,
    npc_starters,
    panel_starters,
    player_reactions,
    player_starters,
    start_gate,
    starts,
    time_hooks,
)
from Script.Modules.npc_action_choice import choose, npc_hook
from Script.Modules.save_load import autosave, reset, settings

INNER_BACKEND_ORDER: tuple[ModuleType, ...] = (
    medical,
    power,
    needs,
    pregnancy,
    abilities,
    facility,
    economy,
    work,
    warehouse,
    production,
    kitchen,
    commission,
    location,
    visitor,
    recruit,
    official,
    diplomacy,
    dormitory,
    library,
    playthrough,
    country,
    modes,
    bookmarks,
    achievement,
    history,
    plan,
    player_pending,
    entertainment,
    tallies,
    fridge,
    prison,
    education,
    maintenance,
    physical_exam,
    flags,
    action_info,
    waiting_talk,
    player_ability,
    player_collection,
    roster,
    npc_constraints,
    npc_template,
    growth,
    status,
    inventory,
    wardrobe,
    body_manage,
    h_meters,
    h_state,
    dirty,
    hypnosis,
    first_record,
    relations,
    chara_life,
    chara_profile,
    activity,
    identity,
    scene_state,
    room_interaction,
    actions,
    starts,
    npc_starters,
    player_starters,
    panel_starters,
    hidden_sex_service,
    start_gate,
    time_hooks,
    events,
    choose,
    npc_hook,
    npc_reactions,
    edits,
    locker_service,
)
""" 位于界面模块内侧的由内到外后端模块元组 """

OUTER_BACKEND_ORDER: tuple[ModuleType, ...] = (
    cloth_see,
    player_reactions,
    settings,
    autosave,
    reset,
)
""" 位于界面模块外侧的由内到外后端模块元组 """

BACKEND_LOAD_ORDER: tuple[ModuleType, ...] = (
    *INNER_BACKEND_ORDER,
    *OUTER_BACKEND_ORDER,
)
""" 无界面后端完整的由内到外模块加载顺序 """
