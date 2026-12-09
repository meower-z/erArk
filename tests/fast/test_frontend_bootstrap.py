"""前端启动引导协议、后端引导构建器、纯前端配置协议与图片路径懒加载索引单元测试。"""

import dataclasses
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

from Script.Config import game_config
from Script.Core import constant, frontend_bootstrap, get_text
from Script.Frontend.Tk import screen, window
from Script.Protocol import FrontendBootstrap, InputBoxStyle
from tests.fast.base import FastTestCase
from tests.world import ROOT

IMAGE_CACHE_SUBPROCESS = """
import json
import os
import sys
import tempfile
from pathlib import Path

from Script.Frontend.Tk import image_cache

loaded_before = "Script.Core.image_catalog" in sys.modules
lazy_before = image_cache._image_paths is None

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "shallow.png").write_bytes(b"")
    (root / "sub").mkdir()
    (root / "sub" / "shallow.png").write_bytes(b"")
    (root / "sub" / "only_sub.png").write_bytes(b"")
    image_cache._image_dir = tmp
    image_cache._image_paths = None
    hit_shallow = image_cache.lookup_path("shallow")
    hit_sub = image_cache.lookup_path("only_sub")
    miss = image_cache.lookup_path("missing")
    loaded_after = "Script.Core.image_catalog" in sys.modules
    print(
        json.dumps(
            {
                "loaded_before": loaded_before,
                "lazy_before": lazy_before,
                "hit_shallow": os.path.normpath(hit_shallow or ""),
                "expected_shallow": os.path.normpath(str(root / "shallow.png")),
                "hit_sub": os.path.normpath(hit_sub or ""),
                "expected_sub": os.path.normpath(
                    str(root / "sub" / "only_sub.png")
                ),
                "miss": miss,
                "loaded_after": loaded_after,
            }
        )
    )
"""
"""在独立子进程中验证 `image_cache` 懒加载图片路径索引且不引入 `image_catalog` 的脚本。"""


class FrontendBootstrapTest(FastTestCase):
    """验证前端启动引导数据结构、后端构建器、前端样式解析及图片路径懒索引行为。"""

    def test_bootstrap_immutable_and_json_round_trip(self) -> None:
        """验证 `InputBoxStyle` 与 `FrontendBootstrap` 不可变，且可经 `asdict` 与 JSON 无损往返。"""
        style = InputBoxStyle(
            foreground="#eee",
            background="#111",
            selectbackground="#444",
            font="TestFont",
            font_size=15,
        )
        boot = FrontendBootstrap(
            input_style=style,
            scroll_bottom_label="Latest",
            continue_label="More",
            warmup_lines=("甲乙", "丙丁"),
        )
        for obj, attr in ((style, "font"), (boot, "continue_label")):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(obj, attr, "X")
        payload = json.loads(json.dumps(dataclasses.asdict(boot)))
        restored = FrontendBootstrap(
            input_style=InputBoxStyle(**payload["input_style"]),
            scroll_bottom_label=payload["scroll_bottom_label"],
            continue_label=payload["continue_label"],
            warmup_lines=tuple(payload["warmup_lines"]),
        )
        self.assertEqual(restored, boot)

    def test_build_input_box_style_merges_font_configs(self) -> None:
        """验证 `build_input_box_style` 正确合并标准与指令字体配置，并在缺省时回退默认值。"""
        standard = SimpleNamespace(
            foreground="#d0d0d0",
            background="#101010",
            selectbackground="#303030",
            font="BaseFont",
            font_size=16,
        )
        empty_order = SimpleNamespace()
        with mock.patch.object(
            game_config, "config_font", {0: standard, 1: empty_order}
        ):
            self.assertEqual(
                frontend_bootstrap.build_input_box_style(),
                InputBoxStyle(
                    foreground="#d0d0d0",
                    background="#101010",
                    selectbackground="#303030",
                    font="",
                    font_size=None,
                ),
            )
        mod_order = SimpleNamespace(
            foreground="#ffaa00",
            font="ModFont",
            font_size=19,
        )
        with mock.patch.object(
            game_config, "config_font", {0: standard, 1: mod_order}
        ):
            self.assertEqual(
                frontend_bootstrap.build_input_box_style(),
                InputBoxStyle(
                    foreground="#ffaa00",
                    background="#101010",
                    selectbackground="#303030",
                    font="ModFont",
                    font_size=19,
                ),
            )
        with mock.patch.object(game_config, "config_font", {}):
            self.assertEqual(
                frontend_bootstrap.build_input_box_style(), InputBoxStyle()
            )

    def test_collect_warmup_lines_respects_quota_and_dedupes(self) -> None:
        """验证 `collect_warmup_lines` 遵守地图行配额并汇总固定字形与本地化配置译名返回元组。"""
        draw_lines = [
            SimpleNamespace(draw_list=[SimpleNamespace(text="   ")]),
            *(
                SimpleNamespace(
                    draw_list=[
                        SimpleNamespace(text=f"行{i}"),
                        SimpleNamespace(text="图"),
                    ]
                )
                for i in range(frontend_bootstrap.MAP_LINE_QUOTA + 5)
            ),
            SimpleNamespace(draw_list=[SimpleNamespace(text="尾字Ω")]),
        ]
        fake_map = {
            1: SimpleNamespace(map_draw=SimpleNamespace(draw_text=draw_lines))
        }
        fake_cfg = {1: SimpleNamespace(name="cfg_alpha")}
        fake_empty: dict[int, object] = {}
        with (
            mock.patch.object(constant, "map_data", fake_map),
            mock.patch.object(
                constant, "handle_instruct_name_data", {1: "inst_beta"}
            ),
            mock.patch.object(game_config, "config_character_state", fake_cfg),
            mock.patch.object(game_config, "config_clothing_type", fake_empty),
            mock.patch.object(game_config, "config_organ", fake_empty),
            mock.patch.object(game_config, "config_body_part", fake_empty),
            mock.patch.object(game_config, "config_instruct_type", fake_empty),
            mock.patch.object(
                game_config, "config_instruct_sex_type", fake_empty
            ),
            mock.patch.object(
                get_text,
                "_",
                side_effect=lambda s: {
                    "cfg_alpha": "译甲",
                    "inst_beta": "译乙",
                }.get(s, s),
            ),
        ):
            lines = frontend_bootstrap.collect_warmup_lines()
        self.assertIsInstance(lines, tuple)
        quota = frontend_bootstrap.MAP_LINE_QUOTA
        self.assertEqual(lines[:quota], tuple(f"行{i}图" for i in range(quota)))
        glyph_chunks = lines[quota:]
        self.assertTrue(glyph_chunks)
        self.assertTrue(
            all(
                len(chunk) <= frontend_bootstrap.GLYPHS_PER_LINE
                for chunk in glyph_chunks
            )
        )
        joined = "".join(glyph_chunks)
        self.assertEqual(list(joined), sorted(set(joined)))
        for ch in ("尾", "Ω", "译", "甲", "乙", "体", "力"):
            self.assertIn(ch, joined)
        for ws in ("\n", "\r", "\t", "\x00", " "):
            self.assertNotIn(ws, joined)

    def test_build_frontend_bootstrap_propagates_localized_labels(self) -> None:
        """验证 `build_frontend_bootstrap` 传递 `get_text._` 翻译后的回底与继续提示文案。"""
        translations = {"↓最新": "Latest", "▼继续": "Continue"}
        with mock.patch.object(
            get_text, "_", side_effect=lambda s: translations.get(s, s)
        ):
            boot = frontend_bootstrap.build_frontend_bootstrap()
        self.assertEqual(boot.scroll_bottom_label, "Latest")
        self.assertEqual(boot.continue_label, "Continue")
        self.assertIsInstance(boot.input_style, InputBoxStyle)
        self.assertIsInstance(boot.warmup_lines, tuple)

    def test_screen_protocol_and_window_resolve_input_style(self) -> None:
        """验证 `screen.init_config` 接受普通配置对象，且 `window._resolve_input_style` 正确处理默认与覆盖字号。"""

        class _PlainConfig:
            """不依赖 `NormalConfig` 的普通屏幕配置替身类。"""

            window_width = 1600
            window_hight = 900
            text_width = 100
            background = "#000"

        cfg = screen.init_config(_PlainConfig(), 1280, 720)
        self.assertEqual(
            (
                cfg.window_width,
                cfg.window_height,
                cfg.font_size,
                cfg.background,
            ),
            (1250, 690, 24, "#000"),
        )
        default_resolved = window._resolve_input_style(
            "Sarasa Mono SC", cfg.font_size, InputBoxStyle()
        )
        self.assertEqual(
            default_resolved,
            {
                "foreground": "#c8c8c8",
                "background": "#000",
                "selectbackground": "grey",
                "font": "Sarasa Mono SC",
                "font_size": 22,
            },
        )
        custom_resolved = window._resolve_input_style(
            "Sarasa Mono SC",
            cfg.font_size,
            InputBoxStyle(
                foreground="#fff",
                background="#111",
                selectbackground="#222",
                font="OverrideFont",
                font_size=18,
            ),
        )
        self.assertEqual(
            custom_resolved,
            {
                "foreground": "#fff",
                "background": "#111",
                "selectbackground": "#222",
                "font": "OverrideFont",
                "font_size": 18,
            },
        )
        self.assertEqual(window._display_width("~$"), 2)
        self.assertEqual(window._display_width("中文"), 4)

    def test_image_cache_lazy_index_avoids_image_catalog(self) -> None:
        """在子进程中验证导入 `image_cache` 不拉入 `image_catalog`，且按需索引能确定性解析路径。"""
        result = subprocess.run(
            [sys.executable, "-c", IMAGE_CACHE_SUBPROCESS],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertFalse(report["loaded_before"])
        self.assertTrue(report["lazy_before"])
        self.assertEqual(report["hit_shallow"], report["expected_shallow"])
        self.assertEqual(report["hit_sub"], report["expected_sub"])
        self.assertIsNone(report["miss"])
        self.assertFalse(report["loaded_after"])
