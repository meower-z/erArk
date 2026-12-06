"""
测试世界的叙事包记录测试
========================
- 静音界面（MutedUiTest）：验证小世界按序记下故事载荷与数值载荷，复原时清空。
- 玩家观察（PlayerObserverTest）：验证无头玩家输入把故事包与数值包里的文字同渲染批次一样记入屏幕与捕获列表。
"""

from Script.Core import io_init
from Script.Modules.gameplay_resolution import narrative_hooks
from Script.Protocol import StorySegment, TextOp
from Script.Protocol.narrative_payloads import (
    RichText,
    StoryPayload,
    SummaryPayload,
    Text,
)
from tests.fast.base import FastTestCase
from tests.world import PlayerInput


class MutedUiTest(FastTestCase):
    """小世界静音界面对结构化叙事载荷的记录测试。"""

    def test_world_records_payloads_until_reset(self) -> None:
        """验证故事载荷与数值载荷各自按序记入小世界，reset 后两份记录均清空。"""
        story = StoryPayload(
            notice=(Text("失去初吻\n"),), story=(RichText("口上"),)
        )
        summary = SummaryPayload((Text("好感 +5\n"),))
        narrative_hooks.emit_story(story)
        narrative_hooks.emit_summary(summary)
        self.assertEqual(self.world.stories, [story])
        self.assertEqual(self.world.summaries, [summary])
        self.world.reset()
        self.assertEqual((self.world.stories, self.world.summaries), ([], []))


class PlayerObserverTest(FastTestCase):
    """无头玩家输入观察叙事包的测试。"""

    def test_packets_reach_screen_and_captures(self) -> None:
        """验证渲染批次、故事包两段与数值包里的非空文字按序进入屏幕记录与捕获列表。"""
        player = PlayerInput()
        player.install()
        captured = player.capture()
        io_init.era_print("旁白\n")
        io_init.emit_story(
            (
                StorySegment("notice", (TextOp("提示\n"),)),
                StorySegment("story", (TextOp("剧情\n"),)),
            )
        )
        io_init.preview_story((StorySegment("story", (TextOp("实时\n"),)),))
        io_init.emit_story((StorySegment("story", (TextOp("实时\n"),)),))
        io_init.emit_summary((TextOp("数值\n"), TextOp(" ")))
        io_init.flush()
        expected = ["旁白\n", "提示\n", "剧情\n", "实时\n", "数值\n"]
        self.assertEqual(player.screen, expected)
        self.assertEqual(captured, expected)
