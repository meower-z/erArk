"""
内核事件提示测试
================
验证不再跟随等内核事件把事件流程提示发成纯提示剧情载荷，不经旧提示回调。
"""

from Script.Kernel import core
from Script.Modules.domains import flags
from Script.Modules.gameplay_resolution import events
from Script.Protocol.narrative_payloads import StoryPayload, Text
from tests import kernel_data
from tests.fast.base import FastTestCase


class StopFollowingNoticeTest(FastTestCase):
    """StopFollowing 事件提示的剧情载荷测试。"""

    def test_stop_following_is_pure_notice(self) -> None:
        """验证干员太累或太困而不再跟随时，各发出一个按配置宽度折行的纯提示剧情载荷并取消跟随。"""
        self.world.chara(0, "博士")
        self.world.chara(1, "测试干员")
        for tired, reason in ((True, "太累了"), (False, "太困了")):
            with self.subTest(tired=tired):
                self.world.stories.clear()
                kernel_data.put(flags.set, 1, tired=tired, is_follow=1)
                handler = core._bodies[events.stop_following.name]
                kernel_data.written(handler, "1")
                text = f"测试干员{reason}，无法继续跟随\n"
                notice = Text(text, use_text_width=True)
                self.assertEqual(
                    self.world.stories, [StoryPayload(notice=(notice,))]
                )
                self.assertEqual(self.world.notice_texts, [])
                self.assertEqual(flags.get(1, "is_follow"), 0)
