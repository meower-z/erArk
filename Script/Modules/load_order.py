"""
插件模块在内核里的加载顺序
==========================
LOAD_ORDER 由内到外列出各模块的文件。core.load 之后，内核只调用内核自己与这里列出的文件登记的钩子。
输入钩子由外到内调用，输出钩子由内到外调用。
一个输入钩子截下调用（Intercept）时，内层的钩子都不调用，只调用更外层的模块的输出钩子。
domains 的 medical、power、needs、pregnancy、abilities、facility、economy、work、warehouse、production、
kitchen、commission、location、visitor、recruit、official、diplomacy、dormitory、library、playthrough、
country、modes、bookmarks、achievement、history、plan、entertainment、tallies、fridge、prison、
education、maintenance、physical_exam、flags、action_info、player_ability、player_collection、roster、
npc_template、growth、status、inventory、wardrobe、body_manage、h_meters、h_state、dirty、hypnosis、
first_record、relations、chara_life、chara_profile、activity、identity 与 scene_state 排在最内，
其中 roster 与 scene_state 经 @core.on_world_commit 维护派生索引。
各领域模块在导入期通过 schema.declare_* 声明状态表，运行时经 domains._store 直接读写实时 World。
PickNextAction 上的输入钩子由外到内是：save_load 的自动存档、player_reactions、tk_ui 的玩家选择、npc_reactions。
内核本体给出 1 分钟的 Idle，npc_action_choice 的输出钩子把干员的 Idle 换成要开始的行动。
StartAction 上 gameplay_resolution 的输入钩子里，开始门（start_gate）在开始前的复查（starts.recheck）之外，
复查看到的是过了门的行动。最里层的是 actions 的时停（actions.time_stop），门与复查换上的行动都经过它。
tk_ui 的 orders 排在 player_hook 内侧，在 StartAction 与 kernel.Reset 上挂输入钩子。
cloth_see 经 @core.on_world_commit 监听 H 标记、交互对象、服装、透视、素质与玩家指令记录，仅在相关键变更且处于 H 中时同步内衣可见性。
save_load 的 settings 在 kernel.Reset 上的输出钩子在每次换 GameState 后再装一次全局设置。
save_load 的 reset 排在最外，其输入钩子最先按原因运行读档、新周目、新游戏步骤。
"""

from types import ModuleType

from Script.Modules.backend_load_order import (
    INNER_BACKEND_ORDER,
    OUTER_BACKEND_ORDER,
)
from Script.Modules.tk_ui import (
    born_callbacks,
    callbacks,
    choice_prompts,
    ejaculation_callbacks,
    instruct_callbacks,
    narrative_callbacks,
    orders,
    player_hook,
    player_pick,
)

LOAD_ORDER: tuple[ModuleType, ...] = (
    *INNER_BACKEND_ORDER,
    player_pick,
    player_hook,
    orders,
    callbacks,
    narrative_callbacks,
    born_callbacks,
    ejaculation_callbacks,
    instruct_callbacks,
    choice_prompts,
    *OUTER_BACKEND_ORDER,
)
""" 由内到外的模块文件 """
