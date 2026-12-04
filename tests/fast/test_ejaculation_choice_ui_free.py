"""
射精目标与部位选择无界面子进程测试
==================================
EjaculationUiFreeTest 在无界面子进程中验证自动射精、未登记报错与界面模块隔离。
"""

from Script.Config import game_config
from tests.fast.base import FastTestCase

CHILD_RUN = """
from Script.Config import map_config, normal_config
from Script.Kernel import core
from Script.Modules.domains import h_state, identity
from Script.Modules.gameplay_resolution import ejaculation_service as service
from Script.Modules.gameplay_resolution import working
from tests import chara_abilities, chara_data, kernel_data
from tests.chara_activity import aim, place
from tests.world import DEFAULT_SCENE, start_time

map_config.init_map_data(edges=False)
kernel_data.reset_clock(start_time(), {})
for cid in (0, 1):
    kernel_data.put(identity.put, identity.Identity(cid, name=f"c{cid}", sex=1))
    chara_abilities.zero_tables(cid)
    chara_data.seed(cid, {})
    place(cid, DEFAULT_SCENE)
aim(0, 1)
core.reset_state(kernel_data.reprojected(core.state()))
shots = []
service.ejaculation_flow = lambda *args, **kwargs: (shots.append([*args]), ())[1]
service.instuct_judege.calculation_instuct_judege = lambda *args, **kwargs: [1]
normal_config.system_setting.base_setting[3] = 0
with working.based_on(core.state()):
    h_state.set(1, insert_position=8)
    service.resolve_ejaculation()
    payload["positions"] = [h_state.get(0, "insert_position"), h_state.get(1, "insert_position")]
    normal_config.system_setting.base_setting[3] = 1
    try:
        service.resolve_ejaculation()
    except RuntimeError as error:
        payload["unasked"] = str(error)
payload["shots"] = shots
"""
""" 在无界面子进程中验证自动射精、手动模式未登记报错与模块隔离的脚本源码。 """


CHILD_TABLES = {
    game_config.load_ability_type_data,
    game_config.load_character_state_data,
    game_config.load_clothing_type,
    game_config.load_body_part,
    game_config.load_experience,
    game_config.load_juel,
    game_config.load_talent_type_data,
    game_config.load_body_manage_requirement,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class EjaculationUiFreeTest(FastTestCase):
    """无界面子进程中 ejaculation_service.resolve_ejaculation 的执行与模块隔离测试。"""

    def test_resolve_without_ui(self) -> None:
        """验证无界面子进程可直接完成自动射精，手动模式未登记时报错且不加载界面模块。"""
        from tests.ui_free_subprocess import run_ui_free

        child = run_ui_free(CHILD_RUN, boot=CHILD_TABLES)
        self.assertEqual(child.payload["shots"], [[8, 0]])
        self.assertEqual(child.payload["positions"], [8, 8])
        self.assertEqual(
            child.payload["unasked"], "no choice handler for ejaculation_part"
        )
        self.assertEqual((child.attempted, child.loaded), ([], []))
