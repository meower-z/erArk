"""
地图配置相对路径解析与缓存标记测试
==================================
验证祖先目录含 map、子目录名为 map 或 Bitmap、符号链接目录及旧版缓存标记的处理。
"""

import json
import os
import pickle
import tempfile
from unittest import mock

from Script.Config import map_config
from Script.Core import constant, game_type, get_text
from tests.fast.base import FastTestCase


def write_scene(directory: str, name: str, tag: str = "Door") -> str:
    """
    在指定目录写入最小可用的 Scene.json 文件
    Keyword arguments:
    directory -- 目标目录路径
    name -- 场景名称
    tag -- 场景标签字符串
    Return arguments:
    str -- 写出的 Scene.json 文件路径
    """
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "Scene.json")
    payload = {
        "SceneName": name,
        "In_Door": "1",
        "Exposed": "0",
        "Have_Furniture": "0",
        "Close_Type": "0",
        "SceneTag": tag,
        "Room_Area": "10",
    }
    with open(path, "w", encoding="utf-8") as scene_file:
        json.dump(payload, scene_file, ensure_ascii=False)
    return path


def write_map(directory: str, name: str) -> str:
    """
    在指定目录写入最小可用的 Map 与 Map.json 文件
    Keyword arguments:
    directory -- 目标目录路径
    name -- 地图名称
    Return arguments:
    str -- 写出的 Map.json 文件路径
    """
    os.makedirs(directory, exist_ok=True)
    draw_path = os.path.join(directory, "Map")
    with open(draw_path, "w", encoding="utf-8") as draw_file:
        draw_file.write("<mapbutton>0</mapbutton>\n")
    json_path = os.path.join(directory, "Map.json")
    payload = {"MapName": name, "PathEdge": {"0": {}}}
    with open(json_path, "w", encoding="utf-8") as map_file:
        json.dump(payload, map_file, ensure_ascii=False)
    return json_path


def write_cache_files(
    cache_paths: tuple[str, str, str],
    payloads: tuple[object, object, object],
    marker: object,
) -> None:
    """
    将三份预处理缓存数据及尾部标记依次写入指定文件
    Keyword arguments:
    cache_paths -- 场景、地图、地点三个缓存文件路径元组
    payloads -- 与路径对应的三份缓存对象元组
    marker -- 写入文件尾部的缓存校验标记
    Return arguments:
    None -- 无返回值
    """
    for path, payload in zip(cache_paths, payloads, strict=True):
        with open(path, "wb") as cache_file:
            pickle.dump(payload, cache_file)
            pickle.dump(marker, cache_file)


class MapSystemPathRelpathTest(FastTestCase):
    """验证 get_map_system_path_for_path 基于 map_root 计算相对路径。"""

    def test_file_directly_in_map_root(self) -> None:
        """位于 map_root 根目录的文件应返回空列表且键为空字符串。"""
        map_root = os.path.join(
            os.sep, "tmp", "tmp_map_xyz", "erArk", "data", "map"
        )
        now_path = os.path.join(map_root, "Map.json")
        parts = map_config.get_map_system_path_for_path(now_path, map_root)
        self.assertEqual(parts, [])
        self.assertEqual(map_config.get_map_system_path_str(parts), "")

    def test_nested_depths_under_ancestor_containing_map(self) -> None:
        """祖先路径包含 map 时，1、2、3 层子目录文件都应正确截取相对路径。"""
        map_root = os.path.join(
            os.sep, "tmp", "tmp_map_xyz", "erArk", "data", "map"
        )
        cases = (
            (os.path.join(map_root, "中枢", "Map.json"), ["中枢"]),
            (os.path.join(map_root, "中枢", "0", "Scene.json"), ["中枢", "0"]),
            (
                os.path.join(map_root, "中枢", "0", "子室", "Scene.json"),
                ["中枢", "0", "子室"],
            ),
        )
        for now_path, expected in cases:
            with self.subTest(now_path=now_path):
                self.assertEqual(
                    map_config.get_map_system_path_for_path(now_path, map_root),
                    expected,
                )

    def test_subfolders_named_map_and_bitmap(self) -> None:
        """map_root 下子目录名为 map 或 Bitmap 时不应截断路径。"""
        map_root = os.path.join(
            os.sep, "tmp", "tmp_map_xyz", "erArk", "data", "map"
        )
        cases = (
            (os.path.join(map_root, "map", "Scene.json"), ["map"]),
            (os.path.join(map_root, "Bitmap", "Scene.json"), ["Bitmap"]),
            (
                os.path.join(map_root, "Bitmap", "map", "Scene.json"),
                ["Bitmap", "map"],
            ),
        )
        for now_path, expected in cases:
            with self.subTest(now_path=now_path):
                self.assertEqual(
                    map_config.get_map_system_path_for_path(now_path, map_root),
                    expected,
                )


class LoadDirNowRelpathTest(FastTestCase):
    """验证 load_dir_now 在含 map 祖先路径及符号链接目录下正确建表。"""

    def setUp(self) -> None:
        """隔离全局地图与场景字典并关闭翻译依赖。"""
        super().setUp()
        self.enterContext(mock.patch.object(constant, "scene_data", {}))
        self.enterContext(mock.patch.object(constant, "map_data", {}))
        self.enterContext(mock.patch.object(constant, "place_data", {}))
        self.enterContext(
            mock.patch.object(get_text, "_", side_effect=lambda text: text)
        )

    def test_load_dir_now_under_ancestor_containing_map(self) -> None:
        """临时目录祖先名含 map 时，load_dir_now 应生成正确的地图与场景键。"""
        tmp_dir = self.enterContext(
            tempfile.TemporaryDirectory(prefix="tmp_map_load_")
        )
        map_root = os.path.join(tmp_dir, "erArk", "data", "map")
        write_map(map_root, "罗德岛")
        write_scene(os.path.join(map_root, "中枢", "0"), "控制中枢")
        write_scene(os.path.join(map_root, "map"), "地图室")
        write_scene(os.path.join(map_root, "Bitmap"), "位图室")

        map_config.load_dir_now(map_root)

        expected_center = os.path.join("中枢", "0")
        self.assertEqual(set(constant.map_data.keys()), {""})
        self.assertEqual(
            set(constant.scene_data.keys()),
            {expected_center, "map", "Bitmap"},
        )
        self.assertEqual(
            constant.scene_data[expected_center].scene_path, expected_center
        )
        self.assertIn(expected_center, constant.place_data["Door"])

    def test_load_dir_now_with_symlinked_map_dir(self) -> None:
        """符号链接的地图根目录与子目录应按 abspath 而非 realpath 计算相对键。"""
        tmp_dir = self.enterContext(
            tempfile.TemporaryDirectory(prefix="tmp_map_sym_")
        )
        real_map = os.path.join(tmp_dir, "real_map_store")
        external_room = os.path.join(tmp_dir, "external_room_target")
        write_map(real_map, "罗德岛")
        write_scene(os.path.join(real_map, "中枢", "0"), "控制中枢")
        write_scene(external_room, "外链房间")
        work_data = os.path.join(tmp_dir, "work_map_dir", "data")
        os.makedirs(work_data, exist_ok=True)
        linked_map = os.path.join(work_data, "map")
        try:
            os.symlink(external_room, os.path.join(real_map, "外链区"))
            os.symlink(real_map, linked_map)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"环境不支持创建符号链接: {exc}")

        map_config.load_dir_now(linked_map)

        expected_center = os.path.join("中枢", "0")
        self.assertEqual(set(constant.map_data.keys()), {""})
        self.assertEqual(
            set(constant.scene_data.keys()), {expected_center, "外链区"}
        )


class MapCacheMarkerTest(FastTestCase):
    """验证 init_map_data 拒绝旧版纯语言缓存标记并接受新版格式标记。"""

    def setUp(self) -> None:
        """在含 map 的临时目录构造最小地图源数据并重定向缓存路径。"""
        super().setUp()
        tmp_dir = self.enterContext(
            tempfile.TemporaryDirectory(prefix="tmp_map_cache_")
        )
        self.map_dir = os.path.join(tmp_dir, "data", "map")
        write_map(self.map_dir, "罗德岛")
        write_scene(os.path.join(self.map_dir, "中枢", "0"), "控制中枢")

        self.cache_paths = (
            os.path.join(tmp_dir, "SceneData"),
            os.path.join(tmp_dir, "MapData"),
            os.path.join(tmp_dir, "PlaceData"),
        )
        self.enterContext(
            mock.patch.object(map_config, "map_data_path", self.map_dir)
        )
        self.enterContext(
            mock.patch.object(
                map_config, "all_scene_data_path", self.cache_paths[0]
            )
        )
        self.enterContext(
            mock.patch.object(
                map_config, "all_map_data_path", self.cache_paths[1]
            )
        )
        self.enterContext(
            mock.patch.object(
                map_config, "all_place_data_path", self.cache_paths[2]
            )
        )
        self.enterContext(mock.patch.object(constant, "scene_data", {}))
        self.enterContext(mock.patch.object(constant, "map_data", {}))
        self.enterContext(mock.patch.object(constant, "place_data", {}))
        self.enterContext(mock.patch.object(get_text, "now_language", "zh_CN"))
        self.enterContext(
            mock.patch.object(get_text, "_", side_effect=lambda text: text)
        )

    def test_legacy_language_only_marker_invalidates_and_rebuilds(self) -> None:
        """仅写语言字符串的旧缓存应判定失效，触发重建并写出新版二元标记。"""
        stale_scene = game_type.Scene()
        stale_scene.scene_name = "旧场景"
        stale_map = game_type.Map()
        stale_map.map_name = "旧地图"
        write_cache_files(
            self.cache_paths,
            (
                {"stale": stale_scene},
                {"stale": stale_map},
                {"Stale": ["stale"]},
            ),
            "zh_CN",
        )

        map_config.init_map_data()

        expected_center = os.path.join("中枢", "0")
        self.assertNotIn("stale", constant.scene_data)
        self.assertIn(expected_center, constant.scene_data)
        self.assertIn("", constant.map_data)
        for path in self.cache_paths:
            with open(path, "rb") as cache_file:
                pickle.load(cache_file)
                marker = pickle.load(cache_file)
            self.assertEqual(marker, ("zh_CN", map_config.MAP_CACHE_FORMAT))

    def test_current_format_marker_reuses_cache(self) -> None:
        """携带当前语言与 MAP_CACHE_FORMAT 的缓存应直接复用而不重建。"""
        cached_scene = game_type.Scene()
        cached_scene.scene_name = "缓存场景"
        cached_map = game_type.Map()
        cached_map.map_name = "缓存地图"
        cached_places: dict[str, list[str]] = {"CachedTag": ["cached_scene"]}
        write_cache_files(
            self.cache_paths,
            (
                {"cached_scene": cached_scene},
                {"cached_map": cached_map},
                cached_places,
            ),
            ("zh_CN", map_config.MAP_CACHE_FORMAT),
        )

        with mock.patch.object(
            map_config,
            "load_dir_now",
            side_effect=AssertionError("命中有效缓存时不应重建地图数据"),
        ):
            map_config.init_map_data()

        self.assertIn("cached_scene", constant.scene_data)
        self.assertEqual(
            constant.scene_data["cached_scene"].scene_name, "缓存场景"
        )
        self.assertIn("cached_map", constant.map_data)
        self.assertEqual(constant.map_data["cached_map"].map_name, "缓存地图")
        self.assertEqual(constant.place_data, cached_places)

    def test_frozenset_scene_tag_cache_invalidates_and_rebuilds(self) -> None:
        """当前标记缓存若含非 list 的 scene_tag，应判定失效并按 JSON 顺序重建重写。"""
        write_scene(
            os.path.join(self.map_dir, "中枢", "0"),
            "控制中枢",
            tag="Control|Door|Hall",
        )
        valid_scene = game_type.Scene()
        valid_scene.scene_name = "正常缓存场景"
        valid_scene.scene_tag = ["Door"]
        stale_scene = game_type.Scene()
        stale_scene.scene_name = "污染缓存场景"
        stale_scene.__dict__["scene_tag"] = frozenset(("Hall", "Door"))
        stale_map = game_type.Map()
        stale_map.map_name = "旧缓存地图"
        write_cache_files(
            self.cache_paths,
            (
                {"valid": valid_scene, "stale": stale_scene},
                {"stale": stale_map},
                {"Door": ["stale"]},
            ),
            ("zh_CN", map_config.MAP_CACHE_FORMAT),
        )

        map_config.init_map_data()

        expected_center = os.path.join("中枢", "0")
        self.assertNotIn("stale", constant.scene_data)
        self.assertIn(expected_center, constant.scene_data)
        self.assertIn("", constant.map_data)
        self.assertEqual(constant.place_data["Control"], [expected_center])
        rebuilt_tags = constant.scene_data[expected_center].scene_tag
        self.assertIsInstance(rebuilt_tags, list)
        self.assertEqual(rebuilt_tags, ["Control", "Door", "Hall"])

        for path in self.cache_paths:
            with open(path, "rb") as cache_file:
                dumped_data = pickle.load(cache_file)
                cache_marker = pickle.load(cache_file)
            self.assertEqual(
                cache_marker, ("zh_CN", map_config.MAP_CACHE_FORMAT)
            )
            if path == self.cache_paths[0]:
                self.assertIn(expected_center, dumped_data)
                self.assertIsInstance(
                    dumped_data[expected_center].scene_tag, list
                )
                self.assertEqual(
                    dumped_data[expected_center].scene_tag,
                    ["Control", "Door", "Hall"],
                )

        with mock.patch.object(
            map_config,
            "load_dir_now",
            side_effect=AssertionError("重写后的合法缓存再次载入时不应重建"),
        ):
            map_config.init_map_data()
        self.assertEqual(
            constant.scene_data[expected_center].scene_tag,
            ["Control", "Door", "Hall"],
        )
