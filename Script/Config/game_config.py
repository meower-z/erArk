"""游戏配置数据的存放与载入：从 data.json 等 json 文件读取各类配置，整理成按 cid 及各种分类索引的字典"""

import os
from collections.abc import Callable, Collection, Sequence
from Script.Config import config_def
from Script.Core import json_handle, get_text, game_type

data_path = os.path.join("data", "data.json")
""" 原始json数据文件路径 """
character_path = os.path.join("data", "Character.json")
""" 原始角色数据文件路径 """
character_talk_path = os.path.join("data", "Character_Talk.json")
""" 原始角色文本文件路径 """
character_event_path = os.path.join("data", "Character_Event.json")
""" 原始角色事件文件路径 """
talk_common_path = os.path.join("data", "Talk_Common.json")
""" 原始通用文本文件路径 """
ui_text_path = os.path.join("data", "ui_text.json")
""" 原始ui文本数据文件路径 """
cook_question_path = os.path.join("data", "Cook_Question.json")
""" 原始烹饪问题库数据文件路径 """
official_event_path = os.path.join("data", "Official_Event.json")
""" 原始养成事件数据文件路径（Plan 22 三期） """
config_data: dict[str, dict] = {}
""" 原始json数据 """
character_data: dict[str, dict] = {}
""" 原始角色数据 """
character_talk_data: dict[str, dict] = {}
""" 原始角色口上数据 """
character_event_data: dict[str, dict] = {}
""" 原始角色事件数据 """
talk_common_data: dict[str, dict] = {}
""" 原始通用文本数据 """
ui_text_data: dict[str, dict] = {}
""" 原始ui文本数据 """
cook_question_data: dict[str, dict] = {}
""" 原始烹饪问题库数据 """
official_event_data: dict[str, dict] = {}
""" 原始养成事件数据（Plan 22 三期） """
config_bar: dict[int, config_def.BarConfig] = {}
""" 比例条配置数据 """
config_bar_data: dict[str, int] = {}
""" 比例条名字对应比例条id """
config_image_data: dict[int, int] = {}
""" 人物图片对应图片id """
config_behavior_effect: dict[int, config_def.Behavior_Effect] = {}
""" 行为结算器配置 """
config_behavior_effect_data: dict[str, list] = {}
""" 行为所包含的结算器id数据 """
config_behavior_must_settle_cid_list: list[str] = []
""" 必须计算的行为的cid集合 """
config_behavior_must_show_cid_list: list[str] = []
""" 必须显示的行为的cid集合 """
config_book: dict[int, config_def.Book] = {}
""" 书籍配表数据 """
config_book_type_data: dict[int, set] = {}
""" 书籍各类型下的id集合数据 类型id:书籍id集合 """
config_book_type: dict[int, config_def.BookType] = {}
""" 书籍类型配表数据 """
config_book_type_name_data: dict[str, set] = {}
""" 书籍类型配表数据集合 父类型名:子类型名 """
config_book_excerpt_data: dict[int, config_def.Book_Excerpt] = {}
""" 书籍摘录数据 """
config_book_excerpt_list: dict[int, list] = {}
""" 书籍摘录的列表 """
config_board_game: dict[int, config_def.Board_Game] = {}
""" 桌游类型数据 """
config_character_state: dict[int, config_def.CharacterState] = {}
""" 角色状态属性配表数据 """
config_character_state_type: dict[int, config_def.CharacterStateType] = {}
""" 角色状态类型配表数据 """
config_character_state_type_data: dict[int, list] = {}
""" 角色状态类型下状态属性集合 类型id:属性集合 """
config_character_state_level: dict[int, config_def.Character_State_Level] = {}
""" 角色状态等级配置 """
config_pleasure_relations: dict[int, config_def.Pleasure_Relations] = {}
""" 快感关系配置数据 """
# config_clothing_suit: Dict[int, config_def.ClothingSuit] = {}
# """ 衣服套装配置列表 """
# config_clothing_suit_data: Dict[int, Dict[int, Set]] = {}
# """
# 衣服套装搭配数据
# 套装编号:性别id:服装集合
# """
config_clothing_tem: dict[int, config_def.ClothingTem] = {}
""" 服装模板配置数据 """
config_clothing_type: dict[int, config_def.ClothingType] = {}
""" 衣服种类配置数据 """
config_clothing_type_volume: dict[int, list] = {}
""" 衣服种类容积配置数据 """
config_cloth_part_normal_flow: dict[int, list] = {}
""" 衣服部位正常流通配置数据 """
config_cloth_part_full_flow: dict[int, list] = {}
""" 衣服部位满溢流通配置数据 """
config_cloth_part_extra_flow: dict[int, list] = {}
""" 衣服部位额外流通配置数据 """
config_clothing_use_type: dict[int, config_def.ClothingUseType] = {}
""" 衣服用途配置数据 """
config_work_type: dict[int, config_def.WorkType] = {}
""" 工作种类配置数据 """
config_entertainment: dict[int, config_def.Entertainment] = {}
""" 娱乐配置数据 """
config_reproduction_period: dict[int, config_def.Reproduction_period] = {}
""" 生理周期数据 """
config_body_part: dict[int, config_def.BodyPart] = {}
""" 身体部位配置数据 """
config_body_part_volume: dict[int, list] = {}
""" 身体部位容积数据 """
config_body_part_normal_flow: dict[int, list] = {}
""" 身体部位正常流通数据 """
config_body_part_full_flow: dict[int, list] = {}
""" 身体部位满溢流通数据 """
config_body_part_extra_flow: dict[int, list] = {}
""" 身体部位额外流通数据 """
config_collection_bonus_data: dict[int, config_def.Collection_bouns] = {}
""" 收藏品解锁数据 """
config_facility: dict[int, config_def.Facility] = {}
""" 设施列表数据 """
config_facility_effect: dict[int, config_def.Facility_effect] = {}
""" 设施效果总数据 """
config_facility_effect_data: dict[str, list] = {}
""" 设施效果分类数据 """
config_facility_open: dict[int, config_def.Facility_open] = {}
""" 设施开放数据 """
config_facility_open_name_set: set = set()
""" 设施开放名称集合 """
config_facility_open_name_to_cid: dict[str, int] = {}
""" 设施开放名称对应编号 """
config_resouce: dict[int, config_def.Resource] = {}
""" 资源数据 """
config_resouce_data_of_nation: dict[int, list] = {}
""" 势力特产的资源数据 """
config_first_record_special: dict[int, config_def.FirstRecordSpecial] = {}
""" 特殊履历配置数据 """
config_font: dict[int, config_def.FontConfig] = {}
""" 字体配置数据 """
config_font_data: dict[str, int] = {}
""" 字体名字对应字体id """
config_instruct_type: dict[int, config_def.InstructType] = {}
""" 指令类型配置 """
config_instruct_sex_type: dict[int, config_def.Instruct_Sex_Type] = {}
""" 性爱指令类型配置 """
config_medical_severity: dict[int, config_def.Medical_Severity] = {}
""" 医疗系统病情等级配置 """
config_medical_complication: dict[int, config_def.Medical_Complication] = {}
""" 医疗系统并发症配置 """
config_medical_hospital_level: dict[int, config_def.Medical_Hospital_Level] = {}
""" 医疗部等级→刷新/床位配置 """
config_medical_body_system: dict[int, config_def.Medical_Body_System] = {}
""" 医疗生理系统的部位配置，键为部位ID """
config_medical_body_system_by_system: dict[
    int, dict[int, config_def.Medical_Body_System]
] = {}
""" 医疗生理系统→部位的索引 """
config_medical_complication_detail: dict[
    int, dict[int, dict[int, list[config_def.Medical_Complication]]]
] = {}
""" 并发症详情索引，system_id→part_id→severity_level """
medical_severity_weight_table: list[tuple[int, float]] = []
""" 病情等级抽取用权重表 (severity_id, weight) """
medical_severity_special_medicine: dict[int, dict[int, float]] = {}
""" 病情等级需要的特效药模板，键为病情等级 """
MEDICAL_COMPLICATION_SEVERITY_QUOTA = {0: 3, 1: 2, 2: 1}
""" 各部位轻/中/重并发症数量配额 """
config_item: dict[int, config_def.Item] = {}
""" 道具配置数据 """
config_item_tag_data: dict[str, set] = {}
"""
道具标签配置数据
标签:道具id集合
"""
config_moon: dict[int, config_def.Moon] = {}
""" 月相配置 """
config_moon_data: dict[int, set] = {}
""" 月相类型对应配置id集合 """
config_move_menu_type: dict[int, config_def.MoveMenuType] = {}
""" 移动菜单过滤类型配置 """
config_organ: dict[int, config_def.Organ] = {}
""" 器官种类配置 """
config_organ_data: dict[int, set] = {}
"""
性别对应器官列表配置数据
性别 0:女 1:男 2: 通用
"""
config_ability_type: dict[int, config_def.Ability] = {}
""" 能力种类配置 """
config_ability_type_data: dict[int, set] = {}
"""
类型对应能力列表配置数据
类型 0:感觉,1:扩张,2:刻印,3:基础
"""
config_ability: dict[int, config_def.Ability] = {}
""" 能力类型表 """
config_experience: dict[int, config_def.Experience] = {}
""" 经验配置 """
config_experience_relations: dict[int, config_def.Experience_Relations] = {}
""" 快感经验之间的关系配置 """
config_experience_types: dict[int, config_def.Experience_Types] = {}
""" 经验类型配置 """
config_juel: dict[int, config_def.Juel] = {}
""" 宝珠配置 """
config_profession: dict[int, config_def.Profession] = {}
""" 职业配置 """
config_race: dict[int, config_def.Race] = {}
""" 种族配置 """
config_birthplace: dict[int, config_def.Birthplace] = {}
""" 出生地配置 """
config_nation: dict[int, config_def.Nation] = {}
""" 势力配置 """
config_nation_data_of_country_subordinate: dict[int, list] = {}
""" 国家势力所对应的附属势力表，势力cid：子势力id列表 """
config_diplomatic_policy: dict[int, config_def.Diplomatic_Policy] = {}
""" 外交方针配置 """
config_restaurant: dict[int, config_def.Restaurant] = {}
""" 餐馆配置 """
config_city: dict[int, config_def.City] = {}
""" 城市配置 """
config_city_of_country: dict[int, set] = {}
""" 大地点所属的城市配置 """
config_talent_type: dict[int, config_def.Talent] = {}
""" 素质种类配置 """
config_talent_type_data: dict[int, list] = {}
"""
类型对应素质列表配置数据
类型 0:性素质,1:身体素质,2:精神素质,3:技术素质,4:其他素质
"""
config_talent: dict[int, config_def.Talent] = {}
""" 素质类型表 """
# config_ability_up_type: Dict[int, config_def.AbilityUpType] = {}
# """ 根据能力id和等级来判断升级的前提编号 """
config_ability_up_data: dict[int, dict[int, list]] = {}
"""
能力升级数据
能力id:当前等级:需求分项:需求内容
"""
config_ability_up2_data: dict[int, dict[int, list]] = {}
"""
能力升级备选数据
能力id:当前等级:需求分项:需求内容
"""
config_talent_gain: dict[int, config_def.TalentGain] = {}
"""
获得素质原数据
条目cid:条目内容
"""
config_talent_gain_data: dict[int, config_def.TalentGain] = {}
"""
获得素质_素质排列数据
素质id:条目内容
"""
config_mark_up_data: dict[int, config_def.Mark_Up] = {}
""" 刻印升级数据 """
config_mark_up_data_by_ability: dict[int, dict] = {}
""" 根据刻印能力id和能力等级来获取的刻印升级数据id """
config_mark_up_data_need_state_list: dict[int, list] = {}
""" 刻印升级所需状态列表 """
config_mark_down_data: dict[int, config_def.Mark_Down] = {}
""" 刻印降级数据 """
config_mark_down_data_by_ability: dict[int, dict] = {}
""" 根据刻印能力id和能力等级来获取的刻印降级数据id """
config_instruct_judge_data: dict[int, config_def.InstructJudge] = {}
""" 每个指令的实行值判定数据 """
config_recipes: dict[int, config_def.Recipes] = {}
""" 菜谱配置 """
config_season: dict[int, config_def.Season] = {}
""" 季节配置数据 """
config_sex_tem: dict[int, config_def.SexTem] = {}
""" 性别对应描述和性别器官模板 """
config_jj_tem: dict[int, config_def.JJ] = {}
""" 阴茎对应描述 """
config_tip_data: dict[int, config_def.Tip] = {}
""" 提示对应描述 """
config_tip_data_by_facility: dict[int, list] = {}
""" 设施对应提示 """
config_tip_chara_data: dict[int, config_def.Tip_Chara] = {}
""" 角色文本说明数据 """
config_tip_chara_data_by_adv: dict[int, list] = {}
""" 按adv分类的角色文本说明数据的cid列表  """
config_sun_time: dict[int, config_def.SunTime] = {}
""" 太阳时间配置 """
config_solar_period: dict[int, config_def.SolarPeriod] = {}
""" 节气配置数据 """
config_behavior: dict[str, config_def.Behavior_Data] = {}
""" 角色行为数据 """
config_behavior_id_list_of_group_sex_body_part: dict[str, list] = {}
""" 群交时身体部位占用所对应的的行为id列表 """
config_behavior_by_str: dict[str, config_def.Behavior_Data] = {}
""" 以英文名为键的角色行为数据 """
config_behavior_by_cid: dict[int, config_def.Behavior_Data] = {}
""" 以cid为键的角色行为数据 """
config_talk: dict[str, config_def.Talk] = {}
""" 口上配置 """
config_talk_data: dict[str, set] = {}
""" 角色行为对应口上集合 状态id:口上id列表 """
config_talk_data_by_chara_adv: dict[str, dict] = {}
""" 角色行为对应口上集合再根据角色adv分类 状态id:角色adv:口上id列表 """
config_talk_premise_data: dict[str, set] = {}
""" 口上前提配置数据 """
_config_talk_premise_sorted: dict[str, tuple[set, tuple[str, ...]]] = {}
""" 口上前提预排序缓存：cid -> (原始集合引用, 升序元组) """
_talk_load_listeners: list[Callable[[], object]] = []
""" 口上配置载入或重载完成后的通用通知回调列表 """
config_talk_common_data: dict[str, config_def.Talk_Common] = {}
""" 通用口上配置数据 """
config_talk_common_cid_list_by_type: dict[str, list] = {}
""" 根据类型获取的通用口上cid列表 """
config_talk_common_cid_list_by_part: dict[str, dict] = {}
""" 根据分段的部分类型获取的通用口上cid集合 """
config_talk_common_action_part_type_set: set[str] = set()
""" 动作类分段通用口上的类型名集合（即action_part_*，用于区分部位短词body_part_*） """
config_talk_common_premise_data: dict[str, set] = {}
""" 通用口上前提配置数据 """
_config_talk_common_premise_sorted: dict[str, tuple[set, tuple[str, ...]]] = {}
""" 通用口上前提预排序缓存：cid -> (原始集合引用, 升序元组) """
config_target: dict[str, config_def.Target] = {}
""" 目标配置数据 """
config_target_premise_data: dict[str, set] = {}
""" 目标前提配置数据 """
_config_target_premise_sorted: dict[str, tuple[set, tuple[str, ...]]] = {}
""" 目标前提预排序缓存：cid -> (原始集合引用, 升序元组) """
config_target_type_index: dict[int, list] = {}
""" 目标配置数据的种类索引 """
config_target_type: dict[int, config_def.Target_Type] = {}
""" 目标类型表 """
config_target_effect: dict[str, config_def.TargetEffect] = {}
""" 目标效果配置 """
config_target_effect_data: dict[str, set] = {}
""" 目标效果配置数据 """
config_effect_target_data: dict[str, set] = {}
""" 能达成效果的目标集合 """
config_week_day: dict[int, config_def.WeekDay] = {}
""" 星期描述文本配置数据 """
config_event: dict[str, game_type.Event] = {}
""" 事件配置数据 """
config_event_status_data: dict[str, list] = {}
"""
各个状态下事件列表
状态id:事件id列表
"""
config_event_status_data_by_chara_adv: dict[str, dict] = {}
"""
各个状态下事件列表
状态id:角色adv:事件id列表
"""
config_sleep_level: dict[int, config_def.Sleep_Level] = {}
""" 睡眠等级数据 """
config_drunk_level: dict[int, config_def.Drunk_Level] = {}
""" 醉酒等级数据 """
config_alcohol_level: dict[int, config_def.Alcohol_Level] = {}
""" 酒精等级数据 """
config_hidden_level: dict[int, config_def.Hidden_Level] = {}
""" 隐蔽等级数据 """
config_favorability_level: dict[int, config_def.Favorability_Level] = {}
""" 好感度等级数据 """
config_trust_level: dict[int, config_def.Trust_Level] = {}
""" 信赖等级数据 """
config_seasoning: dict[int, config_def.Seasoning] = {}
""" 调味数据 """
config_prts: dict[int, config_def.Prts] = {}
""" 教程数据 """
config_food_quality: dict[int, config_def.Food_Quality] = {}
""" 食物质量数据 """
config_cook_question: dict[int, dict[str, list]] = {}
""" 烹饪问题库 食物id:烹饪阶段:[问题dict列表] """
config_official_event: dict[str, dict] = {}
""" 公务事件（Plan 23） 事件uid:事件原始dict。
    存的是原始dict不是config_def对象：CSV里空着的选项列在构建时会被整列删掉，
       用对象取属性会 AttributeError，用dict.get()才能安全地表达「这个选项不存在」 """
config_official_event_by_department: dict[int, list] = {}
""" 公务事件按部门分桶 部门id(Facility.csv中type为-1的区块cid):[事件uid列表] """
config_official_event_by_sub_key: dict[tuple, list] = {}
""" 公务事件按 (部门id, 分类内子桶键) 分桶。养成事件的子桶键是成长阶段素质id(0通用/101~104) """
config_prts_data: dict[int, dict[int, dict[int, config_def.Prts]]] = {}
""" 教程数据的具体整理 父id:子id:0问1答:内容 """
config_productformula: dict[int, config_def.ProductFormula] = {}
""" 产品配方数据 条目cid:条目内容 """
config_productformula_data: dict[int, dict[int, int]] = {}
""" 产品配方具体数据 条目cid:[原料id:原料数量] """
config_aromatherapy_recipes: dict[int, config_def.Aromatherapy_Recipes] = {}
""" 香薰疗愈配方数据 """
config_aromatherapy_recipes_data: dict[int, dict[int, int]] = {}
""" 香薰疗愈配方具体数据 配方id:[原料id:原料数量] """
config_first_bonus: dict[int, config_def.First_Bouns] = {}
""" 初始奖励数据 奖励id:奖励内容 """
config_chara_setting: dict[int, config_def.CharaSetting] = {}
""" 角色设置数据 设置id:详细内容 """
config_chara_setting_option: dict[int, list] = {}
""" 角色设置数据的选项数据 设置id:选项序号:选项内容 """
config_system_setting: dict[int, config_def.System_Setting] = {}
""" 系统设置数据 设置id:详细内容 """
config_system_setting_option: dict[int, list] = {}
""" 系统设置数据的选项数据 设置id:选项序号:选项内容 """
config_draw_setting: dict[int, config_def.System_Setting] = {}
""" 绘制设置数据 设置id:详细内容 """
config_draw_setting_option: dict[int, list] = {}
""" 绘制设置数据的选项数据 设置id:选项序号:选项内容 """
config_difficulty_setting: dict[int, config_def.System_Setting] = {}
""" 难度设置数据 设置id:详细内容 """
config_difficulty_setting_option: dict[int, list] = {}
""" 难度设置数据的选项数据 设置id:选项序号:选项内容 """
config_birth_type_setting: dict[int, config_def.System_Setting] = {}
""" 生殖方式设置数据 生育方式id:详细内容（设置id直接取生育方式编号，2多胎胎生/11带壳卵生/12无壳卵生） """
config_birth_type_setting_option: dict[int, list] = {}
""" 生殖方式设置数据的选项数据 生育方式id:选项序号:选项内容 """
config_ai_chat_setting: dict[int, config_def.Ai_Chat_Setting] = {}
""" 文本生成AI设置数据 设置id:详细内容 """
config_ai_chat_setting_option: dict[int, list] = {}
""" 文本生成AI设置数据的选项数据 设置id:选项序号:选项内容 """
config_ai_chat_send_data: dict[int, config_def.Ai_Chat_Send_Data] = {}
""" 文本生成AI发送数据 设置id:详细内容 """
config_physical_exam_setting: dict[int, config_def.Physical_Exam_Setting] = {}
""" 体检设置数据 设置id:详细内容 """
config_physical_exam_setting_option: dict[int, list] = {}
""" 体检设置数据的选项数据 设置id:选项序号:选项内容 """
config_assistant_services: dict[int, config_def.AssistantServices] = {}
""" 助理服务数据 服务id:详细内容 """
config_assistant_services_option: dict[int, dict[int, list]] = {}
""" 角色设置数据的选项数据 设置id:选项序号:选项内容 """
config_confinement_training_setting: dict[
    int, config_def.Confinement_Training_Setting
] = {}
""" 监禁调教设置数据 设置id:详细内容 """
config_confinement_training_setting_option: dict[int, list] = {}
""" 监禁调教设置数据的选项数据 设置id:选项序号:选项内容 """
config_body_manage_requirement: dict[
    int, config_def.Body_Manage_Requirement
] = {}
""" 身体管理需求数据 """
config_visitor_stay_attitude: dict[int, config_def.Visitor_Stay_Attitude] = {}
""" 访客停留态度 """
config_recruitment_strategy: dict[int, config_def.Recruitment_Strategy] = {}
""" 招募策略 """
config_world_setting: dict[int, config_def.World_Setting] = {}
""" 世界设定 """
config_hypnosis_type: dict[int, config_def.Hypnosis_Type] = {}
""" 催眠类型 """
config_hypnosis_sub_type: dict[int, config_def.Hypnosis_Sub_Type] = {}
""" 催眠子类型 """
config_hypnosis_sub_type_by_behaivor: dict[str, int] = {}
""" 催眠子类型按行为对应的数据id """
config_hypnosis_talent_of_npc: dict[int, config_def.Hypnosis_Talent_Of_Npc] = {}
""" 干员获得被催眠素质 """
config_hypnosis_talent_of_pl: dict[int, config_def.Hypnosis_Talent_Of_Pl] = {}
""" 玩家获得催眠素质 """
config_talent_of_arts: dict[int, config_def.Talent_Of_Arts] = {}
""" 源石技艺素质 """
config_roleplay: dict[int, config_def.Roleplay] = {}
""" 角色扮演 """
config_new_round_inherit: dict[int, config_def.New_Round_Inherit] = {}
""" 新周目继承 """
config_new_round_inherit_type_data: dict[int, dict] = {}
""" 新周目继承按类型和等级划分的数据 """
config_commission: dict[int, config_def.Commission] = {}
""" 委托数据 """
config_commission_id_by_country: dict[int, list] = {}
""" 按国家划分的委托id """
config_vehicle: dict[int, config_def.Vehicle] = {}
""" 载具数据 """
config_reputation_level: dict[int, config_def.Reputation_Level] = {}
""" 声望等级数据 """
config_bondage: dict[int, config_def.Bondage] = {}
""" 绳子捆绑数据 """
config_body_item: dict[int, config_def.Body_Item] = {}
""" 身体上装备的H道具数据 """
config_gift_items: dict[int, config_def.Gift_Items] = {}
""" 礼物数据 """
config_equipment_condition: dict[int, config_def.Equipment_Condition] = {}
""" 装备情况数据 """
config_equipment_damage_rate: dict[int, config_def.Equipment_Damage_Rate] = {}
""" 装备损坏概率数据 """
config_equipment_maintain_setting: dict[
    int, config_def.Equipment_Maintain_Setting
] = {}
""" 装备维护设置数据 """
config_equipment_maintain_setting_option: dict[int, list] = {}
""" 装备维护设置数据的选项数据 设置id:选项序号:选项内容 """
config_achievement: dict[int, config_def.Achievement] = {}
""" 成就数据 """
config_achievement_id_relation: dict[int, int] = {}
""" 成就数据的id关联数据，int键为成就cid编号，int值为关联该成就的后置id """
config_supply_strategy: dict[int, config_def.Supply_Strategy] = {}
""" 供电策略数据 """
config_power_generation: dict[int, config_def.Power_Generation] = {}
""" 发电数据: cid -> 数据对象 """
config_power_generation_level_index: dict[str, dict[int, int]] = {}
""" 发电数据索引: 发电类别 -> (等级/分类 -> cid) """
config_power_storage: dict[int, config_def.Power_Storage] = {}
""" 蓄电数据: cid -> 数据对象 """
config_power_storage_level_index: dict[str, dict[int, int]] = {}
""" 蓄电数据索引: 蓄电类别 -> (等级 -> cid) """
config_semen_shoot_amount: dict[int, config_def.Semen_Shoot_Amount] = {}
""" 精液射出量数据 """
config_ability_lv_adjust: dict[int, config_def.Ability_Lv_Adjust] = {}
""" 能力等级调整数据 """
config_sex_position_data: dict[int, config_def.Sex_Position] = {}
""" 性交姿势数据 """
config_instruct: dict[int, config_def.InstructConfig] = {}
""" 指令完整配置数据 cid -> 配置对象 """
config_instruct_by_id: dict[str, int] = {}
""" 指令完整配置数据（按指令ID索引）instruct_id(str) -> 指令cid(int) """


def load_data_json() -> None:
    """载入data.json、character.json与ui_text.json内配置数据；口上、事件、题库与公务事件的 json 由各自的载入函数读入"""
    global config_data, character_data, ui_text_data
    config_data = json_handle.load_json(data_path)
    character_data = json_handle.load_json(character_path)
    ui_text_data = json_handle.load_json(ui_text_path)


def load_optional_json(path: str) -> dict[str, dict]:
    """读入 path 处的 json，文件不存在时返回空字典：旧构建产物没有题库与公务事件文件"""
    if not os.path.exists(path):
        return {}
    return json_handle.load_json(path)


def reload_talk_data() -> None:
    """重新载入口上配置数据"""
    global character_event_data
    character_event_data = json_handle.load_json(character_event_path)
    load_talk()


def translate_data(data: dict) -> None:
    """
    按指定字段翻译数据
    Keyword arguments:
    data -- 待翻译的字典数据
    """
    if "gettext" not in data:
        return
    for now_data in data["data"]:
        for key in now_data:
            if key == "null":
                print(f"debug 遇到无效key: {key}，now_data :", now_data)
            if data["gettext"].get(key) or key == "name":
                # print("now_data :",now_data)
                now_data[key] = get_text._(now_data[key])


def _parse_special_medicine_template(template_str: str) -> dict[int, float]:
    """解析病情等级配置中的特效药模板字符串"""
    result: dict[int, float] = {}
    if not template_str:
        return result
    for chunk in template_str.split("|"):
        now_chunk = chunk.strip()
        if not now_chunk:
            continue
        part_list = now_chunk.split(":")
        if len(part_list) != 2:
            raise ValueError(
                f"Medical_Severity 特效药模板格式错误: {now_chunk}"
            )
        resource_id = int(part_list[0])
        amount = float(part_list[1])
        result[resource_id] = amount
    return result


def translate_ui_text() -> None:
    """翻译ui文本数据"""
    for file in ui_text_data:
        for key in ui_text_data[file]:
            ui_text_data[file][key] = get_text._(ui_text_data[file][key])


def load_ability_type() -> None:
    """载入能力类型具体配置数据（按能力类型分类）"""
    now_data = config_data["AbilityType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Ability()
        now_tem.__dict__ = tem_data
        config_ability_type[now_tem.cid] = now_tem


def load_ability_type_data() -> None:
    """载入能力类型配置数据"""
    now_data = config_data["Ability"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Ability()
        now_tem.__dict__ = tem_data
        config_ability[now_tem.cid] = now_tem
        config_ability_type_data.setdefault(now_tem.ability_type, set())
        config_ability_type_data[now_tem.ability_type].add(now_tem.cid)


# def load_ability_up_type():
#     """根据能力id和等级来判断升级的前提编号"""
#     now_data = config_data["AbilityUpType"]
#     translate_data(now_data)
#     for tem_data in now_data["data"]:
#         now_tem = config_def.AbilityUpType()
#         now_tem.__dict__ = tem_data
#         config_ability_up_type[now_tem.cid] = now_tem


def load_ability_up_data() -> None:
    """载入根据编号来判断具体的能力升级的具体数据"""
    now_data = config_data["AbilityUp"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.AbilityUp()
        now_tem.__dict__ = tem_data
        config_ability_up_data.setdefault(now_tem.ability_id, {})
        config_ability_up_data[now_tem.ability_id].setdefault(
            now_tem.now_level, []
        )

        # 以&为分割判定是否有多个需求
        if "&" not in now_tem.up_need:
            config_ability_up_data[now_tem.ability_id][
                now_tem.now_level
            ].append(now_tem.up_need)
        else:
            up_need_list = now_tem.up_need.split("&")
            for up_need in up_need_list:
                config_ability_up_data[now_tem.ability_id][
                    now_tem.now_level
                ].append(up_need)

        # 新增：处理up_need2列，若不为'无'，则存入config_ability_up2_data
        if (
            hasattr(now_tem, "up_need2")
            and now_tem.up_need2
            and now_tem.up_need2 != ("无")
        ):
            config_ability_up2_data.setdefault(now_tem.ability_id, {})
            config_ability_up2_data[now_tem.ability_id].setdefault(
                now_tem.now_level, []
            )
            if "&" not in now_tem.up_need2:
                config_ability_up2_data[now_tem.ability_id][
                    now_tem.now_level
                ].append(now_tem.up_need2)
            else:
                up_need2_list = now_tem.up_need2.split("&")
                for up_need2 in up_need2_list:
                    config_ability_up2_data[now_tem.ability_id][
                        now_tem.now_level
                    ].append(up_need2)


def load_talent_gain_data() -> None:
    """载入获得素质数据"""
    now_data = config_data["TalentGain"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.TalentGain()
        now_tem.__dict__ = tem_data
        config_talent_gain[now_tem.cid] = now_tem
        config_talent_gain_data[now_tem.talent_id] = now_tem


def load_mark_up_data() -> None:
    """载入刻印升级数据"""
    now_data = config_data["Mark_Up"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Mark_Up()
        now_tem.__dict__ = tem_data
        config_mark_up_data[now_tem.cid] = now_tem
        config_mark_up_data_by_ability.setdefault(now_tem.ability_id, {})
        config_mark_up_data_by_ability[now_tem.ability_id][
            now_tem.now_level
        ] = now_tem.cid
        config_mark_up_data_need_state_list.setdefault(now_tem.cid, [])
        # 如果存在|符号，说明有权重调整
        if "|" in now_tem.need_state_1:
            state_id = int(now_tem.need_state_1.split("|")[0])
            adjust = float(now_tem.need_state_1.split("|")[1])
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [state_id, adjust]
            )
        else:
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [int(now_tem.need_state_1)]
            )
        if "|" in now_tem.need_state_2:
            state_id = int(now_tem.need_state_2.split("|")[0])
            adjust = float(now_tem.need_state_2.split("|")[1])
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [state_id, adjust]
            )
        else:
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [int(now_tem.need_state_2)]
            )
        if "|" in now_tem.need_state_3:
            state_id = int(now_tem.need_state_3.split("|")[0])
            adjust = float(now_tem.need_state_3.split("|")[1])
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [state_id, adjust]
            )
        else:
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [int(now_tem.need_state_3)]
            )
        if "|" in now_tem.need_state_4:
            state_id = int(now_tem.need_state_4.split("|")[0])
            adjust = float(now_tem.need_state_4.split("|")[1])
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [state_id, adjust]
            )
        else:
            config_mark_up_data_need_state_list[now_tem.cid].append(
                [int(now_tem.need_state_4)]
            )


def load_mark_down_data() -> None:
    """载入刻印升级数据"""
    now_data = config_data["Mark_Down"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Mark_Down()
        now_tem.__dict__ = tem_data
        config_mark_down_data[now_tem.cid] = now_tem
        config_mark_down_data_by_ability.setdefault(now_tem.ability_id, {})
        config_mark_down_data_by_ability[now_tem.ability_id][
            now_tem.now_level
        ] = now_tem.cid


def load_instruct_judge_data() -> None:
    """每个指令的实行值判定数据"""
    now_data = config_data["InstructJudge"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.InstructJudge()
        now_tem.__dict__ = tem_data
        config_instruct_judge_data[now_tem.cid] = now_tem


def load_experience() -> None:
    """载入经验数据"""
    now_data = config_data["Experience"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Experience()
        now_tem.__dict__ = tem_data
        config_experience[now_tem.cid] = now_tem


def load_experience_relations() -> None:
    """载入快感经验之间的关系数据"""
    now_data = config_data["Experience_Relations"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Experience_Relations()
        now_tem.__dict__ = tem_data
        config_experience_relations[now_tem.base_exp_id] = now_tem


def load_experience_types() -> None:
    """载入经验类型数据"""
    now_data = config_data["Experience_Types"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Experience_Types()
        now_tem.__dict__ = tem_data
        config_experience_types[now_tem.type_id] = now_tem


def load_juel() -> None:
    """载入宝珠数据"""
    now_data = config_data["Juel"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Juel()
        now_tem.__dict__ = tem_data
        config_juel[now_tem.cid] = now_tem


def load_profession() -> None:
    """载入职业数据"""
    now_data = config_data["Profession"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Profession()
        now_tem.__dict__ = tem_data
        config_profession[now_tem.cid] = now_tem


def load_race() -> None:
    """载入职业数据"""
    now_data = config_data["Race"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Race()
        now_tem.__dict__ = tem_data
        config_race[now_tem.cid] = now_tem


def load_birthplace() -> None:
    """载入出生地数据"""
    now_data = config_data["Birthplace"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Birthplace()
        now_tem.__dict__ = tem_data
        config_birthplace[now_tem.cid] = now_tem


def load_nation() -> None:
    """载入势力数据"""
    now_data = config_data["Nation"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Nation()
        now_tem.__dict__ = tem_data
        config_nation[now_tem.cid] = now_tem

        # 以国家id为键，存储对应的势力id列表
        now_cid = now_tem.cid
        if 11 < now_cid < 500:
            # 如果个位是1的话，则是总势力
            if (
                now_cid % 10 == 1
                and now_cid not in config_nation_data_of_country_subordinate
            ):
                config_nation_data_of_country_subordinate[now_cid] = []
            # 如果个位不是1的话，则是附属势力
            elif now_cid % 10 != 1:
                father_cid = now_cid // 10 * 10 + 1
                config_nation_data_of_country_subordinate.setdefault(
                    father_cid, []
                )
                config_nation_data_of_country_subordinate[father_cid].append(
                    now_cid
                )
        elif now_cid > 500:
            config_nation_data_of_country_subordinate[now_cid] = []


def load_diplomatic_policy() -> None:
    """载入外交方针配置"""
    now_data = config_data["Diplomatic_Policy"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Diplomatic_Policy()
        now_tem.__dict__ = tem_data
        config_diplomatic_policy[now_tem.cid] = now_tem


def load_restaurant() -> None:
    """载入餐馆数据"""
    now_data = config_data["Restaurant"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Restaurant()
        now_tem.__dict__ = tem_data
        config_restaurant[now_tem.cid] = now_tem


def load_city() -> None:
    """载入城市数据"""
    now_data = config_data["City"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.City()
        now_tem.__dict__ = tem_data
        config_city[now_tem.cid] = now_tem
        config_city_of_country.setdefault(now_tem.country_id, set())
        config_city_of_country[now_tem.country_id].add(now_tem.cid)


def load_talent_type() -> None:
    """载入素质类型具体配置数据（按能力类型分类）"""
    now_data = config_data["TalentType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Talent()
        now_tem.__dict__ = tem_data
        config_talent_type[now_tem.cid] = now_tem


def load_talent_type_data() -> None:
    """载入素质类型配置数据"""
    now_data = config_data["Talent"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Talent()
        now_tem.__dict__ = tem_data
        config_talent[now_tem.cid] = now_tem
        config_talent_type_data.setdefault(now_tem.Talent_type, [])
        config_talent_type_data[now_tem.Talent_type].append(now_tem.cid)


def load_bar_data() -> None:
    """载入比例条配置数据"""
    now_data = config_data["BarConfig"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_bar = config_def.BarConfig()
        # print("now_bar :",now_bar)
        # print("tem_data :",tem_data)
        now_bar.__dict__ = tem_data
        config_bar[now_bar.cid] = now_bar
        config_bar_data[now_bar.name] = now_bar.cid


def load_behavior_effect_data() -> None:
    """载入行为结算器配置"""
    now_data = config_data["Behavior_Effect"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Behavior_Effect()
        now_tem.__dict__ = tem_data
        config_behavior_effect[now_tem.cid] = now_tem
        config_behavior_effect_data.setdefault(now_tem.behavior_id, [])
        # config_behavior_effect_data[now_tem.behavior_id].add(now_tem.effect_id)

        if " - " not in now_tem.effect_id:
            # 如果now_tem.effect_id是数字，则转为int
            if now_tem.effect_id.isdigit():
                config_behavior_effect_data[now_tem.behavior_id].append(
                    int(now_tem.effect_id)
                )
            # 否则是字符串，直接添加
            else:
                config_behavior_effect_data[now_tem.behavior_id].append(
                    now_tem.effect_id
                )
        else:
            effect_list = now_tem.effect_id.split(" - ")
            for effect in effect_list:
                # 如果effect是数字，则转为int
                if effect.isdigit():
                    config_behavior_effect_data[now_tem.behavior_id].append(
                        int(effect)
                    )
                # 否则是字符串，直接添加
                else:
                    config_behavior_effect_data[now_tem.behavior_id].append(
                        effect
                    )
        # 如果行为结算器中包含997效果，则将该行为id存入必须计算行为集合
        if 997 in config_behavior_effect_data[now_tem.behavior_id]:
            config_behavior_must_settle_cid_list.append(now_tem.behavior_id)
        # 如果行为结算器中包含998效果，则将该行为id存入必须展示行为集合
        if 998 in config_behavior_effect_data[now_tem.behavior_id]:
            config_behavior_must_show_cid_list.append(now_tem.behavior_id)


def load_book_data() -> None:
    """载入书籍配置数据"""
    now_data = config_data["Book"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Book()
        now_tem.__dict__ = tem_data
        config_book[now_tem.cid] = now_tem
        config_book_type_data.setdefault(now_tem.type, set())
        config_book_type_data[now_tem.type].add(now_tem.cid)


def load_book_type() -> None:
    """载入书籍种类配置数据"""
    now_data = config_data["BookType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.BookType()
        now_type.__dict__ = tem_data
        config_book_type[now_type.cid] = now_type
        config_book_type_name_data.setdefault(now_type.father_type_name, set())
        config_book_type_name_data[now_type.father_type_name].add(
            now_type.son_type_name
        )


def load_book_excerpt() -> None:
    """载入书籍摘录配置数据"""
    now_data = config_data["Book_Excerpt"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Book_Excerpt()
        now_tem.__dict__ = tem_data
        config_book_excerpt_data[now_tem.cid] = now_tem
        config_book_excerpt_list.setdefault(now_tem.cid, [])
        config_book_excerpt_list[now_tem.cid].append(now_tem.excerpt1)
        config_book_excerpt_list[now_tem.cid].append(now_tem.excerpt2)
        config_book_excerpt_list[now_tem.cid].append(now_tem.excerpt3)
        config_book_excerpt_list[now_tem.cid].append(now_tem.excerpt4)
        config_book_excerpt_list[now_tem.cid].append(now_tem.excerpt5)


def load_board_game() -> None:
    """载入桌游类型数据"""
    now_data = config_data["Board_Game"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.Board_Game()
        now_type.__dict__ = tem_data
        config_board_game[now_type.cid] = now_type


def load_character_state_data() -> None:
    """载入角色状态属性配表数据"""
    now_data = config_data["CharacterState"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.CharacterState()
        now_tem.__dict__ = tem_data
        config_character_state[now_tem.cid] = now_tem
        config_character_state_type_data.setdefault(now_tem.type, [])
        config_character_state_type_data[now_tem.type].append(now_tem.cid)


def load_character_state_type_data() -> None:
    """载入角色状态类型配表数据"""
    now_data = config_data["CharacterStateType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.CharacterStateType()
        now_tem.__dict__ = tem_data
        config_character_state_type[now_tem.cid] = now_tem


def load_character_state_level() -> None:
    """载入角色状态等级配置"""
    now_data = config_data["Character_State_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Character_State_Level()
        now_tem.__dict__ = tem_data
        config_character_state_level[now_tem.cid] = now_tem


def load_pleasure_relations() -> None:
    """载入快感关系配置数据"""
    now_data = config_data["Pleasure_Relations"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Pleasure_Relations()
        now_tem.__dict__ = tem_data
        config_pleasure_relations[now_tem.cid] = now_tem


# def load_clothing_suit():
#     """载入衣服套装配置数据"""
#     now_data = config_data["ClothingSuit"]
#     translate_data(now_data)
#     for tem_data in now_data["data"]:
#         now_tem = config_def.ClothingSuit()
#         now_tem.__dict__ = tem_data
#         config_clothing_suit[now_tem.cid] = now_tem
#         config_clothing_suit_data.setdefault(now_tem.suit_type, {})
#         config_clothing_suit_data[now_tem.suit_type].setdefault(now_tem.sex, set())
#         config_clothing_suit_data[now_tem.suit_type][now_tem.sex].add(now_tem.clothing_id)


def load_clothing_tem() -> None:
    """载入服装模板配置数据"""
    now_data = config_data["ClothingTem"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.ClothingTem()
        now_tem.__dict__ = tem_data
        config_clothing_tem[now_tem.cid] = now_tem


def load_clothing_type() -> None:
    """载入衣服种类配置数据"""
    now_data = config_data["ClothingType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.ClothingType()
        now_type.__dict__ = tem_data
        config_clothing_type[now_type.cid] = now_type

        # 流通表
        def update_config_flow(
            flow_str: str, config_dict: dict[int, list[str]], cid: int
        ) -> None:
            if flow_str == "无":
                config_dict[cid] = []
            elif "+" in flow_str:
                flow_list = flow_str.split("+")
                config_dict[cid] = flow_list
            else:
                config_dict[cid] = [flow_str]

        update_config_flow(
            now_type.normal_flow_table,
            config_cloth_part_normal_flow,
            now_type.cid,
        )
        update_config_flow(
            now_type.full_flow_table, config_cloth_part_full_flow, now_type.cid
        )
        update_config_flow(
            now_type.extra_flow_table,
            config_cloth_part_extra_flow,
            now_type.cid,
        )


def load_clothing_use_type() -> None:
    """载入衣服用途配置数据"""
    now_data = config_data["ClothingUseType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.ClothingUseType()
        now_type.__dict__ = tem_data
        config_clothing_use_type[now_type.cid] = now_type


def load_work_type() -> None:
    """载入工作种类配置数据"""
    now_data = config_data["WorkType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.WorkType()
        now_type.__dict__ = tem_data
        config_work_type[now_type.cid] = now_type


def load_entertainment() -> None:
    """载入娱乐配置数据"""
    now_data = config_data["Entertainment"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.Entertainment()
        now_type.__dict__ = tem_data
        config_entertainment[now_type.cid] = now_type


def load_reproduction_period() -> None:
    """载入生理周期数据"""
    now_data = config_data["Reproduction_period"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.Reproduction_period()
        now_type.__dict__ = tem_data
        config_reproduction_period[now_type.cid] = now_type


def load_body_part() -> None:
    """载入身体部位配置数据"""
    now_data = config_data["BodyPart"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.BodyPart()
        now_type.__dict__ = tem_data
        config_body_part[now_type.cid] = now_type

        # 流通表
        def update_config_flow(
            flow_str: str, config_dict: dict[int, list[str]], cid: int
        ) -> None:
            if flow_str == "无":
                config_dict[cid] = []
            elif "+" in flow_str:
                flow_list = flow_str.split("+")
                config_dict[cid] = flow_list
            else:
                config_dict[cid] = [flow_str]

        update_config_flow(
            now_type.normal_flow_table,
            config_body_part_normal_flow,
            now_type.cid,
        )
        update_config_flow(
            now_type.full_flow_table, config_body_part_full_flow, now_type.cid
        )
        update_config_flow(
            now_type.extra_flow_table, config_body_part_extra_flow, now_type.cid
        )


def load_collection_bonus_data() -> None:
    """载入收藏品奖励数据"""
    now_data = config_data["Collection_bouns"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.Collection_bouns()
        now_type.__dict__ = tem_data
        config_collection_bonus_data[now_type.cid] = now_type


def load_facility() -> None:
    """载入设施列表数据"""
    now_data = config_data["Facility"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Facility()
        now_tem.__dict__ = tem_data
        config_facility[now_tem.cid] = now_tem


def load_facility_effect() -> None:
    """载入设施效果数据"""
    now_data = config_data["Facility_effect"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Facility_effect()
        now_tem.__dict__ = tem_data
        config_facility_effect[now_tem.cid] = now_tem
        config_facility_effect_data.setdefault(now_tem.name, [])
        # 补个0，让序号=等级
        if config_facility_effect_data[now_tem.name] == []:
            config_facility_effect_data[now_tem.name].append(0)

        config_facility_effect_data[now_tem.name].append(now_tem.cid)
    # print(f"debug config_facility_effect_data = {config_facility_effect_data}")


def load_facility_open() -> None:
    """载入设施开放数据"""
    now_data = config_data["Facility_open"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Facility_open()
        now_tem.__dict__ = tem_data
        config_facility_open[now_tem.cid] = now_tem
        config_facility_open_name_set.add(now_tem.name)
        config_facility_open_name_to_cid[now_tem.name] = now_tem.cid


def load_resouce() -> None:
    """载入资源数据"""
    now_data = config_data["Resource"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Resource()
        now_tem.__dict__ = tem_data
        config_resouce[now_tem.cid] = now_tem
        # 势力对应资源
        if now_tem.specialty != 0:
            config_resouce_data_of_nation.setdefault(now_tem.specialty, [])
            config_resouce_data_of_nation[now_tem.specialty].append(now_tem.cid)


def load_first_record_special() -> None:
    """载入特殊履历配置数据"""
    now_data = config_data["FirstRecordSpecial"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.FirstRecordSpecial()
        now_tem.__dict__ = tem_data
        config_first_record_special[now_tem.cid] = now_tem


def load_font_data() -> None:
    """载入字体配置数据"""
    now_data = config_data["FontConfig"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_font = config_def.FontConfig()
        now_font.__dict__ = tem_data
        config_font[now_font.cid] = now_font
        config_font_data[now_font.name] = now_font.cid


def load_instruct_type() -> None:
    """载入指令类型配置数据"""
    now_data = config_data["InstructType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.InstructType()
        now_tem.__dict__ = tem_data
        config_instruct_type[now_tem.cid] = now_tem


def load_instruct_sex_type() -> None:
    """载入性爱指令类型配置数据"""
    now_data = config_data["Instruct_Sex_Type"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Instruct_Sex_Type()
        now_tem.__dict__ = tem_data
        config_instruct_sex_type[now_tem.cid] = now_tem


def load_medical_body_system() -> None:
    """载入医疗生理系统部位配置"""
    config_medical_body_system.clear()
    config_medical_body_system_by_system.clear()
    if "Medical_Body_System" not in config_data:
        return
    now_data = config_data["Medical_Body_System"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_type = config_def.Medical_Body_System()
        now_type.__dict__ = tem_data
        if now_type.gender_limit not in (0, 1, 2):
            raise ValueError(
                f"Medical_Body_System 部位性别限制仅允许 0/1/2, system={now_type.system_id}, part={now_type.part_id}"
            )
        if now_type.part_type not in (0, 1):
            raise ValueError(
                f"Medical_Body_System 部位类型仅允许 0/1, system={now_type.system_id}, part={now_type.part_id}"
            )
        if now_type.part_id in config_medical_body_system:
            raise ValueError(
                f"Medical_Body_System 中的部位ID重复: {now_type.part_id}"
            )
        config_medical_body_system[now_type.part_id] = now_type
        config_medical_body_system_by_system.setdefault(now_type.system_id, {})[
            now_type.part_id
        ] = now_type


def load_medical_severity() -> None:
    """载入医疗系统病情等级配置"""
    if "Medical_Severity" not in config_data:
        return
    now_data = config_data["Medical_Severity"]
    translate_data(now_data)
    config_medical_severity.clear()
    medical_severity_weight_table.clear()
    medical_severity_special_medicine.clear()
    for tem_data in now_data["data"]:
        now_type = config_def.Medical_Severity()
        now_type.__dict__ = tem_data
        config_medical_severity[now_type.cid] = now_type
        medical_severity_weight_table.append(
            (now_type.cid, float(now_type.weight))
        )
        template_raw = getattr(now_type, "special_medicine_template", "") or ""
        medical_severity_special_medicine[now_type.cid] = (
            _parse_special_medicine_template(template_raw)
        )


def load_medical_complication() -> None:
    """载入医疗系统并发症配置"""
    if "Medical_Complication" not in config_data:
        return
    now_data = config_data["Medical_Complication"]
    translate_data(now_data)
    config_medical_complication.clear()
    config_medical_complication_detail.clear()
    for tem_data in now_data["data"]:
        now_type = config_def.Medical_Complication()
        now_type.__dict__ = tem_data
        if now_type.severity_level not in MEDICAL_COMPLICATION_SEVERITY_QUOTA:
            raise ValueError(f"非法的并发症严重等级: {now_type.severity_level}")
        if now_type.system_id not in config_medical_body_system_by_system:
            raise ValueError(f"并发症引用了不存在的系统: {now_type.system_id}")
        if (
            now_type.part_id
            not in config_medical_body_system_by_system[now_type.system_id]
        ):
            raise ValueError(
                f"并发症引用了不存在的部位: {now_type.system_id}-{now_type.part_id}"
            )
        if now_type.severity_level == 2 and now_type.requires_surgery != 1:
            raise ValueError(
                f"重症并发症 requires_surgery 必须为 1, cid={now_type.cid}"
            )
        config_medical_complication[now_type.cid] = now_type
        detail_bucket = (
            config_medical_complication_detail.setdefault(
                now_type.system_id, {}
            )
            .setdefault(now_type.part_id, {})
            .setdefault(now_type.severity_level, [])
        )
        detail_bucket.append(now_type)
    for system_id, part_map in config_medical_complication_detail.items():
        for part_id, severity_map in part_map.items():
            for (
                severity_level,
                require_count,
            ) in MEDICAL_COMPLICATION_SEVERITY_QUOTA.items():
                now_count = len(severity_map.get(severity_level, []))
                if now_count != require_count:
                    raise ValueError(
                        f"部位 {system_id}-{part_id} 的严重等级 {severity_level} 数量应为 {require_count}，当前为 "
                        f"{now_count}"
                    )


def load_medical_hospital_level() -> None:
    """载入医疗部等级配置"""
    if "Medical_Hospital_Level" not in config_data:
        return
    now_data = config_data["Medical_Hospital_Level"]
    translate_data(now_data)
    config_medical_hospital_level.clear()
    for tem_data in now_data["data"]:
        now_type = config_def.Medical_Hospital_Level()
        now_type.__dict__ = tem_data
        config_medical_hospital_level[now_type.facility_level] = now_type


def load_item() -> None:
    """载入道具配置数据"""
    now_data = config_data["Item"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Item()
        now_tem.__dict__ = tem_data
        config_item[now_tem.cid] = now_tem
        config_item_tag_data.setdefault(now_tem.tag, set())
        config_item_tag_data[now_tem.tag].add(now_tem.cid)


def load_moon() -> None:
    """载入月相配置"""
    now_data = config_data["Moon"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Moon()
        now_tem.__dict__ = tem_data
        config_moon[now_tem.cid] = now_tem
        config_moon_data.setdefault(now_tem.type, set())
        config_moon_data[now_tem.type].add(now_tem.cid)


def load_move_menu_type() -> None:
    """载入移动菜单过滤类型配置"""
    now_data = config_data["MoveMenuType"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.MoveMenuType()
        now_tem.__dict__ = tem_data
        config_move_menu_type[now_tem.cid] = now_tem


def load_organ_data() -> None:
    """载入器官种类配置"""
    now_data = config_data["Organ"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Organ()
        now_tem.__dict__ = tem_data
        config_organ[now_tem.cid] = now_tem
        config_organ_data.setdefault(now_tem.organ_type, set())
        config_organ_data[now_tem.organ_type].add(now_tem.cid)


def load_recipes() -> None:
    """载入菜谱配置数据"""
    now_data = config_data["Recipes"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Recipes()
        now_tem.__dict__ = tem_data
        config_recipes[now_tem.cid] = now_tem


def load_season() -> None:
    """载入季节配置"""
    now_data = config_data["Season"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Season()
        now_tem.__dict__ = tem_data
        config_season[now_tem.cid] = now_tem


def load_sex_tem() -> None:
    """载入性别对应描述和性别器官模板数据"""
    now_data = config_data["SexTem"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.SexTem()
        now_tem.__dict__ = tem_data
        config_sex_tem[now_tem.cid] = now_tem


def load_jj_tem() -> None:
    """载入阴茎模板数据"""
    now_data = config_data["JJ"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.JJ()
        now_tem.__dict__ = tem_data
        config_jj_tem[now_tem.cid] = now_tem


def load_tip() -> None:
    """载入提示数据"""
    now_data = config_data["Tip"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Tip()
        now_tem.__dict__ = tem_data
        config_tip_data[now_tem.cid] = now_tem
        if now_tem.facility_id != -1:
            config_tip_data_by_facility.setdefault(now_tem.facility_id, [])
            config_tip_data_by_facility[now_tem.facility_id].append(now_tem.cid)


def load_tip_chara() -> None:
    """载入角色提示数据"""
    now_data = config_data["Tip_Chara"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Tip_Chara()
        now_tem.__dict__ = tem_data
        config_tip_chara_data[now_tem.cid] = now_tem
        config_tip_chara_data_by_adv.setdefault(now_tem.chara_adv_id, [])
        config_tip_chara_data_by_adv[now_tem.chara_adv_id].append(now_tem.cid)


def load_solar_period() -> None:
    """载入节气配置"""
    now_data = config_data["SolarPeriod"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.SolarPeriod()
        now_tem.__dict__ = tem_data
        config_solar_period[now_tem.cid] = now_tem


def load_behavior() -> None:
    """载入行为数据"""
    now_data = config_data["Behavior_Data"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Behavior_Data()
        now_tem.__dict__ = tem_data
        config_behavior[now_tem.en_name] = now_tem
        # 以英文名为键的数据
        config_behavior_by_str[now_tem.en_name] = now_tem
        config_behavior_by_cid[now_tem.cid] = now_tem
        # 拆解tag为列表
        tag_list = now_tem.tag.split("|")
        if not len(tag_list):
            continue
        # 以tag为键，存储对应的状态id列表
        for tag_name in ["插入", "侍奉", "口", "手", "肛", "道具"]:
            if tag_name in tag_list:
                config_behavior_id_list_of_group_sex_body_part.setdefault(
                    tag_name, []
                )
                config_behavior_id_list_of_group_sex_body_part[tag_name].append(
                    now_tem.en_name
                )
                # 每个状态仅存进一个组中
                break


def load_sun_time() -> None:
    """载入太阳时间配置"""
    now_data = config_data["SunTime"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.SunTime()
        now_tem.__dict__ = tem_data
        config_sun_time[now_tem.cid] = now_tem


def register_talk_load_listener(listener: Callable[[], object]) -> None:
    """登记口上配置载入完成后的通知回调，同一回调不重复登记。"""
    if listener not in _talk_load_listeners:
        _talk_load_listeners.append(listener)


def unregister_talk_load_listener(listener: Callable[[], object]) -> None:
    """注销已登记的口上配置载入通知回调。"""
    if listener in _talk_load_listeners:
        _talk_load_listeners.remove(listener)


def _rebuild_sorted_premises(
    table: dict[str, set],
    cache: dict[str, tuple[set, tuple[str, ...]]],
) -> None:
    """将静态前提集合表预排序并缓存为升序元组。"""
    cache.clear()
    for cid, premises in table.items():
        cache[cid] = (premises, tuple(sorted(premises)))


def _sorted_premises(
    table: dict[str, set],
    cache: dict[str, tuple[set, tuple[str, ...]]],
    cid: str,
) -> Sequence[str]:
    """取 cid 预排序的前提序列；若集合被外部替换或改写则回退现排。"""
    raw = table[cid]
    hit = cache.get(cid)
    if hit is not None and hit[0] is raw and len(hit[1]) == len(raw):
        return hit[1]
    return sorted(raw)


def sorted_target_premises(target_cid: str) -> Sequence[str]:
    """返回目标 target_cid 预排序的前提序列。"""
    return _sorted_premises(
        config_target_premise_data, _config_target_premise_sorted, target_cid
    )


def sorted_talk_premises(talk_cid: str) -> Sequence[str]:
    """返回口上 talk_cid 预排序的前提序列。"""
    return _sorted_premises(
        config_talk_premise_data, _config_talk_premise_sorted, talk_cid
    )


def sorted_talk_common_premises(talk_common_cid: str) -> Sequence[str]:
    """返回通用口上 talk_common_cid 预排序的前提序列。"""
    return _sorted_premises(
        config_talk_common_premise_data,
        _config_talk_common_premise_sorted,
        talk_common_cid,
    )


def load_talk() -> None:
    """载入口上配置"""
    global character_talk_data
    character_talk_data = json_handle.load_json(character_talk_path)
    now_data = character_talk_data["Talk"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Talk()
        now_tem.__dict__ = tem_data
        config_talk[now_tem.cid] = now_tem
        config_talk_data.setdefault(now_tem.behavior_id, set()).add(now_tem.cid)
        adv_bucket = config_talk_data_by_chara_adv.setdefault(
            now_tem.behavior_id, {}
        ).setdefault(int(now_tem.adv_id), {})
        adv_bucket.setdefault(getattr(now_tem, "version", 1), []).append(
            now_tem.cid
        )
        config_talk_premise_data.setdefault(now_tem.cid, set()).update(
            now_tem.premise.split("&")
        )
    _rebuild_sorted_premises(
        config_talk_premise_data, _config_talk_premise_sorted
    )
    for listener in tuple(_talk_load_listeners):
        listener()


def load_talk_common() -> None:
    """载入通用文本配置"""
    global talk_common_data
    talk_common_data = json_handle.load_json(talk_common_path)
    now_data = talk_common_data["Talk_Common"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Talk_Common()
        now_tem.__dict__ = tem_data
        config_talk_common_data[now_tem.cid] = now_tem
        real_type_id = now_tem.type_id
        # 判断是否为分段式
        if "part" in real_type_id:
            # 真实id是"part_"之后的部分
            part_id = real_type_id[-1]
            real_type_id = real_type_id.split("part_")[-1][:-2]
            config_talk_common_cid_list_by_part.setdefault(real_type_id, {})
            config_talk_common_cid_list_by_part[real_type_id].setdefault(
                part_id, []
            )
            config_talk_common_cid_list_by_part[real_type_id][part_id].append(
                now_tem.cid
            )
            # 记录动作类分段，供纸娃娃地文详细程度分档使用（部位短词body_part_*不入此集合）
            if now_tem.type_id.startswith("action_"):
                config_talk_common_action_part_type_set.add(real_type_id)
        config_talk_common_cid_list_by_type.setdefault(real_type_id, [])
        config_talk_common_cid_list_by_type[real_type_id].append(now_tem.cid)

        config_talk_common_premise_data.setdefault(now_tem.cid, set())
        if "&" not in now_tem.premise:
            config_talk_common_premise_data[now_tem.cid].add(now_tem.premise)
        else:
            premise_list = now_tem.premise.split("&")
            for premise in premise_list:
                config_talk_common_premise_data[now_tem.cid].add(premise)
    _rebuild_sorted_premises(
        config_talk_common_premise_data, _config_talk_common_premise_sorted
    )


def load_target() -> None:
    """载入目标配置"""
    now_data = config_data["Target"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Target()
        now_tem.__dict__ = tem_data
        config_target[now_tem.cid] = now_tem

        # 目标前提数据
        config_target_premise_data.setdefault(now_tem.cid, set())
        if len(now_tem.premise_id):
            if "|" not in now_tem.premise_id:
                config_target_premise_data[now_tem.cid].add(now_tem.premise_id)
            else:
                premise_list = now_tem.premise_id.split("|")
                for premise_id in premise_list:
                    config_target_premise_data[now_tem.cid].add(premise_id)

        # 目标种类数据
        config_target_type_index.setdefault(now_tem.type, list())
        config_target_type_index[now_tem.type].append(now_tem.cid)
    _rebuild_sorted_premises(
        config_target_premise_data, _config_target_premise_sorted
    )


def load_target_type() -> None:
    """载入目标类型配置"""
    now_data = config_data["Target_Type"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Target_Type()
        now_tem.__dict__ = tem_data
        config_target_type[now_tem.cid] = now_tem


def load_target_effect() -> None:
    """载入目标效果配置"""
    now_data = config_data["TargetEffect"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.TargetEffect()
        now_tem.__dict__ = tem_data
        config_target_effect[now_tem.cid] = now_tem
        config_target_effect_data.setdefault(now_tem.target_id, set())
        config_target_effect_data[now_tem.target_id].add(now_tem.effect_id)
        config_effect_target_data.setdefault(now_tem.effect_id, set())
        config_effect_target_data[now_tem.effect_id].add(now_tem.target_id)


def load_week_day() -> None:
    """载入星期描述文本配置数据"""
    now_data = config_data["WeekDay"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.WeekDay()
        now_tem.__dict__ = tem_data
        config_week_day[now_tem.cid] = now_tem


def load_event() -> None:
    """载入事件配置"""
    global character_event_data
    character_event_data = json_handle.load_json(character_event_path)
    now_data = character_event_data["Event"]
    # translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = game_type.Event()
        now_tem.__dict__ = tem_data
        config_event[now_tem.uid] = now_tem
        config_event_status_data.setdefault(now_tem.behavior_id, [])
        config_event_status_data[now_tem.behavior_id].append(now_tem.uid)
        config_event_status_data_by_chara_adv.setdefault(
            now_tem.behavior_id, {}
        )
        config_event_status_data_by_chara_adv[now_tem.behavior_id].setdefault(
            int(now_tem.adv_id), []
        )
        config_event_status_data_by_chara_adv[now_tem.behavior_id][
            int(now_tem.adv_id)
        ].append(now_tem.uid)


def load_sleep_level() -> None:
    """载入睡眠等级数据"""
    now_data = config_data["Sleep_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Sleep_Level()
        now_tem.__dict__ = tem_data
        config_sleep_level[now_tem.cid] = now_tem


def load_drunk_level() -> None:
    """载入醉酒等级数据"""
    now_data = config_data["Drunk_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Drunk_Level()
        now_tem.__dict__ = tem_data
        config_drunk_level[now_tem.cid] = now_tem


def load_alcohol_level() -> None:
    """载入酒精等级数据"""
    now_data = config_data["Alcohol_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Alcohol_Level()
        now_tem.__dict__ = tem_data
        config_alcohol_level[now_tem.cid] = now_tem


def load_hidden_level() -> None:
    """载入隐蔽等级数据"""
    now_data = config_data["Hidden_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Hidden_Level()
        now_tem.__dict__ = tem_data
        config_hidden_level[now_tem.cid] = now_tem


def load_food_quality() -> None:
    """载入食物质量数据"""
    now_data = config_data["Food_Quality"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Food_Quality()
        now_tem.__dict__ = tem_data
        config_food_quality[now_tem.cid] = now_tem


def load_cook_question() -> None:
    """载入烹饪问题库数据（按 食物id -> 烹饪阶段 -> 问题列表 建索引）"""
    global cook_question_data
    cook_question_data = load_optional_json(cook_question_path)
    # 若尚未生成任何题库csv，则该表不存在，直接返回
    if "Cook_Question" not in cook_question_data:
        return
    now_data = cook_question_data["Cook_Question"]
    translate_data(now_data)
    config_cook_question.clear()
    for tem_data in now_data["data"]:
        # food_id 为菜谱id，stage 为烹饪阶段（备料/烹饪/调味/装盘）
        food_id = tem_data["food_id"]
        stage = tem_data["stage"]
        config_cook_question.setdefault(food_id, {}).setdefault(
            stage, []
        ).append(tem_data)


def load_official_event() -> None:
    """载入公务事件数据（Plan 23，按 部门 与 (部门, 子桶键) 两级建索引）"""
    global official_event_data
    official_event_data = load_optional_json(official_event_path)
    # 若尚未生成事件表，则该表不存在，直接返回
    if "Official_Event" not in official_event_data:
        return
    now_data = official_event_data["Official_Event"]
    translate_data(now_data)
    config_official_event.clear()
    config_official_event_by_department.clear()
    config_official_event_by_sub_key.clear()
    for tem_data in now_data["data"]:
        # 直接存原始dict：CSV里空着的选项列在构建时已被删掉，用get()判断选项是否存在
        uid = tem_data["cid"]
        config_official_event[uid] = tem_data
        department = tem_data.get("department", 0)
        sub_key = tem_data.get("sub_key", 0)
        config_official_event_by_department.setdefault(department, []).append(
            uid
        )
        config_official_event_by_sub_key.setdefault(
            (department, sub_key), []
        ).append(uid)


def load_favorability_level() -> None:
    """载入好感度等级数据"""
    now_data = config_data["Favorability_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Favorability_Level()
        now_tem.__dict__ = tem_data
        config_favorability_level[now_tem.cid] = now_tem


def load_trust_level() -> None:
    """载入信赖等级数据"""
    now_data = config_data["Trust_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Trust_Level()
        now_tem.__dict__ = tem_data
        config_trust_level[now_tem.cid] = now_tem


def load_seasoning() -> None:
    """载入调味数据"""
    now_data = config_data["Seasoning"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Seasoning()
        now_tem.__dict__ = tem_data
        config_seasoning[now_tem.cid] = now_tem


def load_first_bonus() -> None:
    """载入初始奖励数据"""
    now_data = config_data["First_Bouns"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.First_Bouns()
        now_tem.__dict__ = tem_data
        config_first_bonus[now_tem.cid] = now_tem


def load_visitor_stay_attitude() -> None:
    """载入访客停留态度数据"""
    now_data = config_data["Visitor_Stay_Attitude"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Visitor_Stay_Attitude()
        now_tem.__dict__ = tem_data
        config_visitor_stay_attitude[now_tem.cid] = now_tem


def load_recruitment_strategy() -> None:
    """载入招募策略数据"""
    now_data = config_data["Recruitment_Strategy"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Recruitment_Strategy()
        now_tem.__dict__ = tem_data
        config_recruitment_strategy[now_tem.cid] = now_tem


def load_world_setting() -> None:
    """载入世界设定数据"""
    now_data = config_data["World_Setting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.World_Setting()
        now_tem.__dict__ = tem_data
        config_world_setting[now_tem.cid] = now_tem


def load_hypnosis_type() -> None:
    """载入催眠类型"""
    now_data = config_data["Hypnosis_Type"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Hypnosis_Type()
        now_tem.__dict__ = tem_data
        config_hypnosis_type[now_tem.cid] = now_tem


def load_hypnosis_sub_type() -> None:
    """载入催眠子类型"""
    now_data = config_data["Hypnosis_Sub_Type"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Hypnosis_Sub_Type()
        now_tem.__dict__ = tem_data
        config_hypnosis_sub_type[now_tem.cid] = now_tem
        config_hypnosis_sub_type_by_behaivor[now_tem.behavior_id] = now_tem.cid


def load_hypnosis_talent_of_npc() -> None:
    """载入催眠npc素质"""
    now_data = config_data["Hypnosis_Talent_Of_Npc"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Hypnosis_Talent_Of_Npc()
        now_tem.__dict__ = tem_data
        config_hypnosis_talent_of_npc[now_tem.cid] = now_tem


def load_hypnosis_talent_of_player() -> None:
    """载入催眠玩家素质"""
    now_data = config_data["Hypnosis_Talent_Of_Pl"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Hypnosis_Talent_Of_Pl()
        now_tem.__dict__ = tem_data
        config_hypnosis_talent_of_pl[now_tem.cid] = now_tem


def load_talent_of_arts() -> None:
    """载入源石技艺素质"""
    now_data = config_data["Talent_Of_Arts"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Talent_Of_Arts()
        now_tem.__dict__ = tem_data
        config_talent_of_arts[now_tem.cid] = now_tem


def load_roleplay() -> None:
    """载入角色扮演数据"""
    now_data = config_data["Roleplay"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Roleplay()
        now_tem.__dict__ = tem_data
        config_roleplay[now_tem.cid] = now_tem


def load_product_formula() -> None:
    """载入产品配方"""
    now_data = config_data["ProductFormula"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.ProductFormula()
        now_tem.__dict__ = tem_data
        config_productformula[now_tem.cid] = now_tem

        formula_text = now_tem.formula
        # 以&为分割判定是否有多个需求
        if "&" not in formula_text:
            need_list = []
            need_list.append(formula_text)
        else:
            need_list = formula_text.split("&")
        for need_text in need_list:
            need_type = int(need_text.split("|")[0])
            need_value = int(need_text.split("|")[1])
            config_productformula_data.setdefault(now_tem.cid, {})
            config_productformula_data[now_tem.cid][need_type] = need_value


def load_aromatherapy_recipes() -> None:
    """载入香薰疗愈"""
    now_data = config_data["Aromatherapy_Recipes"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Aromatherapy_Recipes()
        now_tem.__dict__ = tem_data
        config_aromatherapy_recipes[now_tem.cid] = now_tem

        formula_text = now_tem.formula
        # 以&为分割判定是否有多个需求
        if "&" not in formula_text:
            need_list = []
            need_list.append(formula_text)
        else:
            need_list = formula_text.split("&")
        for need_text in need_list:
            need_type = int(need_text.split("|")[0])
            need_value = int(need_text.split("|")[1])
            config_aromatherapy_recipes_data.setdefault(now_tem.cid, {})
            config_aromatherapy_recipes_data[now_tem.cid][
                need_type
            ] = need_value


def load_chara_setting() -> None:
    """载入角色设置"""
    now_data = config_data["CharaSetting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.CharaSetting()
        now_tem.__dict__ = tem_data
        config_chara_setting[now_tem.cid] = now_tem

        option_text = now_tem.option
        # 以|为分割判定是否有多个选项
        if "|" not in option_text:
            config_chara_setting_option[now_tem.cid] = []
            config_chara_setting_option[now_tem.cid].append(option_text)
        else:
            config_chara_setting_option[now_tem.cid] = option_text.split("|")


def load_system_setting() -> None:
    """载入系统设置"""
    now_data = config_data["System_Setting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.System_Setting()
        now_tem.__dict__ = tem_data
        option_text = now_tem.option
        option_type = now_tem.type
        # 基础设置
        if option_type == "base":
            config_system_setting[now_tem.cid] = now_tem
            # 以|为分割判定是否有多个选项
            if "|" not in option_text:
                config_system_setting_option[now_tem.cid] = []
                config_system_setting_option[now_tem.cid].append(option_text)
            else:
                config_system_setting_option[now_tem.cid] = option_text.split(
                    "|"
                )
        # 难度设置
        elif option_type == "difficulty":
            # 除以100取余为新的序号
            new_cid = now_tem.cid % 100
            config_difficulty_setting[new_cid] = now_tem
            if "|" not in option_text:
                config_difficulty_setting_option[new_cid] = []
                config_difficulty_setting_option[new_cid].append(option_text)
            else:
                config_difficulty_setting_option[new_cid] = option_text.split(
                    "|"
                )
        # 绘制设置
        elif option_type == "draw":
            new_cid = now_tem.cid % 100
            config_draw_setting[new_cid] = now_tem
            if "|" not in option_text:
                config_draw_setting_option[new_cid] = []
                config_draw_setting_option[new_cid].append(option_text)
            else:
                config_draw_setting_option[new_cid] = option_text.split("|")
        # 生殖方式设置（不在系统设置主列表中显示，由基础设置的生殖方式开关入口跳转到子面板修改，cid直接为生育方式编号）
        elif option_type == "birth":
            config_birth_type_setting[now_tem.cid] = now_tem
            if "|" not in option_text:
                config_birth_type_setting_option[now_tem.cid] = []
                config_birth_type_setting_option[now_tem.cid].append(
                    option_text
                )
            else:
                config_birth_type_setting_option[now_tem.cid] = (
                    option_text.split("|")
                )


def load_ai_chat_setting() -> None:
    """载入文本生成AI设置"""
    now_data = config_data["Ai_Chat_Setting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Ai_Chat_Setting()
        now_tem.__dict__ = tem_data
        config_ai_chat_setting[now_tem.cid] = now_tem

        option_text = now_tem.option
        # 以|为分割判定是否有多个选项
        if "|" not in option_text:
            config_ai_chat_setting_option[now_tem.cid] = []
            config_ai_chat_setting_option[now_tem.cid].append(option_text)
        else:
            config_ai_chat_setting_option[now_tem.cid] = option_text.split("|")


def load_ai_chat_send_data() -> None:
    """载入文本生成AI发送数据"""
    now_data = config_data["Ai_Chat_Send_Data"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Ai_Chat_Send_Data()
        now_tem.__dict__ = tem_data
        config_ai_chat_send_data[now_tem.cid] = now_tem


def load_physical_exam_setting() -> None:
    """载入体检设置"""
    now_data = config_data["Physical_Exam_Setting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Physical_Exam_Setting()
        now_tem.__dict__ = tem_data
        config_physical_exam_setting[now_tem.cid] = now_tem

        option_text = now_tem.option
        # 以|为分割判定是否有多个选项
        if "|" not in option_text:
            config_physical_exam_setting_option[now_tem.cid] = []
            config_physical_exam_setting_option[now_tem.cid].append(option_text)
        else:
            config_physical_exam_setting_option[now_tem.cid] = (
                option_text.split("|")
            )


def load_assistant_services() -> None:
    """载入助理服务"""
    now_data = config_data["AssistantServices"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.AssistantServices()
        now_tem.__dict__ = tem_data
        config_assistant_services[now_tem.cid] = now_tem

        option_text = now_tem.option
        require_text = now_tem.require
        config_assistant_services_option[now_tem.cid] = {}
        # 以|为分割判定是否有多个选项
        if "|" not in option_text:
            config_assistant_services_option[now_tem.cid][0] = [option_text]
        else:
            config_assistant_services_option[now_tem.cid][0] = (
                option_text.split("|")
            )
        # 以#为分割判定是否有多个需求
        if "#" not in require_text:
            config_assistant_services_option[now_tem.cid][1] = [require_text]
        else:
            config_assistant_services_option[now_tem.cid][1] = (
                require_text.split("#")
            )


def load_confinement_training_setting() -> None:
    """载入监禁调教设置"""
    now_data = config_data["Confinement_Training_Setting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Confinement_Training_Setting()
        now_tem.__dict__ = tem_data
        config_confinement_training_setting[now_tem.cid] = now_tem

        option_text = now_tem.option
        # 以|为分割判定是否有多个选项
        if "|" not in option_text:
            config_confinement_training_setting_option[now_tem.cid] = []
            config_confinement_training_setting_option[now_tem.cid].append(
                option_text
            )
        else:
            config_confinement_training_setting_option[now_tem.cid] = (
                option_text.split("|")
            )


def load_body_manage_requirement() -> None:
    """载入身体管理需求"""
    now_data = config_data["Body_Manage_Requirement"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Body_Manage_Requirement()
        now_tem.__dict__ = tem_data
        config_body_manage_requirement[now_tem.cid] = now_tem


def load_prts() -> None:
    """载入教程数据"""
    now_data = config_data["Prts"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Prts()
        now_tem.__dict__ = tem_data
        config_prts[now_tem.cid] = now_tem

        config_prts_data.setdefault(now_tem.fater_type, {})
        config_prts_data[now_tem.fater_type].setdefault(now_tem.son_type, {})
        if now_tem.qa == "q":
            config_prts_data[now_tem.fater_type][now_tem.son_type][0] = now_tem
        else:
            config_prts_data[now_tem.fater_type][now_tem.son_type][1] = now_tem


def load_new_round_inherit() -> None:
    """新周目继承"""
    now_data = config_data["New_Round_Inherit"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.New_Round_Inherit()
        now_tem.__dict__ = tem_data
        config_new_round_inherit[now_tem.cid] = now_tem
        # 按类型划分，再按等级划分
        config_new_round_inherit_type_data.setdefault(
            now_tem.inherit_type, dict()
        )
        config_new_round_inherit_type_data[now_tem.inherit_type][
            now_tem.inherit_lv
        ] = now_tem.cid


def load_commission() -> None:
    """载入委托数据"""
    now_data = config_data["Commission"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Commission()
        now_tem.__dict__ = tem_data
        config_commission[now_tem.cid] = now_tem
        # 按国家划分
        config_commission_id_by_country.setdefault(now_tem.country_id, [])
        config_commission_id_by_country[now_tem.country_id].append(now_tem.cid)


def load_vehicle() -> None:
    """载入载具数据"""
    now_data = config_data["Vehicle"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Vehicle()
        now_tem.__dict__ = tem_data
        config_vehicle[now_tem.cid] = now_tem


def load_reputation_level() -> None:
    """载入声望等级数据"""
    now_data = config_data["Reputation_Level"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Reputation_Level()
        now_tem.__dict__ = tem_data
        config_reputation_level[now_tem.cid] = now_tem


def load_bondage() -> None:
    """载入绳子捆绑数据"""
    now_data = config_data["Bondage"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Bondage()
        now_tem.__dict__ = tem_data
        config_bondage[now_tem.cid] = now_tem


def load_body_item() -> None:
    """载入身体道具数据"""
    now_data = config_data["Body_Item"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Body_Item()
        now_tem.__dict__ = tem_data
        config_body_item[now_tem.cid] = now_tem


def load_gift_items() -> None:
    """载入礼物数据"""
    now_data = config_data["Gift_Items"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Gift_Items()
        now_tem.__dict__ = tem_data
        config_gift_items[now_tem.cid] = now_tem


def load_equipment_condition() -> None:
    """载入装备情况数据"""
    now_data = config_data["Equipment_Condition"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Equipment_Condition()
        now_tem.__dict__ = tem_data
        config_equipment_condition[now_tem.cid] = now_tem


def load_equipment_damage_rate() -> None:
    """载入装备损坏概率数据"""
    now_data = config_data["Equipment_Damage_Rate"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Equipment_Damage_Rate()
        now_tem.__dict__ = tem_data
        config_equipment_damage_rate[now_tem.cid] = now_tem


def load_equipment_maintain_setting() -> None:
    """载入装备维护设置数据"""
    now_data = config_data["Equipment_Maintain_Setting"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Equipment_Maintain_Setting()
        now_tem.__dict__ = tem_data
        config_equipment_maintain_setting[now_tem.cid] = now_tem

        option_text = now_tem.option
        # 以|为分割判定是否有多个选项
        if "|" not in option_text:
            config_equipment_maintain_setting_option[now_tem.cid] = []
            config_equipment_maintain_setting_option[now_tem.cid].append(
                option_text
            )
        else:
            config_equipment_maintain_setting_option[now_tem.cid] = (
                option_text.split("|")
            )


def load_achievement() -> None:
    """载入成就数据"""
    now_data = config_data["Achievement"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Achievement()
        now_tem.__dict__ = tem_data
        config_achievement[now_tem.cid] = now_tem
        # 如果该成就有关联id，则
        if now_tem.pre_id != 0:
            config_achievement_id_relation[now_tem.pre_id] = now_tem.cid


def load_supply_strategy() -> None:
    """载入供电策略数据"""
    now_data = config_data["Supply_Strategy"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Supply_Strategy()
        now_tem.__dict__ = tem_data
        config_supply_strategy[now_tem.cid] = now_tem


def load_power_generation() -> None:
    """载入发电数据

    数据来源: Power_Generation.csv → json 构建后 config_data["Power_Generation"]\n
    构建:
        config_power_generation[cid] = 对象
        config_power_generation_level_index[category][level] = cid
    """
    now_data = config_data["Power_Generation"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Power_Generation()
        now_tem.__dict__ = tem_data
        config_power_generation[now_tem.cid] = now_tem
        # 建立类别->等级索引
        if now_tem.category not in config_power_generation_level_index:
            config_power_generation_level_index[now_tem.category] = {}
        # 若已有同等级则后写覆盖(以最新为准)
        config_power_generation_level_index[now_tem.category][
            now_tem.level
        ] = now_tem.cid


def load_power_storage() -> None:
    """载入蓄电数据

    数据来源: Power_Storage.csv → json 构建后 config_data["Power_Storage"]\n
    构建:
        config_power_storage[cid] = 对象
        config_power_storage_level_index[category][level] = cid
    """
    now_data = config_data["Power_Storage"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Power_Storage()
        now_tem.__dict__ = tem_data
        config_power_storage[now_tem.cid] = now_tem
        if now_tem.category not in config_power_storage_level_index:
            config_power_storage_level_index[now_tem.category] = {}
        config_power_storage_level_index[now_tem.category][
            now_tem.level
        ] = now_tem.cid


def load_semen_shoot_amount() -> None:
    """载入射精量数据"""
    now_data = config_data["Semen_Shoot_Amount"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Semen_Shoot_Amount()
        now_tem.__dict__ = tem_data
        config_semen_shoot_amount[now_tem.cid] = now_tem


def load_abiity_lv_adjust() -> None:
    """载入能力等级调整数据"""
    now_data = config_data["Ability_Lv_Adjust"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Ability_Lv_Adjust()
        now_tem.__dict__ = tem_data
        config_ability_lv_adjust[now_tem.cid] = now_tem


def load_sex_position() -> None:
    """载入性交姿势数据"""
    now_data = config_data["Sex_Position"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.Sex_Position()
        now_tem.__dict__ = tem_data
        config_sex_position_data[now_tem.cid] = now_tem


def load_instruct_config() -> None:
    """载入指令完整配置数据"""
    if "InstructConfig" not in config_data:
        return
    now_data = config_data["InstructConfig"]
    translate_data(now_data)
    for tem_data in now_data["data"]:
        now_tem = config_def.InstructConfig()
        now_tem.__dict__ = tem_data
        config_instruct[now_tem.cid] = now_tem
        config_instruct_by_id[now_tem.instruct_id] = now_tem.cid


Loader = Callable[[], None]
""" 一张配置表的载入函数 """
LOADERS: tuple[Loader, ...] = (
    load_ability_type,
    load_ability_type_data,
    load_ability_up_data,
    load_bar_data,
    load_behavior_effect_data,
    load_book_data,
    load_book_type,
    load_book_excerpt,
    load_board_game,
    load_character_state_data,
    load_character_state_type_data,
    load_character_state_level,
    load_pleasure_relations,
    load_clothing_tem,
    load_clothing_type,
    load_clothing_use_type,
    load_work_type,
    load_entertainment,
    load_reproduction_period,
    load_body_part,
    load_collection_bonus_data,
    load_facility,
    load_facility_effect,
    load_facility_open,
    load_resouce,
    load_experience,
    load_experience_relations,
    load_experience_types,
    load_first_record_special,
    load_font_data,
    load_instruct_type,
    load_instruct_sex_type,
    load_medical_body_system,
    load_medical_severity,
    load_medical_complication,
    load_medical_hospital_level,
    load_instruct_judge_data,
    load_item,
    load_juel,
    load_moon,
    load_move_menu_type,
    load_organ_data,
    load_profession,
    load_race,
    load_birthplace,
    load_nation,
    load_diplomatic_policy,
    load_restaurant,
    load_city,
    load_recipes,
    load_season,
    load_sex_tem,
    load_jj_tem,
    load_tip,
    load_tip_chara,
    load_solar_period,
    load_behavior,
    load_sun_time,
    load_talk,
    load_talk_common,
    load_talent_type,
    load_talent_type_data,
    load_talent_gain_data,
    load_mark_up_data,
    load_mark_down_data,
    load_target,
    load_target_type,
    load_target_effect,
    load_week_day,
    load_event,
    load_sleep_level,
    load_drunk_level,
    load_alcohol_level,
    load_hidden_level,
    load_food_quality,
    load_cook_question,
    load_official_event,
    load_favorability_level,
    load_trust_level,
    load_seasoning,
    load_product_formula,
    load_aromatherapy_recipes,
    load_prts,
    load_first_bonus,
    load_chara_setting,
    load_system_setting,
    load_ai_chat_setting,
    load_ai_chat_send_data,
    load_physical_exam_setting,
    load_assistant_services,
    load_confinement_training_setting,
    load_body_manage_requirement,
    load_visitor_stay_attitude,
    load_recruitment_strategy,
    load_world_setting,
    load_hypnosis_type,
    load_hypnosis_sub_type,
    load_hypnosis_talent_of_npc,
    load_hypnosis_talent_of_player,
    load_talent_of_arts,
    load_roleplay,
    load_new_round_inherit,
    load_commission,
    load_vehicle,
    load_reputation_level,
    load_bondage,
    load_body_item,
    load_gift_items,
    load_equipment_condition,
    load_equipment_damage_rate,
    load_equipment_maintain_setting,
    load_achievement,
    load_supply_strategy,
    load_power_generation,
    load_power_storage,
    load_semen_shoot_amount,
    load_abiity_lv_adjust,
    load_sex_position,
    load_instruct_config,
)
""" init 依次运行的配置表载入函数；load_medical_complication 依赖先运行 load_medical_body_system """


def init(tables: Collection[Loader] | None = None) -> None:
    """初始化游戏配置数据：读入 data.json 等小文件，再按 LOADERS 的顺序运行载入函数；
    tables 给出时只运行其中的载入函数，不选口上与事件的载入函数就不读口上与事件的 json"""
    unknown = set(tables or ()) - set(LOADERS)
    if unknown:
        raise ValueError(f"不是 LOADERS 里的载入函数: {unknown}")
    load_data_json()
    translate_ui_text()
    for loader in LOADERS:
        if tables is None or loader in tables:
            loader()
    print("游戏配置数据初始化完成")
