"""
调试面板服务无界面子进程测试
============================
验证口上测试、全局与玩家调试修改、角色调试查看与修改四个服务在拦截 Script.UI 与 Script.Settle 的子进程中独立运行。
"""

from Script.Config import game_config
from Script.Core import num
from Script.Modules.gameplay_resolution import debug_chara_edit as edit_svc
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import ChildRun, run_ui_free

UI_FREE_RUN = """
import contextlib, io, json, os, shutil, tempfile
from types import MappingProxyType, SimpleNamespace
from Script.Config import game_config, map_config
from Script.Design import attr_calculation, game_time
from Script.Kernel import core
from Script.Modules.domains import abilities, activity, identity, needs
from Script.Modules.domains import relations, roster, status, wardrobe
from Script.Modules.domains import warehouse
from Script.Core import num
from Script.Modules.gameplay_resolution import debug_chara_edit as edit_svc
from Script.Modules.gameplay_resolution import debug_chara_view as view_svc
from Script.Modules.gameplay_resolution import debug_world_service as world
from Script.Modules.gameplay_resolution import talk_test_service as talk_test
from Script.Modules.gameplay_resolution import actions
from plugins import working_buffer as working
from Script.Modules.save_load import kernel_state, settings
with contextlib.redirect_stdout(io.StringIO()):
    map_config.init_map_data(edges=False)
scratch = tempfile.mkdtemp()
settings.path = os.path.join(scratch, "settings.json")
talk_row = dict(cid="t1", behavior_id="b", adv_id=0, premise="high_1", context="c", version=1)
game_config.character_talk_path = os.path.join(scratch, "talk.json")
with open(game_config.character_talk_path, "w", encoding="utf-8") as file:
    json.dump({"Talk": {"data": [talk_row]}}, file)
game_config.load_talk()
added = []
first = kernel_state.first_clock()
marks = {actions.TICKED: first, actions.SETTLED_DAY: game_time.day(first)}
state = core.GameState(first, MappingProxyType({}), MappingProxyType(marks))
core.reset_state(state)
world.edit_global(0, [0, 1], 3, added.append)
payload["month"] = game_time.now().month
with working.based_on(core.state()):
    warehouse.start({})
    for cid in (0, 1):
        identity.put(identity.Identity(cid, name=f"c{cid}", adv=cid, sex=cid))
        abilities.talent(cid).replace(attr_calculation.get_talent_zero({}))
        abilities.ability(cid).replace(attr_calculation.get_ability_zero({}))
        abilities.experience(cid).replace(
            attr_calculation.get_experience_zero({})
        )
        abilities.juel(cid).replace(attr_calculation.get_juel_zero({}))
        wardrobe.put(cid, attr_calculation.get_cloth_zero())
        relations.favorability.set(cid, {0: 0})
        status.replace(cid, attr_calculation.get_status_zero({}))
    roster.add(1)
    activity.set_target(0, 1)
    behavior_id = next(
        b
        for b, data in game_config.config_behavior.items()
        if "二段结算" not in data.tag
    )
    for talk_id, premises in (
        (7, {"sys_1", "sys_4", "CVP_A1_F_E_0"}),
        (8, {"sys_1", "sys_3"}),
    ):
        key = f"chara_0001_c1{talk_id}"
        game_config.config_talk[key] = SimpleNamespace(
            behavior_id=behavior_id, context="{Name}对{TargetName}说你好"
        )
        game_config.config_talk_premise_data[key] = premises
    payload["talks"] = [talk_test.test_single_talk(1, t) for t in (7, 8)]
    payload["missing"] = talk_test.test_single_talk(1, 999999)
    text = [world.global_info(k) for k in world.GLOBAL_KINDS]
    text += world.global_lines() + world.player_lines()
    entries = {1: [1, 1], 7: "0,1", 8: "0,2"}
    for key in set(world.GLOBAL_KINDS) - {0}:
        world.edit_global(key, entries.get(key), 3, added.append)
    for key in world.PLAYER_KINDS:
        text.append(world.edit_player(key, 1))
    text.append(view_svc.header(1))
    for key, (kind, lines) in view_svc.SCREENS.items():
        if key != 4:
            text += lines(1)
            continue
        try:
            lines(1)
        except TypeError as error:
            payload["screen4"] = str(error)
    inputs = {12: 3, 13: 1, 17: [2, 3], 18: 5, 19: [0, 2], 20: [2, 1]}
    inputs[21] = [5, 1]
    payload["edits"] = [
        edit_svc.edit(key, 1, inputs.get(key, 0), 2) for key in edit_svc.EDITS
    ]
    payload["stored"] = [needs.of(1)["hit"], abilities.ability(1)[0]]
    payload["ids"] = talk_test.parse_talk_id_list("1,3-2")
    text += talk_test.summary_lines([1], [2], True)
    payload["totals"] = list(talk_test.reload_talk())
    home = os.getcwd()
    os.makedirs(os.path.join(scratch, "data", "talk", "x"))
    rows = ["cid,adv_id,context", "编号,角色,文本", "str,int,str", "0,0,1"]
    rows += ["skip,skip,skip", "b,0,公共", "c,2,别人"]
    csv_path = os.path.join(scratch, "data", "talk", "x", "t_x_3.csv")
    with open(csv_path, "w", encoding="utf-8") as file:
        file.write("\\n".join(rows) + "\\n")
    os.chdir(scratch)
    try:
        talk_test.build_chara_talk(0)
        built_path = os.path.join("data", "Character_Talk.json")
        with open(built_path, encoding="utf-8") as file:
            payload["built"] = json.load(file)
    finally:
        os.chdir(home)
shutil.rmtree(scratch)
payload["added"] = added
payload["text"] = text
"""
""" 在无界面受限子进程中执行四个服务入口的脚本片段；子进程不载入口上，口上文件换成临时目录里只有一条口上的 json，重载口上读的也是它。 """


CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_entertainment,
    game_config.load_reproduction_period,
    game_config.load_body_part,
    game_config.load_facility,
    game_config.load_facility_effect,
    game_config.load_facility_open,
    game_config.load_resouce,
    game_config.load_experience,
    game_config.load_item,
    game_config.load_juel,
    game_config.load_behavior,
    game_config.load_talent_type_data,
    game_config.load_event,
    game_config.load_assistant_services,
    game_config.load_body_item,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖，口上除外，片段自带合成口上 """


class UiFreeRunTest(FastTestCase):
    """验证四个服务在拦截界面与结算导入的独立子进程中可运行。"""

    child: ChildRun
    out: dict

    @classmethod
    def setUpClass(cls) -> None:
        """启动一次受限子进程并保存数据，失败则测试类带其输出报错。"""
        cls.child = run_ui_free(UI_FREE_RUN, boot=CHILD_TABLES)
        cls.out = cls.child.payload

    def test_no_ui_or_settle_loaded(self) -> None:
        """断言子进程未加载也未尝试导入任何被拦截模块。"""
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))

    def test_results(self) -> None:
        """断言时钟、名册回调、解析、编辑回读、总数、文本与重建JSON。"""
        out = self.out
        self.assertEqual((out["added"], out["month"]), ([1], 3))
        self.assertEqual(out["ids"], [1, 2, 3])
        self.assertEqual(out["edits"], [True] * len(edit_svc.EDITS))
        self.assertEqual(out["stored"], [num.from_int(2), 2])
        self.assertGreater(out["totals"][0], 0)
        self.assertEqual(out["totals"][0], out["totals"][1])
        for line in (
            "[0001]：c1\n\n",
            "\n已招募过\n",
            "[003]:龙门币：0",
            "\n汇总：共测试 2 条，通过 1 条，未通过 1 条",
        ):
            self.assertIn(line, out["text"])
        self.assertEqual(
            out["built"]["Talk"]["data"],
            [{"cid": "x_t_x_3b", "adv_id": 0, "context": "公共", "version": 1}],
        )

    def test_talk_reports(self) -> None:
        """断言子进程通过/失败注入口上的渲染、前提、结果及缺失提示。"""
        (met, met_ok), (unmet, unmet_ok) = self.out["talks"]
        self.assertEqual((met_ok, unmet_ok), (True, False))
        for line in (
            "口上输出文本：\n  c1对c0说你好\n",
            "  sys_1：满足(√)\n",
            "  sys_4：满足(√)\n",
            "  CVP_A1_F_E_0：满足(√)\n",
            "测试通过，该口上可以触发",
        ):
            self.assertIn(line, met)
        for line in ("  sys_3：不满足(X)\n", "测试未通过，该口上无法触发"):
            self.assertIn(line, unmet)
        self.assertEqual(
            self.out["missing"],
            ["\n未找到该口上（id=999999），请确认是否输入正确\n", False],
        )

    def test_screen_004_error(self) -> None:
        """断言子进程子页004抛已知TypeError消息，其余出错则整类报错。"""
        self.assertEqual(
            self.out.get("screen4"),
            "not all arguments converted during string formatting",
        )
