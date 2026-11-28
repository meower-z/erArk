"""
隐奸信息栏界面面板模块，提供隐奸状态信息栏类 See_Hidden_Sex_InfoPanel。
"""

from types import FunctionType
from Script.UI.Moudle import draw
from Script.Core import get_text
from Script.Config import game_config
from Script.Modules.gameplay_resolution import dirty_queries
from Script.Modules.gameplay_resolution import hidden_sex_service
from Script.Modules.domains import activity, flags, h_state, identity

panel_info_data: dict[str, object] = {}

_: FunctionType = get_text._
""" 翻译api """

line_feed = draw.NormalDraw()
""" 换行绘制对象 """
line_feed.text = "\n"
line_feed.width = 1


class See_Hidden_Sex_InfoPanel:
    """
    显示隐奸栏数据面板对象
    Keyword arguments:
    character_id -- 角色id
    width -- 绘制宽度
    column -- 每行状态最大个数
    type_number -- 显示的状态类型
    """

    def __init__(
        self,
        character_id: int,
        width: int,
        column: int,
        type_number: int,
        center_status: bool = True,
    ) -> None:
        """初始化绘制对象"""
        self.character_id = character_id
        """ 要绘制的角色id """
        self.width = width
        """ 面板最大宽度 """
        self.column = column
        """ 每行状态最大个数 """
        self.draw_list: list = []
        """ 绘制的文本列表 """
        self.return_list: list[str] = []
        """ 当前面板监听的按钮列表 """
        self.center_status: bool = center_status
        """ 居中绘制状态文本 """
        self.type_number = type_number
        """ 显示的状态类型 """

        type_line = draw.LittleTitleLineDraw(_("隐奸"), width, ":")
        # print("type_data.name :",type_data.name)
        text_draw = draw.NormalDraw()

        all_text = ""

        # 被发现文本
        now_dregree = h_state.get(0, "hidden_sex_discovery_dregree")
        # 根据隐蔽程度数值判断状态文本
        __, hidden_text = hidden_sex_service.get_hidden_level(now_dregree)
        all_text += _(" 隐蔽程度：{0}").format(hidden_text)

        # 携带模式文本
        if flags.get(0, "hidden_sex_mode") == 5:
            carry_target_data = identity.of(activity.target(0))
            all_text += _(" 正把{0}藏在衣服下抱着行动").format(
                carry_target_data.name
            )

        # 阴茎文本
        insert_chara_id = dirty_queries.get_inserted_character_id()
        if insert_chara_id != 0:
            insert_character_data = identity.of(insert_chara_id)
            chara_name = insert_character_data.name
            insert_text = " "
            # 显示阴茎位置的文本
            now_position_index = h_state.get(insert_chara_id, "insert_position")
            position_text_cid = f"阴茎位置{str(now_position_index)}"
            insert_position_text = game_config.ui_text_data["h_state"][
                position_text_cid
            ]
            sex_position_index = h_state.get(0, "current_sex_position")
            # 如果是阴茎位置为阴道、子宫、后穴、尿道，且博士有体位数据，则显示性交姿势
            if now_position_index in {6, 7, 8, 9} and sex_position_index != -1:
                sex_position_text_cid = f"体位{str(sex_position_index)}"
                sex_position_text = game_config.ui_text_data["h_state"][
                    sex_position_text_cid
                ]
                insert_text += _("悄悄地以{0}对{1}").format(
                    sex_position_text, chara_name
                )
            # 否则为侍奉
            else:
                insert_text += _("{0}正在偷偷给你").format(chara_name)
            insert_text += insert_position_text
            all_text += insert_text

        # 如果文本不为空，则加入到绘制列表中
        if all_text != "":
            all_text = all_text + "\n"
            self.draw_list.append(type_line)
        text_draw.text = all_text
        self.draw_list.append(text_draw)

    def draw(self) -> None:
        """绘制面板"""
        for label in self.draw_list:
            if isinstance(label, list):
                for value in label:
                    value.draw()
                line_feed.draw()
            else:
                label.draw()
