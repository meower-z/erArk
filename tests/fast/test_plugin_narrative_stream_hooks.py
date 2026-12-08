"""
narrative_stream_protocol 模态提问、无头降级与前端洋葱钩子测试
============================================================
验证 ModalPrompt 必填无头默认答案、无前端静默冲刷与默认返回、
提问前自动冲刷缓冲叙事、洋葱钩子顺序与 Intercept 拦截语义，以及卸载后干净恢复。
"""

from __future__ import annotations

from typing import Any

from plugins import narrative_stream_protocol as nsp
from plugins.narrative_stream_protocol import (
    Intercept,
    MilestonePayload,
    ModalOption,
    ModalPrompt,
    NarrativeBatch,
    NarrativeStream,
    NoticePayload,
    OnionHookPoint,
    StoryPayload,
)
from tests.fast.base import FastTestCase


class ModalPromptAndHeadlessTest(FastTestCase):
    """验证模态提问契约、无前端降级与提问前自动冲刷。"""

    def test_modal_prompt_requires_valid_default_answer(self) -> None:
        """ModalPrompt 必须提供合法 default_answer，带选项时必须指向可用选项。"""
        prompt_cls: Any = ModalPrompt
        with self.assertRaises(TypeError):
            prompt_cls(prompt_id="p1", text="继续？")
        with self.assertRaises(ValueError):
            ModalPrompt(prompt_id="p1", text="继续？", default_answer=None)

        opts = (
            ModalOption("yes", "同意", enabled=True),
            ModalOption("no", "拒绝", enabled=False, note="锁定"),
        )
        with self.assertRaises(ValueError):
            ModalPrompt(
                prompt_id="p2",
                text="选择",
                default_answer="no",
                options=opts,
            )
        with self.assertRaises(ValueError):
            ModalPrompt(
                prompt_id="p3",
                text="选择",
                default_answer="missing",
                options=opts,
            )
        with self.assertRaises(ValueError):
            ModalPrompt(
                prompt_id="p4",
                text="选择",
                default_answer="a",
                options=(
                    ModalOption("a", "一"),
                    ModalOption("a", "重复"),
                ),
            )
        with self.assertRaises(ValueError):
            ModalPrompt(
                prompt_id="p5",
                text="选择",
                default_answer="a",
                options=(ModalOption("a", "禁用", enabled=False),),
            )

    def test_headless_degradation_drops_flush_and_returns_default_answer(
        self,
    ) -> None:
        """无前端挂载时冲刷静默丢弃且不报错，模态提问直接返回声明的 default_answer。"""
        stream = NarrativeStream()
        self.assertFalse(stream.flush_hook.has_hooks)
        self.assertFalse(stream.ask_modal_hook.has_hooks)

        prompt = ModalPrompt(
            prompt_id="confirm_rest",
            title="休息确认",
            text="是否继续休息？",
            default_answer="yes",
            options=(
                ModalOption("yes", "继续"),
                ModalOption("no", "取消"),
            ),
        )
        with stream.action_scope("rest"):
            stream.emit(StoryPayload("你靠在椅背上闭目养神。"))
            answer = stream.ask_modal(prompt)
            self.assertEqual(answer, "yes")
            self.assertEqual(stream.pending(), ())
            stream.emit(NoticePayload("休息结束"))

        self.assertEqual(stream.pending(), ())
        empty = stream.flush()
        self.assertTrue(empty.is_empty)


class FrontendOnionHookTest(FastTestCase):
    """验证标准洋葱钩子点顺序、拦截语义、冲刷先于提问与卸载清理。"""

    def test_onion_hook_order_and_intercept_semantics(self) -> None:
        """输入由外到内（同层后登先跑）、输出由内到外（同层先登先跑），Intercept 仅跑更外层输出。"""
        point: OnionHookPoint[str, str] = OnionHookPoint(
            "demo.op", lambda text: f"body({text})"
        )
        trace: list[str] = []

        point.add_input_hook(
            lambda s: (trace.append("in_inner_1"), (f"{s}>i1",))[1],
            owner="inner",
        )
        point.add_input_hook(
            lambda s: (trace.append("in_inner_2"), (f"{s}>i2",))[1],
            owner="inner",
        )
        point.add_output_hook(
            lambda r: (trace.append("out_inner_1"), f"{r}<i1")[1],
            owner="inner",
        )
        point.add_output_hook(
            lambda r: (trace.append("out_inner_2"), f"{r}<i2")[1],
            owner="inner",
        )

        cut_mid = [False]

        def mid_in(s: str) -> tuple[str] | Intercept[str]:
            trace.append("in_mid")
            if cut_mid[0]:
                return Intercept(f"cut({s})")
            return (f"{s}>m",)

        point.add_input_hook(mid_in, owner="mid")
        point.add_output_hook(
            lambda r: (trace.append("out_mid"), f"{r}<m")[1],
            owner="mid",
        )
        point.add_input_hook(
            lambda s: (trace.append("in_outer"), (f"{s}>o",))[1],
            owner="outer",
        )
        point.add_output_hook(
            lambda r: (trace.append("out_outer"), f"{r}<o")[1],
            owner="outer",
        )

        self.assertEqual(point("x"), "body(x>o>m>i2>i1)<i1<i2<m<o")
        self.assertEqual(
            trace,
            [
                "in_outer",
                "in_mid",
                "in_inner_2",
                "in_inner_1",
                "out_inner_1",
                "out_inner_2",
                "out_mid",
                "out_outer",
            ],
        )

        trace.clear()
        cut_mid[0] = True
        self.assertEqual(point("x"), "cut(x>o)<o")
        self.assertEqual(trace, ["in_outer", "in_mid", "out_outer"])

    def test_frontend_receives_flush_before_modal_and_cleans_up_on_uninstall(
        self,
    ) -> None:
        """自定义前端钩子先收到排序后的冲刷批次再收到模态提问，卸载后彻底恢复无头状态。"""
        stream = NarrativeStream()
        timeline: list[tuple[str, object]] = []

        def on_flush(batch: NarrativeBatch) -> Intercept[NarrativeBatch]:
            timeline.append(("flush", batch))
            return Intercept(batch)

        def on_ask(prompt: ModalPrompt[Any]) -> Intercept[str]:
            timeline.append(("ask_modal", prompt.prompt_id))
            return Intercept("decline")

        h_flush = stream.flush_hook.add_input_hook(on_flush, owner="web_ui")
        h_ask = stream.ask_modal_hook.add_input_hook(on_ask, owner="web_ui")
        self.assertTrue(h_flush.active)
        self.assertTrue(h_ask.active)

        prompt = ModalPrompt(
            prompt_id="invite_tea",
            text="要一起喝茶吗？",
            default_answer="accept",
            options=(
                ModalOption("accept", "答应"),
                ModalOption("decline", "婉拒"),
            ),
        )
        m_early = MilestonePayload("茶会邀请")
        s_before = StoryPayload("凯尔希递来一杯红茶。")
        s_after = StoryPayload("你礼貌地谢绝了。")

        with stream.action_scope("tea"):
            stream.emit(m_early)
            stream.emit(s_before)
            chosen = stream.ask_modal(prompt)
            self.assertEqual(chosen, "decline")
            stream.emit(s_after)

        self.assertEqual(
            [kind for kind, _ in timeline],
            ["flush", "ask_modal", "flush"],
        )
        first_batch = timeline[0][1]
        self.assertIsInstance(first_batch, NarrativeBatch)
        assert isinstance(first_batch, NarrativeBatch)
        self.assertEqual(first_batch.scope_id, "tea")
        self.assertEqual(first_batch.payloads, (s_before, m_early))
        self.assertEqual(timeline[1][1], "invite_tea")
        second_batch = timeline[2][1]
        self.assertIsInstance(second_batch, NarrativeBatch)
        assert isinstance(second_batch, NarrativeBatch)
        self.assertEqual(second_batch.payloads, (s_after,))

        timeline.clear()
        self.assertEqual(stream.ask_modal(prompt), "decline")
        self.assertEqual(timeline, [("ask_modal", "invite_tea")])

        removed = stream.uninstall_owner("web_ui")
        self.assertEqual(removed, 2)
        self.assertFalse(h_flush.active)
        self.assertFalse(h_ask.active)
        self.assertFalse(stream.flush_hook.has_hooks)
        self.assertFalse(stream.ask_modal_hook.has_hooks)
        self.assertEqual(stream.ask_modal(prompt), "accept")

        self.assertFalse(h_flush.uninstall())
        self.assertFalse(h_ask.uninstall())

    def test_handle_active_tracks_clear_hooks_reset_and_anonymous_isolation(
        self,
    ) -> None:
        """句柄活性实时反映 clear_hooks/reset，且匿名钩子与显式 owner 命名空间隔离。"""
        stream = NarrativeStream()
        h_anon = stream.flush_hook.add_output_hook(lambda batch: batch)
        h_named = stream.flush_hook.add_output_hook(
            lambda batch: batch, owner="__anon_0"
        )
        self.assertTrue(h_anon.active)
        self.assertTrue(h_named.active)

        self.assertEqual(stream.flush_hook.remove_owner("__anon_0"), 1)
        self.assertFalse(h_named.active)
        self.assertTrue(h_anon.active)

        stream.reset()
        self.assertFalse(h_anon.active)
        self.assertFalse(h_anon.uninstall())

    def test_ask_modal_validates_against_transformed_prompt(self) -> None:
        """输入钩子改写 ModalPrompt 后，返回值按生效提问而非原始提问校验选项。"""
        stream = NarrativeStream()
        original = ModalPrompt(
            prompt_id="choice_x",
            text="原始提问",
            default_answer="a",
            options=(
                ModalOption("a", "甲", enabled=True),
                ModalOption("b", "乙", enabled=False),
            ),
        )
        expanded = ModalPrompt(
            prompt_id="choice_x",
            text="扩展后提问",
            default_answer="c",
            options=(
                ModalOption("a", "甲", enabled=False),
                ModalOption("c", "丙", enabled=True),
            ),
        )
        with stream.ask_modal_hook.add_input_hook(
            lambda _prompt: (expanded,), owner="rewriter"
        ):
            self.assertEqual(stream.ask_modal(original), "c")
        with stream.ask_modal_hook.add_input_hook(
            lambda _prompt: Intercept("a"), owner="stale_ui"
        ):
            with stream.ask_modal_hook.add_input_hook(
                lambda _prompt: (expanded,), owner="rewriter_outer"
            ):
                with self.assertRaises(ValueError):
                    stream.ask_modal(original)

    def test_frontend_invalid_modal_answer_raises_value_error(self) -> None:
        """前端返回不在可用选项内的答案时在协议边界立即报错。"""
        stream = NarrativeStream()
        prompt = ModalPrompt(
            prompt_id="pick_one",
            text="请选择",
            default_answer="a",
            options=(
                ModalOption("a", "甲"),
                ModalOption("b", "乙", enabled=False),
            ),
        )
        with stream.ask_modal_hook.add_input_hook(
            lambda _prompt: Intercept("b")
        ) as handle:
            self.assertTrue(handle.active)
            with self.assertRaises(ValueError):
                stream.ask_modal(prompt)
        self.assertFalse(handle.active)
        self.assertFalse(stream.ask_modal_hook.has_hooks)
        self.assertEqual(stream.ask_modal(prompt), "a")

    def test_default_stream_module_facade_and_reset(self) -> None:
        """模块级默认入口与 reset_default_stream / uninstall_owner 协作正确。"""
        self.addCleanup(nsp.reset_default_stream)
        nsp.reset_default_stream()
        seen: list[NarrativeBatch] = []
        nsp.flush_hook.add_output_hook(
            lambda batch: (seen.append(batch), batch)[1],
            owner="facade_ui",
        )
        with nsp.action_scope("facade_act"):
            nsp.emit(MilestonePayload("达成"))
            nsp.emit(StoryPayload("正文"))
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            seen[0].payloads,
            (StoryPayload("正文"), MilestonePayload("达成")),
        )
        self.assertEqual(nsp.uninstall_owner("facade_ui"), 1)
        self.assertFalse(nsp.flush_hook.has_hooks)
