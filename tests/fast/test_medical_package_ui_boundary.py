"""
医疗系统包界面面板导入边界测试
==============================
验证导入医疗系统包及后端子模块时不载入两个医疗界面面板，并核对通配导入绑定的后端子模块名。
包内源码的面板导入由静态层的 tests/static/test_medical_package_panel_imports.py 检查。
"""

from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import ChildRun, run_ui_free

BLOCKED_RUN = """
import Script.System.Medical_System
from Script.System.Medical_System import medical_constant, medical_service
names = {}
exec("from Script.System.Medical_System import *", names)
payload["star"] = sorted(name for name in names if name != "__builtins__")
"""
"""子进程测试脚本，在拦截两个医疗界面面板导入的子进程中执行包导入与通配导入，并记下通配导入绑定的名称。"""
PANELS = frozenset(
    {
        "Script.UI.Panel.medical_department_panel",
        "Script.UI.Panel.medical_player_diagnose_panel",
    }
)
"""子进程拦截的两个医疗界面面板模块。"""
BACKEND = [
    "clinic_doctor_service",
    "clinic_patient_management",
    "hospital_doctor_service",
    "hospital_patient_management",
    "log_system",
    "medical_constant",
    "medical_core",
    "medical_player_diagnose_function",
    "medical_service",
]
"""对医疗系统包执行通配导入时预期绑定的九个后端子模块名称列表（按字典序排列）。"""


class PackageImportTest(FastTestCase):
    """验证在子进程中导入医疗系统包不载入两个医疗界面面板，且通配导入绑定名称与 BACKEND 一致。"""

    child: ChildRun
    """setUpClass 运行 BLOCKED_RUN 子进程后保存的运行结果。"""

    @classmethod
    def setUpClass(cls) -> None:
        """运行一次 BLOCKED_RUN 子进程并将结果存至 cls.child；导入医疗系统包不读配置，子进程不载入配置。"""
        super().setUpClass()
        cls.child = run_ui_free(BLOCKED_RUN, blocked=PANELS)

    def test_package_import_skips_panels(self) -> None:
        """验证导入医疗系统包及后端子模块后，子进程既未载入也未尝试导入两个医疗界面面板模块。"""
        self.assertEqual((self.child.loaded, self.child.attempted), ([], []))

    def test_star_import_binds_backend(self) -> None:
        """验证对医疗系统包执行通配导入后，绑定名称列表与 BACKEND 完全一致。"""
        self.assertEqual(self.child.payload["star"], BACKEND)
