"""查看角色图片列表的绘制对象与按钮"""

from types import FunctionType
from Script.UI.Moudle import draw, view
from Script.Core import get_text, io_init, text_handle
from Script.Design import handle_premise, cross_section_image, character_image
from Script.Modules.tk_ui import player_pick
from Script.Modules.domains import activity
from Script.Modules.domains import identity

_: FunctionType = get_text._
""" 翻译api """
line_feed = draw.NormalDraw()
""" 换行绘制对象 """
line_feed.text = "\n"
line_feed.width = 1


class CharacterImageListDraw:
    """
    查看角色图片列表
    Keyword arguments:
    width -- 绘制宽度
    character_list -- 绘制的角色列表
    """

    def __init__(self, width: int, character_list: list[int]) -> None:
        """初始化绘制对象"""
        self.width: int = width
        """ 最大绘制宽度 """
        self.character_list: list[int] = character_list
        """ 绘制的角色列表 """
        self.return_list: list[str] = []
        """ 返回的按钮列表 """

    def draw(self) -> None:
        """绘制列表"""
        head_width = len(self.character_list) * 16
        head_width = min(head_width, 160)  # 最多修正十个人
        center_fix = text_handle.align("*" * head_width, "center", 1, 1)
        fix_draw = draw.NormalDraw()
        # fix_draw.width = self.width
        fix_draw.text = center_fix
        fix_draw.draw()
        self.return_list = []

        # 优先绘制当前交互对象
        if len(self.character_list):
            text_draw = draw.NormalDraw()
            text_draw.text = "▷ "
            text_draw.draw()

            # 绘制交互对象
            target_id = activity.target(0)
            if target_id != 0:
                character_data = identity.of(target_id)
                image_name = character_image.find_character_image_name(
                    target_id
                )
                draw.ImageDraw(image_name, tooltip=character_data.name).draw()

            # H状态下，且玩家开启了腔内透视
            if (
                handle_premise.handle_is_h(0)
                and handle_premise.handle_intermediate_penetrating_vision(0)
                and handle_premise.handle_penetrating_vision_on(0)
            ):
                text_draw.text = "    "
                text_draw.draw()
                cross_section_image.draw_cross_section_image()
                text_draw.text = "  "
                text_draw.draw()

            text_draw = draw.NormalDraw()
            text_draw.text = " ◁ "
            text_draw.draw()

        # 超过10人，则只绘制10个
        if len(self.character_list) <= 10:
            npc_darw_list = self.character_list
        else:
            # 修正超过数据范围的起始点
            if view.npc_image_index >= len(self.character_list):
                view.npc_image_index = len(self.character_list) - 1
            start_index = view.npc_image_index
            npc_darw_list = self.character_list[
                start_index : min((10 + start_index), len(self.character_list))
            ]
            # print(f"debug npc_darw_list = {npc_darw_list}")

        # 绘制非交互对象
        for now_character in npc_darw_list:
            if now_character == activity.target(0):
                continue
            now_draw = CharacterImageButton(now_character, self.width)
            now_draw.draw()
            space_draw = draw.NormalDraw()
            space_draw.width = 1
            space_draw.text = " "
            space_draw.draw()
            self.return_list.append(now_draw.return_text)

        # 绘制下一页按钮
        if len(self.character_list) > 10:
            now_button = draw.CenterButton(
                "[下一页]",
                "下一页",
                8,
                cmd_func=self.next_page,
            )
            now_button.draw()
            self.return_list.append(now_button.return_text)
            next_start = (
                view.npc_image_index + 10
                if view.npc_image_index + 10 < len(self.character_list)
                else 0
            )
            next_slice = self.character_list[
                next_start : min(next_start + 10, len(self.character_list))
            ]
            next_assets = [
                character_image.find_character_image_name(cid)
                for cid in next_slice
            ]
            io_init.preload_images(next_assets)

    def next_page(self) -> None:
        """跳到下一页"""
        if view.npc_image_index + 10 <= len(self.character_list):
            view.npc_image_index += 10
        else:
            view.npc_image_index = 0


class CharacterImageButton:
    """
    角色图片按钮
    Keyword arguments:
    character_id -- 角色id
    width -- 绘制宽度
    """

    def __init__(self, character_id: int, width: int) -> None:
        """初始化绘制对象"""
        self.character_id: int = character_id
        """ 角色id """
        self.width: int = width
        """ 绘制宽度 """
        self.return_text = ""
        """ 返回的按钮 """

    def draw(self) -> None:
        """绘制图片对象"""
        character_data: identity.Identity = identity.of(self.character_id)
        # print(f"debug {character_data.name} = {character_data.relationship.father_id}")
        image_name = character_image.find_character_image_name(
            self.character_id
        )
        now_draw = draw.ImageButton(
            image_name,
            character_data.name + "头像",
            self.width,
            self.change_target,
            tooltip=character_data.name,
        )
        now_draw.draw()
        self.return_text = character_data.name + "头像"

    def change_target(self) -> None:
        """改变玩家当前交互对象"""
        if not self.character_id:
            return
        with player_pick.drafting("portrait target"):
            activity.set_target(0, self.character_id)
