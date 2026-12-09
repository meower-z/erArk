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
first_record、relations、chara_life、chara_profile、activity、identity 与 scene_state 排在最内，其中 scene_state 经 on_commit 维护派生索引。
它们登记 working 的键：medical、power、facility、official、plan 与 education 各三个，needs、
warehouse、commission、recruit、library、playthrough、entertainment、prison、roster、inventory、
h_meters 与 first_record 各两个，abilities、modes、history 与 chara_profile 各四个，economy 与 physical_exam 各七个，
maintenance 五个，relations 与 activity 各十个，chara_life 十三个，其余各一个。relations、chara_life 与
chara_profile 的键是角色键（domains.chara_key），不登记规则。needs、h_meters 分别登记 body.needs、h.meters 规则。
economy 登记今日收入与买卖总量两键规则。warehouse 登记库存规则。tallies、fridge 登记 base.tallies
与 base.fridge 规则。abilities 给四键各登记规则。status、inventory 登记 body.status、inventory.items 规则。
PickNextAction 上的输入钩子由外到内是：save_load 的自动存档、player_reactions、tk_ui 的玩家选择、npc_reactions。
内核本体给出 1 分钟的 Idle，npc_action_choice 的输出钩子把干员的 Idle 换成要开始的行动。
StartAction 上 gameplay_resolution 的输入钩子里，开始门（start_gate）在开始前的复查（starts.recheck）之外，
复查看到的是过了门的行动。最里层的是 actions 的时停（actions.time_stop），门与复查换上的行动都经过它。
tk_ui 的 orders 排在 player_hook 与 working 之间，在 StartAction 与 kernel.Reset 上挂输入钩子。
ApplyEffects 上由 working.flush 把暂存写入、角色进出与打断统一换成效果并丢弃待离开角色与正在开始行动角色的打断。
cloth_see 经 @core.on_commit 监听 H 标记、交互对象、服装、透视、素质与玩家指令记录，仅在相关键变更且处于 H 中时同步内衣可见性。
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
