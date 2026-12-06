"""
按角色的心情、裸体、胸部、膨腹状态与女儿的种族，查找角色立绘的图片名
"""

import functools
import itertools
from types import FunctionType
from Script.Core import get_text, image_catalog
from Script.Config import game_config
from Script.Design import handle_premise
from Script.Modules.domains import relations
from Script.Modules.domains import identity

_: FunctionType = get_text._  # 翻译api
_DEFAULT_TRANSLATOR: FunctionType = _
_CACHE_MAXSIZE = 1024
_catalog_signature_cache: tuple[int, int, int, int] | None = None
_revert_signature_cache: tuple[int, int, int] | None = None


def clear_cache() -> None:
    """清空立绘差分解析缓存与反向翻译缓存。参数：无；返回：None。"""
    global _catalog_signature_cache, _revert_signature_cache
    _resolve_portrait_cached.cache_clear()
    _revert_translation_cached.cache_clear()
    _catalog_signature_cache = None
    _revert_signature_cache = None


def _catalog_signature() -> tuple[int, int, int, int]:
    return (
        id(image_catalog.image_path_data),
        len(image_catalog.image_path_data),
        id(image_catalog.image_data_index_by_chara),
        len(image_catalog.image_data_index_by_chara),
    )


def _active_translator() -> FunctionType:
    return _ if _ is not _DEFAULT_TRANSLATOR else get_text._


@functools.lru_cache(maxsize=_CACHE_MAXSIZE)
def _revert_translation_cached(text: str) -> str:
    return _active_translator()(text, revert_translation=True)


def _revert_translation(text: str) -> str:
    global _revert_signature_cache
    translator = _active_translator()
    sig = (
        id(translator),
        id(get_text.translation_dict),
        len(get_text.translation_dict),
    )
    if sig != _revert_signature_cache:
        _revert_translation_cached.cache_clear()
        _revert_signature_cache = sig
    return _revert_translation_cached(text)


def _resolve_portrait_uncached(
    base_name: str,
    naked_diff: str,
    chest_diff: str,
    big_belly_diff: str,
    emotion_diff: str,
) -> str:
    """按裸体、胸部、膨腹、心情优先度枚举差分子集并在图片索引中匹配最佳立绘名。"""
    image_paths = image_catalog.image_path_data
    base_chara_key = base_name.split("_")[0]
    if base_chara_key in image_catalog.image_data_index_by_chara:
        active_diff_list = [
            diff
            for diff in (naked_diff, chest_diff, big_belly_diff, emotion_diff)
            if diff != ""
        ]
        for keep_count in range(len(active_diff_list), -1, -1):
            for index_group in itertools.combinations(
                range(len(active_diff_list)), keep_count
            ):
                candidate = base_name + "".join(
                    active_diff_list[i] for i in index_group
                )
                if candidate in image_paths:
                    return candidate
                half_candidate = f"{candidate}_半身"
                if half_candidate in image_paths:
                    return half_candidate
                if naked_diff != "" and naked_diff in candidate:
                    candidate_alt = candidate.replace(
                        naked_diff,
                        "_半裸" if naked_diff == "_全裸" else "_全裸",
                    )
                    if candidate_alt in image_paths:
                        return candidate_alt
                    half_alt = f"{candidate_alt}_半身"
                    if half_alt in image_paths:
                        return half_alt

    if base_name in image_paths:
        return base_name
    half_body_name = f"{base_name}_半身"
    if half_body_name in image_paths:
        return half_body_name
    return base_name


@functools.lru_cache(maxsize=_CACHE_MAXSIZE)
def _resolve_portrait_cached(
    base_name: str,
    naked_diff: str,
    chest_diff: str,
    big_belly_diff: str,
    emotion_diff: str,
) -> str:
    return _resolve_portrait_uncached(
        base_name, naked_diff, chest_diff, big_belly_diff, emotion_diff
    )


def _resolve_portrait(
    base_name: str,
    naked_diff: str,
    chest_diff: str,
    big_belly_diff: str,
    emotion_diff: str,
) -> str:
    global _catalog_signature_cache
    sig = _catalog_signature()
    if sig != _catalog_signature_cache:
        _resolve_portrait_cached.cache_clear()
        _catalog_signature_cache = sig
    return _resolve_portrait_cached(
        base_name, naked_diff, chest_diff, big_belly_diff, emotion_diff
    )


def find_character_image_name(character_id: int) -> str:
    """
    查找角色图片名称。
    参数:
      character_id (int): 角色id。
    返回:
      str: 最终选中的角色图片名称。
    功能描述:
      根据角色当前状态构造所有可能差分组合，并按差分优先度依次尝试匹配完全符合的图片名，
      若无符合项则返回原始立绘。
    """
    character_data: identity.Identity = identity.of(character_id)
    # 判断是否为女儿（特殊角色）
    if relations.father_id(character_id) == 0:
        # 没有同名立绘与种族女儿图时的立绘名，图片索引里没有它，女儿不显示立绘
        character_image_name = "女儿_1"
        # 优先选择自己的同名图片（兼容扁平命名与半身图层命名）
        if (
            character_data.name in image_catalog.image_path_data
            or f"{character_data.name}_半身" in image_catalog.image_path_data
        ):
            character_image_name = _revert_translation(character_data.name)
        # 其次选择自己所属种族的女儿图片
        else:
            race_image_name = find_daughter_race_image_name(character_data)
            if race_image_name != "":
                character_image_name = race_image_name
    # 非女儿的正常干员角色
    else:
        character_image_name = _revert_translation(character_data.name)
    base_name = character_image_name

    # 调用各差分判断，得到各差分字符串
    naked_diff: str = naked_judge(character_id)
    chest_diff: str = chest_judge(character_id)
    big_belly_diff: str = big_belly_judge(character_id)
    emotion_diff: str = emotion_judge(character_id)
    return _resolve_portrait(
        base_name, naked_diff, chest_diff, big_belly_diff, emotion_diff
    )


def find_daughter_race_image_name(character_data: identity.Identity) -> str:
    """
    查找女儿所属种族的专用立绘名。
    参数:
      character_data (identity.Identity): 女儿的角色数据。
    返回:
      str: 种族女儿图的底图名（如"女儿_丰蹄"），该种族没有对应图片时返回空字符串。
    功能描述:
      按角色种族名在图片索引中查找"女儿_{种族名}"，兼容扁平命名与半身/全身图层命名；
      种族名含"/"时（如"卡特斯/奇美拉"）再拆开逐个尝试，因为文件名中不能包含"/"。
    """
    race_data = game_config.config_race.get(character_data.race)
    if race_data is None:
        return ""
    # 种族名在载入时已被翻译，需还原为中文原文才能对上图片文件名
    race_name = _revert_translation(race_data.name)
    # 先尝试完整种族名，再尝试拆分后的各个子种族名
    race_name_list = [race_name]
    if "/" in race_name:
        race_name_list += [name for name in race_name.split("/") if name != ""]
    for now_race_name in race_name_list:
        image_name = f"女儿_{now_race_name}"
        # 扁平命名、半身图层、全身图层任一存在即视为该种族有女儿图
        for layer_name in (
            image_name,
            f"{image_name}_半身",
            f"{image_name}_全身",
        ):
            if layer_name in image_catalog.image_path_data:
                return image_name
    return ""


def emotion_judge(character_id: int) -> str:
    """
    判断角色心情状态。
    参数:
      character_id (int): 角色id。
    返回:
      str: 根据角色心情返回对应的差分后缀，否则返回空字符串。
    """
    image_name = ""
    if handle_premise.handle_good_mood(character_id):
        image_name += "_愉快"
    elif handle_premise.handle_bad_mood(character_id):
        image_name += "_不爽"
    elif handle_premise.handle_angry_mood(character_id):
        image_name += "_愤怒"
    return image_name


def naked_judge(character_id: int) -> str:
    """
    判断角色裸体状态。
    参数:
      character_id (int): 角色id。
    返回:
      str: 若符合裸体状态返回差分后缀（全裸或半裸），否则返回空字符串。
    """
    image_name = ""
    if handle_premise.handle_cloth_off(character_id):
        image_name += "_全裸"
    elif handle_premise.handle_cloth_most_off(character_id):
        image_name += "_半裸"
    elif handle_premise.handle_not_wear_in_up(
        character_id
    ) and handle_premise.handle_not_wear_bra(character_id):
        image_name += "_半裸"
    return image_name


def chest_judge(character_id: int) -> str:
    """
    判断角色胸部状态。
    参数:
      character_id (int): 角色id。
    返回:
      str: 返回对应的胸部差分后缀（绝壁、贫乳、普乳、巨乳或爆乳），否则返回空字符串。
    """
    image_name = ""
    if handle_premise.handle_self_chest_is_cliff(character_id):
        image_name += "_绝壁"
    elif handle_premise.handle_self_chest_is_small(character_id):
        image_name += "_贫乳"
    elif handle_premise.handle_self_chest_is_normal(character_id):
        image_name += "_普乳"
    elif handle_premise.handle_self_chest_is_big(character_id):
        image_name += "_巨乳"
    elif handle_premise.handle_self_chest_is_super(character_id):
        image_name += "_爆乳"
    return image_name


def big_belly_judge(character_id: int) -> str:
    """
    判断角色膨腹状态。
    参数:
      character_id (int): 角色id。
    返回:
      str: 若符合膨腹状态返回对应的差分后缀，否则返回空字符串。
    """
    image_name = ""
    if handle_premise.handle_parturient_1(character_id):
        image_name += "_大膨腹"
    elif handle_premise.handle_inflation_1(character_id):
        image_name += "_膨腹"
    elif handle_premise.handle_cumflation_1(character_id):
        image_name += "_膨腹"
    return image_name
