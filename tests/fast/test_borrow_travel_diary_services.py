"""
借还书、航程出发与日记取用后端命令测试
======================================
- BorrowTest：校验 toggle_borrow 的三本上限、还书更新历史与满额还后再借。
- TravelTest：校验 plan_trip 航程计算与 depart 扣燃料、抵达及未知国家处理。
- DiaryTest：校验 history.take_daily 写入后清空记录，异常时保留记录。
- UiFreeTest：在拦截默认界面与结算模块的子进程中运行各命令，校验无受禁导入。
"""

import datetime

from Script.Config import game_config
from Script.Design import game_time
from Script.Kernel import core
from Script.Modules.domains import chara_life, history, library, location
from Script.Modules.domains import modes, warehouse
from Script.Modules.gameplay_resolution import library_service
from Script.Modules.gameplay_resolution import navigation_service
from plugins import working_buffer as working
from tests.fast.base import FastTestCase
from tests.ui_free_subprocess import run_ui_free

FUEL = 15
""" 测试使用的燃料资源编号（15）。 """
AEGIR = 1
""" 测试使用的目标国家编号（1，对应阿戈尔）。 """
SCENARIO = """
from Script.Config import game_config
from Script.Kernel import core
from Script.Modules.domains import chara_life, history, identity, library
from Script.Modules.domains import location, warehouse
from Script.Modules.gameplay_resolution import library_service as lib
from Script.Modules.gameplay_resolution import navigation_service as nav
from plugins import working_buffer as working
from Script.Modules.save_load import kernel_state
core.reset_state(core.GameState(kernel_state.first_clock(), {}, {}))
with working.based_on(core.state()):
    identity.put(identity.Identity(0, name="n0", sex=1))
    book = next(iter(game_config.config_book))
    payload["borrow"] = [lib.toggle_borrow(0, book).name for _ in range(2)]
    payload["holder"] = library.holders()[book]
    warehouse.set_all({15: 5000})
    trip = nav.plan_trip(1)
    nav.depart(game_config.config_birthplace[1].name, trip)
    payload["trip"] = [trip.fuel, trip.days, trip.stock, trip.allowed]
    payload["moving"] = location.move() is not None
    payload["fuel"] = warehouse.amount(15)
    history.add_daily("a")
    seen = []
    history.take_daily(seen.append)
    payload["diary"] = [seen, history.daily()]
"""
""" 供无界面子进程执行的测试代码片段，依次调用借还书、航程出发与日记取用命令。 """


class BorrowTest(FastTestCase):
    """library_service.toggle_borrow 借还书规则测试。"""

    def setUp(self) -> None:
        """准备角色 0、工作缓冲区以及配置中的前四本书籍编号。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        self.books = list(game_config.config_book)[:4]

    def test_borrows_up_to_three_books(self) -> None:
        """
        断言角色连续借三本书均返回 BORROWED，第四本返回 FULL 且不改变状态。
        校验已借集合、借阅表持有人，以及历史记录的借出时间与初始阅读次数 0。
        """
        first, second, third, fourth = self.books
        for book in (first, second, third):
            self.assertIs(
                library_service.toggle_borrow(0, book),
                library_service.Borrow.BORROWED,
            )
        self.assertIs(
            library_service.toggle_borrow(0, fourth),
            library_service.Borrow.FULL,
        )
        self.assertEqual(
            chara_life.borrow_book_id_set(0), {first, second, third}
        )
        holders = library.holders()
        self.assertEqual([holders[b] for b in self.books], [0, 0, 0, -1])
        records = chara_life.borrow_book_history(0)
        self.assertEqual(
            [(r["book_id"], r["return_time"]) for r in records],
            [(first, None), (second, None), (third, None)],
        )
        self.assertEqual(records[0]["borrow_time"], game_time.now())
        self.assertEqual(records[0]["total_read_count"], 0)

    def test_returns_a_held_book(self) -> None:
        """
        断言归还已借书籍返回 RETURNED，清空已借集合并将持有人设为 library.FREE。
        校验还书记录写入当前时间，且阅读进度 65 对应的阅读次数为 2。
        """
        book = self.books[0]
        library_service.toggle_borrow(0, book)
        chara_life.read_book_progress.set(0, {book: 65})
        self.assertIs(
            library_service.toggle_borrow(0, book),
            library_service.Borrow.RETURNED,
        )
        self.assertEqual(chara_life.borrow_book_id_set(0), set())
        self.assertEqual(library.holders()[book], library.FREE)
        (record,) = chara_life.borrow_book_history(0)
        self.assertEqual(record["return_time"], game_time.now())
        self.assertEqual(record["total_read_count"], 2)

    def test_return_frees_a_slot_when_full(self) -> None:
        """
        断言借满三本后归还一本返回 RETURNED，再借第四本返回 BORROWED。
        校验已借集合包含剩余两本与新借入的第四本。
        """
        first, second, third, fourth = self.books
        for book in (first, second, third):
            library_service.toggle_borrow(0, book)
        self.assertIs(
            library_service.toggle_borrow(0, second),
            library_service.Borrow.RETURNED,
        )
        self.assertIs(
            library_service.toggle_borrow(0, fourth),
            library_service.Borrow.BORROWED,
        )
        self.assertEqual(
            chara_life.borrow_book_id_set(0), {first, third, fourth}
        )


class TravelTest(FastTestCase):
    """navigation_service.plan_trip 与 depart 航程与出发规则测试。"""

    def setUp(self) -> None:
        """准备角色 0、工作缓冲区以及编号为 AEGIR 的目标国家名称。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        self.aegir = game_config.config_birthplace[AEGIR].name

    def test_trip_cost_and_fuel_check(self) -> None:
        """
        断言距离 2 与 3 的燃料消耗、天数及燃料是否足够的判定结果。
        校验调试模式开启时，燃料不足的航程也返回 allowed 为 True。
        """
        warehouse.set_all({FUEL: 2500})
        self.assertEqual(
            navigation_service.plan_trip(2),
            navigation_service.Trip(
                fuel=2000, days=13, stock=2500, allowed=True
            ),
        )
        short = navigation_service.plan_trip(3)
        self.assertEqual((short.fuel, short.days), (3000, 16))
        self.assertFalse(short.allowed)
        modes.set_debug(True)
        self.assertTrue(navigation_service.plan_trip(3).allowed)

    def test_depart_spends_fuel_and_sets_arrival(self) -> None:
        """
        断言正常模式出发后，抵达时刻为 13 天后且目标为 AEGIR。
        校验仓库燃料由 2500 扣除 2000 后剩余 500。
        """
        warehouse.set_all({FUEL: 2500})
        trip = navigation_service.plan_trip(2)
        navigation_service.depart(self.aegir, trip)
        arrive = game_time.now() + datetime.timedelta(days=13)
        self.assertEqual(location.move(), (AEGIR, arrive))
        self.assertEqual(warehouse.amount(FUEL), 500)

    def test_debug_departure_arrives_now(self) -> None:
        """
        断言调试模式出发后，抵达时刻为当前时间且目标为 AEGIR。
        校验调试模式下燃料同样按航程扣除，存量由 100 变为 -900。
        """
        warehouse.set_all({FUEL: 100})
        modes.set_debug(True)
        trip = navigation_service.plan_trip(1)
        navigation_service.depart(self.aegir, trip)
        self.assertEqual(location.move(), (AEGIR, game_time.now()))
        self.assertEqual(warehouse.amount(FUEL), -900)

    def test_unknown_destination_changes_nothing(self) -> None:
        """断言目标国家名不在配置中时，depart 不设置移动状态且不扣除燃料。"""
        warehouse.set_all({FUEL: 2500})
        navigation_service.depart(
            "不存在的国家", navigation_service.plan_trip(1)
        )
        self.assertIsNone(location.move())
        self.assertEqual(warehouse.amount(FUEL), 2500)


class DiaryTest(FastTestCase):
    """history.take_daily 每日记录取用与清空顺序测试。"""

    def setUp(self) -> None:
        """准备角色 0、工作缓冲区，并向每日指令记录写入一条初始文本。"""
        super().setUp()
        self.world.chara(0, "博士")
        self.enterContext(working.based_on(core.state()))
        history.add_daily("指令一\n")

    def test_clears_after_write(self) -> None:
        """断言 take_daily 调用 write 时每日记录尚未清空，返回后记录变为空字符串。"""
        written: list[tuple[str, str]] = []

        def write(text: str) -> None:
            """
            记录传入文本与回调执行期间的 history.daily() 值。
            Keyword arguments:
            text -- str，take_daily 传入的每日指令记录文本
            Return arguments:
            None -- 无返回值
            """
            written.append((text, history.daily()))

        history.take_daily(write)
        self.assertEqual(written, [("指令一\n", "指令一\n")])
        self.assertEqual(history.daily(), "")

    def test_failed_write_keeps_record(self) -> None:
        """断言 write 抛出 OSError 时异常向上传播，且每日记录保持不变。"""

        def write(text: str) -> None:
            """
            模拟写入失败并直接抛出 OSError。
            Keyword arguments:
            text -- str，take_daily 传入的每日指令记录文本
            Return arguments:
            None -- 无返回值
            """
            raise OSError(text)

        with self.assertRaises(OSError):
            history.take_daily(write)
        self.assertEqual(history.daily(), "指令一\n")


CHILD_TABLES = {
    game_config.load_book_data,
    game_config.load_birthplace,
}
""" 子进程载入的配置表：片段读到的表及其载入依赖 """


class UiFreeTest(FastTestCase):
    """借还书、航程出发与日记取用命令的无界面子进程隔离测试。"""

    def test_services_run_without_ui(self) -> None:
        """
        在启用导入拦截的子进程中执行 SCENARIO，断言 loaded 与 attempted 均为空。
        同时校验子进程回传的借还、航程、出发与日记结果与预期一致。
        """
        child = run_ui_free(SCENARIO, boot=CHILD_TABLES)
        self.assertEqual((child.loaded, child.attempted), ([], []))
        self.assertEqual(
            child.payload,
            {
                "borrow": ["BORROWED", "RETURNED"],
                "holder": -1,
                "trip": [1000, 10, 5000, True],
                "moving": True,
                "fuel": 4000,
                "diary": [["a"], ""],
            },
        )
