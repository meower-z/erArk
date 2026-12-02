"""
五子棋引擎多配置对局
====================
在拦截界面与结算模块的子进程里，以默认、关缓存、限线选点三种设置各用深度 2 搜索两步，
再用默认深度 4（游戏里的搜索深度）搜索一步：对局要有落子，棋盘翻转后棋子颜色全部互换，已占的格子不能再落子。
深度 4 的一步搜索要十几秒，所以放在慢速层；快速层的 test_gomoku_engine.py 只做一步成五的隔离检查。
"""

from typing import cast

from tests.slow.base import ChildProcessTestCase
from tests.ui_free_subprocess import run_ui_free

BACKEND_RUN = """
import random
from Script.Modules.gameplay_resolution import gomoku_shapes
from Script.Modules.gameplay_resolution.gomoku_board import (
    COLUMN, ROW, Gomoku_Board, check_winner,
)
from Script.Modules.gameplay_resolution.gomoku_search import GomokuSearch

def play(depth, flags):
    gomoku_shapes.config.update(flags)
    board = Gomoku_Board(random.Random(depth))
    search = GomokuSearch(board)
    moves = []
    for i, j in ((7, 7), (8, 8))[: 4 // depth]:
        board.put(i, j, 1)
        if board.is_game_over():
            break
        _value, move, _path = search.minmax(-1, depth=depth)
        board.put(move[0], move[1], -1)
        moves.append([int(move[0]), int(move[1])])
    flipped = board.reverse()
    mirrored = int(flipped.board.sum()) == -int(board.board.sum())
    return [moves, mirrored, board.put(7, 7, 1)]

payload["plain"] = play(2, {})
payload["no_cache"] = play(2, {"enable_cache": False})
payload["in_line"] = play(2, {"only_in_line": True, "enable_cache": True})
payload["deep"] = play(4, {"only_in_line": False})
payload["valid"] = len(Gomoku_Board(random.Random(1)).get_valid_moves())
payload["winner"] = check_winner([(0, k) for k in range(5)], COLUMN, ROW)
"""
"""在无界面子进程中运行多配置五子棋对局的脚本代码。"""


class GomokuGamesTest(ChildProcessTestCase):
    """五子棋引擎在各搜索设置下对局都有落子，且不触及界面与结算模块。"""

    builds_config = False
    """ 子进程不读游戏配置，不必构建 data/ 下的生成物 """

    def test_games_in_every_setting(self) -> None:
        """验证各设置的对局都有落子、翻转互换颜色、已占的格子不能再落子，且无受限导入；断言的 msg 写明是哪一局。"""
        run = run_ui_free(BACKEND_RUN)
        self.assertEqual((run.attempted, run.loaded), ([], []))
        for key in ("plain", "no_cache", "in_line", "deep"):
            moves, mirrored, retaken = cast(list[object], run.payload[key])
            self.assertTrue(moves, key)
            self.assertEqual((mirrored, retaken), (True, False), key)
        self.assertEqual(run.payload["valid"], 225)
        self.assertIs(run.payload["winner"], True)
