"""地图数据的载入、地图字符画的解析整理，以及场景间最短路径数据的生成"""

import os
import pickle
from typing import Any
from Script.Core import (
    game_type,
    json_handle,
    get_text,
    text_handle,
    constant,
    rich_text,
    dijkstra,
)
from Script.Design import map_handle

map_data_path = os.path.join("data", "map")
""" 地图配置数据路径 """
all_scene_data_path = os.path.join("data", "SceneData")
""" 预处理的所有场景数据路径 """
all_place_data_path = os.path.join("data", "PlaceData")
""" 预处理的所有地点数据路径 """
all_map_data_path = os.path.join("data", "MapData")
""" 预处理的所有地图数据路径 """
MAP_CACHE_FORMAT = 2
""" 预处理地图缓存格式版本号 """


def _has_valid_scene_tags(scene_data: Any) -> bool:
    """
    校验缓存场景字典中所有 Scene 对象的 scene_tag 均为 list。
    Keyword arguments:
    scene_data -- 从 SceneData 反序列化得到的场景字典
    Return arguments:
    bool -- 结构合法且全部 Scene.scene_tag 均为 list 时返回 True，否则返回 False
    """
    return isinstance(scene_data, dict) and all(
        isinstance(scene, game_type.Scene) and isinstance(scene.scene_tag, list)
        for scene in scene_data.values()
    )


def init_map_data(edges: bool = True) -> None:
    """
    载入地图和场景数据：优先复用有效缓存，否则从 data/map 重建并重写缓存文件。
    三个 pickle 预处理文件在数据之后记录写出时的游戏语言与缓存格式版本；仅当三个文件齐全、
    标记匹配当前语言与格式版本、且缓存中所有 Scene 的 scene_tag 均为 list 时直接读入，
    否则由 data/map 重建并写出，同时清空 map_handle.route_step 的寻路缓存。
    Keyword arguments:
    edges -- 保留兼容参数，当前不起作用
    Return arguments:
    None -- 无返回值
    """
    pickle_paths: tuple[str, str, str] = (
        all_scene_data_path,
        all_map_data_path,
        all_place_data_path,
    )
    cache_marker = (get_text.now_language, MAP_CACHE_FORMAT)
    # pickle.load 返回 Any：三个文件分别存场景、地图、地点标签三种数据
    loaded: dict[str, Any] = {}
    if all(os.path.exists(path) for path in pickle_paths):
        for path in pickle_paths:
            with open(path, "rb") as now_file:
                data: Any = pickle.load(now_file)
                if now_file.peek(1) and pickle.load(now_file) == cache_marker:
                    loaded[path] = data
    map_handle.route_step.cache_clear()
    if len(loaded) == len(pickle_paths) and _has_valid_scene_tags(
        loaded[all_scene_data_path]
    ):
        constant.scene_data = loaded[all_scene_data_path]
        constant.map_data = loaded[all_map_data_path]
        constant.place_data = loaded[all_place_data_path]
    else:
        constant.scene_data = {}
        constant.map_data = {}
        constant.place_data = {}
        load_dir_now(map_data_path)
        built: tuple[
            dict[str, game_type.Scene],
            dict[str, game_type.Map],
            dict[str, list[str]],
        ] = (constant.scene_data, constant.map_data, constant.place_data)
        for path, built_data in zip(pickle_paths, built, strict=False):
            with open(path, "wb") as built_file:
                pickle.dump(built_data, built_file)
                pickle.dump(cache_marker, built_file)
    if edges:
        _register_walking_map_graph()


def _resolve_scene_path(map_path: list[str], rel_id: str) -> str | None:
    """将地图相对节点编号解析为 constant.scene_data 中的合法场景路径，不存在时返回 None。"""
    cand = [*map_path, rel_id]
    for _ in range(8):
        path_str = os.sep.join(cand)
        if path_str in constant.scene_data:
            return path_str
        cand.append("0")
    return None


def _register_walking_map_graph() -> None:
    """将非泰拉的静态地图邻接关系展平为有向带权图，并注册到 plugins.walking_movement。"""
    from plugins import walking_movement

    if not constant.map_data or not constant.scene_data:
        walking_movement.clear_map_graph()
        return

    terra_local = get_text._("泰拉")
    adjacency: dict[str, dict[str, int]] = {}
    for map_path_str, mdata in constant.map_data.items():
        if "泰拉" in map_path_str or (
            terra_local and terra_local in map_path_str
        ):
            continue
        map_path = map_path_str.split(os.sep) if map_path_str else []
        path_edge = getattr(mdata, "path_edge", None)
        if not path_edge:
            continue
        for u_rel, edges in path_edge.items():
            u_abs = _resolve_scene_path(map_path, str(u_rel))
            if u_abs is None:
                continue
            u_edges = adjacency.setdefault(u_abs, {})
            for v_rel, weight in edges.items():
                v_abs = _resolve_scene_path(map_path, str(v_rel))
                if v_abs is None:
                    continue
                adjacency.setdefault(v_abs, {})
                if u_abs == v_abs:
                    continue
                w = int(weight)
                if w <= 0:
                    continue
                prev = u_edges.get(v_abs)
                if prev is not None and prev != w:
                    raise ValueError(
                        f"conflicting map edge weight for {u_abs!r} -> {v_abs!r}: {prev} vs {w}"
                    )
                u_edges[v_abs] = w

    if adjacency:
        walking_movement.set_map_graph(adjacency)
    else:
        walking_movement.clear_map_graph()


def load_dir_now(data_path: str, map_root: str | None = None) -> None:
    """
    获取路径下的地图数据
    Keyword arguments:
    data_path -- 地图路径
    map_root -- 地图根目录路径，未提供时以首次传入的 data_path 为根
    """
    root = map_root or data_path
    # 按名称排序：场景与地点标签列表的顺序不随文件系统列目录的顺序变化
    for i in sorted(os.listdir(data_path)):
        now_path = os.path.join(data_path, i)
        if os.path.isfile(now_path):
            now_file = i.split(".")
            if len(now_file) > 1 and now_file[1] == "json":
                if now_file[0] == "Scene":
                    now_scene_data = game_type.Scene()
                    now_scene_data.scene_path = get_map_system_path_str(
                        get_map_system_path_for_path(now_path, root)
                    )
                    load_scene_data = json_handle.load_json(now_path)
                    now_scene_data.scene_name = get_text._(
                        load_scene_data["SceneName"]
                    )
                    now_scene_data.in_door = load_scene_data["In_Door"] == "1"
                    now_scene_data.exposed = load_scene_data["Exposed"] == "1"
                    now_scene_data.have_furniture = int(
                        load_scene_data["Have_Furniture"]
                    )
                    now_scene_data.close_type = int(
                        load_scene_data["Close_Type"]
                    )
                    now_scene_data.room_area = int(load_scene_data["Room_Area"])
                    # 如果场景的图片项存在且不为空，则加载场景图片
                    if load_scene_data.get("Scene_Img"):
                        now_scene_data.scene_img = load_scene_data["Scene_Img"]
                    scene_tag_list = load_scene_data["SceneTag"]
                    if "|" not in scene_tag_list:
                        now_scene_data.scene_tag.append(scene_tag_list)
                    else:
                        scene_tag_list = scene_tag_list.split("|")
                        for scene_tag in scene_tag_list:
                            now_scene_data.scene_tag.append(scene_tag)
                    constant.scene_data[now_scene_data.scene_path] = (
                        now_scene_data
                    )
                    for scene_tag in now_scene_data.scene_tag:
                        constant.place_data.setdefault(scene_tag, [])
                        constant.place_data[scene_tag].append(
                            now_scene_data.scene_path
                        )
                elif now_file[0] == "Map":
                    now_map_data = game_type.Map()
                    now_map_data.map_path = get_map_system_path_str(
                        get_map_system_path_for_path(now_path, root)
                    )
                    with open(
                        os.path.join(data_path, "Map"), encoding="utf-8"
                    ) as now_read_file:
                        draw_data = now_read_file.read()
                        now_map_data.map_draw = get_print_map_data(draw_data)
                    load_map_data = json_handle.load_json(now_path)
                    now_map_data.map_name = get_text._(load_map_data["MapName"])
                    now_map_data.path_edge = load_map_data["PathEdge"]
                    now_map_data.sorted_path = get_sorted_map_path_data(
                        now_map_data.path_edge
                    )
                    constant.map_data[now_map_data.map_path] = now_map_data
        else:
            load_dir_now(now_path, root)


def get_map_system_path_for_path(
    now_path: str, map_root: str = map_data_path
) -> list[str]:
    """
    从地图文件路径获取游戏地图系统路径
    Keyword arguments:
    now_path -- 地图文件路径
    map_root -- 地图根目录路径
    Return arguments:
    list[str] -- 游戏地图路径
    """
    rel = os.path.relpath(
        os.path.dirname(os.path.abspath(now_path)),
        os.path.abspath(map_root),
    )
    return [] if rel == os.curdir else rel.split(os.sep)


def get_map_system_path_str(now_path: list[str]) -> str:
    """
    将游戏地图系统路径转换为字符串
    Keyword arguments:
    now_path -- 游戏地图路径
    Return arguments:
    str -- 地图路径字符串
    """
    return os.sep.join(now_path)


def get_print_map_data(map_draw: str) -> game_type.MapDraw:
    """
    获取绘制地图的富文本和按钮数据
    Keyword arguments:
    map_draw -- 绘制地图的原始数据
    Return arguments:
    game_type.MapDraw -- 地图绘制数据
    """
    map_y_list = map_draw.split("\n")
    map_draw_data = game_type.MapDraw()
    for map_x_list_id, _unused in enumerate(map_y_list):
        set_map_button = False
        map_x_list = map_y_list[map_x_list_id]
        now_draw_list = game_type.MapDrawLine()
        new_x_list = ""
        now_cmd = ""
        i = 0
        while i in range(len(map_x_list)):
            if not set_map_button and map_x_list[i : i + 11] != "<mapbutton>":
                new_x_list += map_x_list[i]
            elif not set_map_button and map_x_list[i : i + 11] == "<mapbutton>":
                # 如果当前不在设置地图按钮状态，并且检测到"<mapbutton>"标签
                i += 10  # 跳过"<mapbutton>"标签
                set_map_button = True  # 标记为开始设置地图按钮
                if len(new_x_list):
                    # 如果new_x_list不为空
                    now_style_list = rich_text.get_rich_text_print(
                        new_x_list, "standard"
                    )  # 获取富文本样式列表
                    new_x_list = rich_text.remove_rich_cache(
                        new_x_list
                    )  # 清除富文本缓存
                    # 确保 now_style_list 与 new_x_list 长度一致；若不足则用默认样式填充
                    if len(now_style_list) < len(new_x_list):
                        now_style_list.extend(
                            ["standard"]
                            * (len(new_x_list) - len(now_style_list))
                        )
                    while 1:
                        # 循环处理每个字符和对应的样式
                        if not len(new_x_list):
                            # 如果new_x_list为空，则跳出循环
                            break
                        now_rich_draw = (
                            game_type.MapDrawText()
                        )  # 创建一个新的富文本绘制对象
                        now_rich_draw.text = new_x_list[
                            0
                        ]  # 设置绘制文本为new_x_list的第一个字符
                        # 安全获取样式：若样式列表为空则回退为默认
                        now_rich_draw.style = (
                            now_style_list[0] if now_style_list else "standard"
                        )
                        if now_style_list:
                            now_style_list = now_style_list[
                                1:
                            ]  # 移除已处理的样式
                        new_x_list = new_x_list[1:]  # 移除已处理的字符
                        while 1:
                            # 循环添加相同样式的字符到now_rich_draw.text
                            if not len(new_x_list):
                                # 如果new_x_list为空，则跳出循环
                                break
                            # 若样式列表已耗尽或下一个样式不同则跳出
                            next_style = (
                                now_style_list[0]
                                if now_style_list
                                else "standard"
                            )
                            if next_style != now_rich_draw.style:
                                # 如果下一个字符的样式与当前不同，则跳出循环
                                break
                            now_rich_draw.text += new_x_list[
                                0
                            ]  # 添加字符到now_rich_draw.text
                            if now_style_list:
                                now_style_list = now_style_list[
                                    1:
                                ]  # 移除已处理的样式
                            new_x_list = new_x_list[1:]  # 移除已处理的字符
                        now_draw_list.draw_list.append(
                            now_rich_draw
                        )  # 将now_rich_draw添加到绘制列表中
                        now_draw_list.width += text_handle.get_text_index(
                            now_rich_draw.text
                        )  # 更新绘制列表的宽度
                    new_x_list = ""  # 清空new_x_list
            elif set_map_button and map_x_list[i : i + 12] != "</mapbutton>":
                now_cmd += map_x_list[i]
            else:
                set_map_button = False
                now_draw = game_type.MapDrawText()
                now_draw.text = now_cmd
                now_draw.is_button = True
                now_draw_list.draw_list.append(now_draw)
                now_draw_list.width += text_handle.get_text_index(now_cmd)
                now_cmd = ""
                i += 11
            i += 1
        if len(new_x_list):
            now_style_list = rich_text.get_rich_text_print(
                new_x_list, "standard"
            )
            new_x_list = rich_text.remove_rich_cache(new_x_list)
            # test_flag = True
            # if 'emoji' in now_style_list:
            #     test_flag = True
            #     print(f"debug 总：now_style_list = {now_style_list}")
            #     print(f"debug 总：new_x_list = {new_x_list}")
            # 保证样式列表长度不小于字符数，缺失则填充默认样式，避免索引错误
            if len(now_style_list) < len(new_x_list):
                now_style_list.extend(
                    ["standard"] * (len(new_x_list) - len(now_style_list))
                )
            while 1:
                if not len(new_x_list):
                    break
                now_rich_draw = game_type.MapDrawText()
                now_rich_draw.text = new_x_list[0]
                now_rich_draw.style = (
                    now_style_list[0] if now_style_list else "standard"
                )
                if now_style_list:
                    now_style_list = now_style_list[1:]
                new_x_list = new_x_list[1:]
                # if test_flag:
                #     print(f"debug now_rich_draw.style = {now_rich_draw.style}")
                while 1:
                    if not len(new_x_list):
                        break
                    next_style = (
                        now_style_list[0] if now_style_list else "standard"
                    )
                    if next_style != now_rich_draw.style:
                        break
                    now_rich_draw.text += new_x_list[0]
                    if now_style_list:
                        now_style_list = now_style_list[1:]
                    new_x_list = new_x_list[1:]
                    # if test_flag:
                    #     print(f"debug 分：now_rich_draw.text = {now_rich_draw.text}")
                    #     print(f"debug 分：now_style_list = {now_style_list}")
                    #     print(f"debug 分：new_x_list = {new_x_list}")
                now_draw_list.draw_list.append(now_rich_draw)
                now_draw_list.width += text_handle.get_text_index(
                    now_rich_draw.text
                )
        # 移除行尾空格并重新计算宽度
        _trim_map_line_trailing_spaces(now_draw_list)
        map_draw_data.draw_text.append(now_draw_list)
    # 规范化行首空格：找出最小行首空格数，然后每行都减去这个值
    _normalize_map_leading_spaces(map_draw_data)
    # 计算所有行的最大宽度，用于居中显示
    for line in map_draw_data.draw_text:
        if line.width > map_draw_data.max_width:
            map_draw_data.max_width = line.width
    return map_draw_data


def _trim_map_line_trailing_spaces(map_line: game_type.MapDrawLine) -> None:
    """移除地图行末尾多余的空格并同步宽度"""
    if not map_line or not map_line.draw_list:
        map_line.width = 0
        return

    # 逆序裁剪尾随空格
    while map_line.draw_list:
        last_item = map_line.draw_list[-1]
        text = getattr(last_item, "text", "")
        if not text:
            map_line.draw_list.pop()
            continue

        trimmed = text.rstrip()
        if trimmed == text:
            break

        if trimmed:
            last_item.text = trimmed
            break
        map_line.draw_list.pop()

    # 重新计算行宽
    width = 0
    for item in map_line.draw_list:
        text = getattr(item, "text", "")
        if not text:
            continue
        width += text_handle.get_text_index(text)
    map_line.width = width


def _normalize_map_leading_spaces(map_draw_data: game_type.MapDraw) -> None:
    """
    规范化地图行首空格：找出所有非空行中最小的行首空格数，然后每行都减去这个值
    这样可以保持行与行之间的相对对齐关系，同时消除不必要的公共前缀空格
    """
    if not map_draw_data or not map_draw_data.draw_text:
        return

    # 计算每行的行首空格数
    leading_spaces_list = []
    for line in map_draw_data.draw_text:
        if not line.draw_list:
            # 空行，跳过
            continue
        first_item = line.draw_list[0]
        text = getattr(first_item, "text", "")
        if not text:
            leading_spaces_list.append(0)
            continue
        # 计算行首空格数
        stripped = text.lstrip(" ")
        leading_spaces = len(text) - len(stripped)
        leading_spaces_list.append(leading_spaces)

    if not leading_spaces_list:
        return

    # 找出最小的行首空格数
    min_leading = min(leading_spaces_list)

    if min_leading <= 0:
        # 没有公共前缀空格需要移除
        return

    # 每行都减去最小行首空格数
    for line in map_draw_data.draw_text:
        if not line.draw_list:
            continue
        first_item = line.draw_list[0]
        text = getattr(first_item, "text", "")
        if not text:
            continue
        # 移除行首的min_leading个空格
        if len(text) >= min_leading and text[:min_leading] == " " * min_leading:
            first_item.text = text[min_leading:]
            # 如果移除后为空，则删除这个绘制对象
            if not first_item.text and not getattr(
                first_item, "is_button", False
            ):
                line.draw_list.pop(0)

        # 重新计算行宽
        width = 0
        for item in line.draw_list:
            item_text = getattr(item, "text", "")
            if item_text:
                width += text_handle.get_text_index(item_text)
        line.width = width


def _pad_map_lines_to_max_width(map_draw_data: game_type.MapDraw) -> None:
    """
    为每行添加填充空格使其达到max_width
    这样可以确保各行渲染宽度一致，解决对齐问题
    """
    if not map_draw_data or not map_draw_data.draw_text:
        return

    max_width = map_draw_data.max_width
    if max_width <= 0:
        return

    for line in map_draw_data.draw_text:
        if line.width >= max_width:
            continue

        # 计算需要添加的空格数
        padding_needed = max_width - line.width
        if padding_needed <= 0:
            continue

        # 创建填充空格的绘制对象
        padding_draw = game_type.MapDrawText()
        padding_draw.text = " " * padding_needed
        padding_draw.style = "standard"

        # 添加到行末
        line.draw_list.append(padding_draw)
        line.width = max_width


def get_sorted_map_path_data(
    map_data: dict[str, dict[str, int]],
) -> dict[str, dict[str, game_type.TargetPath]]:
    """
    获取地图下各节点到目标节点的最短路径数据
    Keyword arguments:
    map_data -- 地图节点数据 当前节点:可通行节点:所需时间
    Return arguments:
    Dict[int,Dict[int,game_type.TargetPath]] -- 最短路径数据 当前节点:目标节点:路径对象
    """
    sorted_path_data: dict[str, dict[str, game_type.TargetPath]] = {}
    for node in map_data:
        node_path = dijkstra.dijkstra(map_data, node)
        sorted_path_data.setdefault(node, {})
        for target_id in node_path:
            target = node_path[target_id]
            target_path = game_type.TargetPath()
            target_path.path = target.path[1:]
            target_path.time = target.path_times[1:]
            sorted_path_data[node][target.node_id] = target_path
    return sorted_path_data
