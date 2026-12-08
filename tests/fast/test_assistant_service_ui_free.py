"""
助理服务无界面子进程测试
========================
验证默认配置与 en_US 语言并开启文本 AI 两种配置下，助理服务五个公开函数在拦截 Script.UI 与 Script.Settle 的子进程中独立运行。
"""

from Script.Config import game_config
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

SETTINGS = {
    "default": "",
    "en_US_ai_on": """
from Script.Config import normal_config
read_config = normal_config.init_normal_config
def read_config_en_us():
    read_config()
    normal_config.config_normal.language = "en_US"
normal_config.init_normal_config = read_config_en_us
""",
}
""" 无界面子进程启动前的配置前置片段映射，键为配置名，值为在 boot_backend 之前改写配置读取的代码。 """
SERVICE_RUN = """
from tests.ui_free_subprocess import boot_backend
boot_backend(TABLES)
from Script.Config import map_config, normal_config
if normal_config.config_normal.language != "zh_CN":
    normal_config.ai_setting.ai_chat_setting = {key: 1 for key in range(1, 11)}
    normal_config.ai_setting.ai_chat_translator_setting = 2
from Script.Core import get_text
language, get_text.now_language = get_text.now_language, "zh_CN"
map_config.init_map_data(edges=False)
get_text.now_language = language
from Script.Design import attr_calculation, map_handle
from Script.Kernel import core
from Script.Modules.domains import activity, chara_life, flags, identity, modes
from Script.Modules.domains import relations, roster
from Script.Modules.gameplay_resolution import assistant_service as svc
from plugins import working_buffer as working
from Script.Modules.save_load import reset
from tests import chara_abilities
from tests.chara_activity import aim
payload["setting"] = [get_text.now_language, normal_config.ai_setting.ai_chat_translator_setting]
payload["repair"] = svc.repair_follow_flag in reset._repairs
home = map_handle.get_map_system_path_str_for_list(["宿舍", "1区", "103"])
room = map_handle.get_map_system_path_str_for_list(svc.COHABIT_ROOM)
with working.based_on(core.state()):
    for cid in (0, 1, 2, 3, 4):
        identity.put(identity.Identity(cid, name=str(cid), sex=1))
        relations.assistant_services.set(cid, attr_calculation.get_assistant_services_zero())
        relations.favorability.set(cid, {0: 0})
        chara_abilities.zero_tables(cid)
        if cid:
            roster.add(cid)
    chara_life.dormitory.set(1, home)
    chara_abilities.talent(4)[101] = 1
    aim(4, 4)
    payload["candidates"] = svc.get_assistant_candidates()
    svc.assistant_replace(1)
    payload["appointed"] = relations.assistant_character_id(0)
    svc.cycle_service(3)
    payload["rejected"] = relations.assistant_services(1)[3]
    modes.set_debug(True)
    svc.cycle_service(3)
    payload["debug"] = relations.assistant_services(1)[3]
    modes.set_debug(False)
    relations.favorability.set(1, {0: 10})
    relations.trust.set(1, 300)
    for cid in (2, 4, 5, 6, 7, 8, 10):
        svc.cycle_service(cid)
    payload["levels"] = [relations.assistant_services(1)[c] for c in (2, 4, 7, 10)]
    payload["cohabit"] = [chara_life.dormitory(1) == room, chara_life.permanent_dormitory(1) == home]
    payload["food"] = [activity.second_behavior(1, f"assistant_send_food_{i}") for i in range(4)]
    svc.assistant_replace(4)
    payload["refused"] = relations.assistant_character_id(0)
    svc.assistant_replace(2)
    payload["replaced"] = [relations.assistant_character_id(0), chara_life.dormitory(1) == home]
    svc.assistant_replace(2)
    payload["dismissed"] = relations.assistant_character_id(0)
    svc.select_random_assistant()
    payload["lottery"] = relations.assistant_character_id(0) in (1, 2, 3)
    flags.set(3, is_follow=7)
    svc.repair_follow_flag()
    payload["repaired"] = flags.get(3, "is_follow")
"""
"""
在无界面子进程中载入 TABLES 列出的配置表后初始化角色 0 至 4，依次执行助理服务五个公开函数并将结果写入 payload 的代码片段。
地图按 zh_CN 读入 data 下已有的地图预处理文件：按 en_US 载入会重建地图并改写这些文件。
"""
CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_assistant_services,
    game_config.load_behavior,
    game_config.load_behavior_effect_data,
    game_config.load_experience,
    game_config.load_facility,
    game_config.load_facility_effect,
    game_config.load_facility_open,
    game_config.load_font_data,
    game_config.load_juel,
    game_config.load_talent_type_data,
}
""" 子进程载入的配置表：两种配置下片段读到的表。配置前置片段须在载入前运行，片段因此按名字表 TABLES 自己载入 """


EXPECTED = {
    "repair": True,
    "candidates": [1, 2, 3],
    "appointed": 1,
    "rejected": 0,
    "debug": 1,
    "levels": [False, 1, 1, 1],
    "cohabit": [True, True],
    "food": [0, 1, 0, 0],
    "refused": 1,
    "replaced": [2, True],
    "dismissed": 0,
    "lottery": True,
    "repaired": 0,
}
""" 两种配置下 SERVICE_RUN 都应记下的结果（不含 setting） """


class UiFreeRunTest(FastTestCase):
    """助理服务在屏蔽界面与结算模块的子进程中运行的边界测试；每种配置一个子进程、一个测试。"""

    def assert_runs(self, name: str, setting: list[object]) -> None:
        """
        以 SETTINGS[name] 为配置前置片段运行 SERVICE_RUN，验证语言与文本 AI 设置、结果等于 EXPECTED，且未加载也未尝试导入任何受拦截模块。
        Keyword arguments:
        name -- str，SETTINGS 中的配置名
        setting -- list[object]，子进程应记下的 [当前语言, 文本 AI 翻译设置]
        """
        tables = sorted(table.__name__ for table in CHILD_TABLES)
        run = run_ui_free(f"TABLES = {tables!r}\n{SETTINGS[name]}{SERVICE_RUN}")
        self.assertEqual(run.payload.pop("setting"), setting)
        self.assertEqual(run.payload, EXPECTED)
        self.assertEqual((run.loaded, run.attempted), ([], []))

    def test_service_runs_without_ui_or_settle(self) -> None:
        """验证默认配置下 SERVICE_RUN 在子进程中产出预期结果且无受拦截导入。"""
        self.assert_runs("default", ["zh_CN", 0])

    def test_service_runs_in_english_with_text_ai(self) -> None:
        """验证 en_US 语言并开启文本 AI 时 SERVICE_RUN 产出与默认配置相同的结果且无受拦截导入。"""
        self.assert_runs("en_US_ai_on", ["en_US", 2])
