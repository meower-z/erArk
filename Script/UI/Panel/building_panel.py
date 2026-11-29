"""基建界面面板"""

from types import FunctionType
from Script.Core import get_text, flow_handle, constant
from Script.UI.Moudle import draw, view
from Script.Modules.domains import economy, facility, power_supply, warehouse
from Script.Modules.gameplay_resolution import building_service
from Script.Config import game_config, normal_config

_: FunctionType = get_text._
""" 翻译api """
line_feed = draw.NormalDraw()
""" 换行绘制对象 """
line_feed.text = "\n"
line_feed.width = 1
window_width: int = normal_config.config_normal.text_width
""" 窗体宽度 """


class Building_Panel:
    """
    用于显示基建界面面板对象
    Keyword arguments:
    width -- 绘制宽度
    """

    def __init__(self, width: int) -> None:
        """初始化绘制对象"""
        self.width: int = width
        """ 绘制的最大宽度 """
        self.now_panel = _("区块总览")
        """ 当前绘制的页面 """
        self.draw_list: list[draw.Drawable] = []
        """ 绘制的文本列表 """

    def draw(self) -> None:
        """绘制对象"""

        title_text = _("基建系统")
        building_type_list = [_("区块总览"), _("单独设施")]

        title_draw = draw.TitleLineDraw(title_text, self.width)
        while 1:
            return_list = []
            title_draw.draw()
            power_consumption = power_supply.power_consumption()
            power_generation = power_supply.power_generation()

            # 绘制主面板
            now_draw: draw.CenterDraw | draw.CenterButton
            for building_type in building_type_list:
                if building_type == self.now_panel:
                    now_draw = draw.CenterDraw()
                    now_draw.text = f"[{building_type}]"
                    now_draw.style = "onbutton"
                    now_draw.width = int(self.width / len(building_type_list))
                    now_draw.draw()
                else:
                    now_draw = draw.CenterButton(
                        f"[{building_type}]",
                        f"\n{building_type}",
                        int(self.width / len(building_type_list)),
                        cmd_func=self.change_panel,
                        args=(building_type,),
                    )
                    now_draw.draw()
                    return_list.append(now_draw.return_text)
            line_feed.draw()
            line = draw.LineDraw("+", self.width)
            line.draw()

            resouce_draw = draw.NormalDraw()
            resouce_text = _("\n当前资源情况：")
            resouce_text += _("  当前理论用电量: {0} / 理论供电量:{1}").format(
                power_consumption, power_generation
            )
            money = str(warehouse.amount(1))
            resouce_text += _("\n  当前龙门币数量    ：{0}\n").format(money)

            resouce_draw.text = resouce_text
            resouce_draw.width = self.width
            resouce_draw.draw()

            facility_draw = draw.NormalDraw()
            facility_text = _("\n当前设施情况：")
            facility_draw.text = facility_text
            facility_draw.width = self.width
            facility_draw.draw()

            # 开始区块总览信息
            building_draw_list: list[draw.Drawable] = [line_feed]

            # 遍历全设施
            for all_cid in game_config.config_facility:
                facility_data = game_config.config_facility[all_cid]
                # 总览显示大区块，其他则显示在单独设施中
                if (
                    self.now_panel == _("区块总览") and facility_data.type == -1
                ) or (self.now_panel == _("单独设施") and facility_data.type != -1):

                    # 获取该区块的一系列信息
                    facility_name = facility_data.name
                    now_level = str(facility.level(all_cid))
                    facility_cid = game_config.config_facility_effect_data[
                        facility_name
                    ][int(now_level)]
                    facility_power_use = str(
                        game_config.config_facility_effect[
                            facility_cid
                        ].power_use
                    )
                    facility_info = facility_data.info

                    # 发电站单独显示供电
                    if all_cid == 1:
                        info_head = (
                            f"{facility_name.ljust(5,'　')} (lv{now_level})"
                        )
                        info_head += _(" (供电:{0})").format(power_generation)
                    else:
                        info_head = (
                            f"{facility_name.ljust(5,'　')} (lv{now_level})"
                        )
                        info_head += _(" (耗电:{0})").format(facility_power_use)
                    building_text = f"  {info_head}：{facility_info}"

                    # 绘制升级用的按钮
                    button_building_draw = draw.LeftButton(
                        _(building_text),
                        _(facility_name),
                        self.width,
                        cmd_func=self.level_up_info,
                        args=(facility_cid,),
                    )
                    return_list.append(button_building_draw.return_text)
                    building_draw_list.append(button_building_draw)
                    building_draw_list.append(line_feed)

            self.draw_list = []
            """ 绘制的文本列表 """
            self.draw_list.extend(building_draw_list)

            for label in self.draw_list:
                if isinstance(label, list):
                    for value in label:
                        value.draw()
                    line_feed.draw()
                else:
                    label.draw()

            line_feed.draw()
            back_draw = draw.CenterButton(_("[返回]"), _("返回"), window_width)
            back_draw.draw()
            return_list.append(back_draw.return_text)
            yrn = flow_handle.askfor_all(return_list)
            if yrn == back_draw.return_text:
                view.now_panel_id = constant.Panel.IN_SCENE
                break

    def change_panel(self, building_type: str) -> None:
        """
        切换当前面板显示
        Keyword arguments:
        building_type -- 要切换的面板类型
        """

        self.now_panel = building_type

    def level_up_info(self, facility_cid: int) -> None:
        """
        显示建筑升级的详细信息
        Keyword arguments:
        facility_cid -- 建筑效果编号
        """
        power_consumption = power_supply.power_consumption()
        power_generation = power_supply.power_generation()

        while 1:
            return_list = []
            line = draw.LineDraw("-", self.width)
            line.draw()

            # 如果等级不是5级则显示具体信息
            info_draw = draw.NormalDraw()
            facility_data_now = game_config.config_facility_effect[facility_cid]
            blocked = building_service.blockers(facility_cid)
            if building_service.Blocker.MAX_LEVEL not in blocked:
                facility_data_next = game_config.config_facility_effect[
                    facility_cid + 1
                ]
                info_draw.text = f"\n{facility_data_now.name}："
                info_draw.text += _(
                    "\n  当前等级：{0}，当前耗电量:{1}，当前效果：{2}"
                ).format(
                    facility_data_now.level,
                    facility_data_now.power_use,
                    facility_data_now.info,
                )
                info_draw.text += _(
                    "\n  下一等级：{0}，下一等级耗电量:{1}，下一等级效果：{2}"
                ).format(
                    facility_data_next.level,
                    facility_data_next.power_use,
                    facility_data_next.info,
                )
                info_draw.text += _("\n  升级需要的龙门币：{0}\n").format(
                    facility_data_next.money_use
                )
                info_draw.width = self.width
                info_draw.draw()

                # 最后展示资源情况
                resouce_draw = draw.NormalDraw()
                resouce_text = _("\n当前资源情况：")
                resouce_text += _(
                    "  当前理论用电量: {0} / 理论供电量:{1}"
                ).format(power_consumption, power_generation)
                money = str(warehouse.amount(1))
                resouce_text += _("\n  当前龙门币数量    ：{0}\n").format(money)

                resouce_draw.text = resouce_text
                resouce_draw.width = self.width
                resouce_draw.draw()

                reasons = {
                    building_service.Blocker.NO_MONEY: _(
                        "\n  升级所需龙门币不足"
                    ),
                    building_service.Blocker.NEEDS_CENTER: _(
                        "\n  升级需要更高的控制中枢等级"
                    ),
                }
                up_info_draw = draw.NormalDraw()
                up_info_draw.text = _("当前无法升级：")
                for blocker in blocked:
                    up_info_draw.text += reasons[blocker]
                up_info_draw.width = self.width

                if not blocked:
                    now_draw = draw.CenterButton(
                        _("【升级】"),
                        _("\n【升级】"),
                        int(self.width / 10),
                        cmd_func=self.level_up,
                        args=(facility_cid,),
                    )
                    now_draw.draw()
                    return_list.append(now_draw.return_text)
                else:
                    up_info_draw.draw()
                line_feed.draw()

            else:
                info_draw.text = _("\n  当前建筑已是最高级\n\n")
                info_draw.width = self.width
                info_draw.draw()

            # 区块子建筑建设
            button_draw = draw.CenterButton(
                _("【修建】"), _("\n【修建】"), int(self.width / 5)
            )
            # 贸易区
            if facility_cid in [111, 112, 113, 114, 115]:
                trade_draw = draw.NormalDraw()
                # 可修建的设施类型
                trade_draw_text = _("\n当前可修建的设施类型：")
                if facility_cid >= 111:
                    trade_draw_text += _("餐馆")
                if facility_cid >= 113:
                    trade_draw_text += _("、娱乐设施")
                if facility_cid >= 114:
                    trade_draw_text += _("、酒店")
                trade_draw_text += "\n"
                # 如果已经是最高级
                if facility_cid == 115:
                    trade_draw_text += _("区块已是最高级，已自动修建所有设施")
                else:
                    # 已修建的设施
                    trade_draw_text += _("已修建的设施：")
                    trade_draw_text += f"({len(economy.shops_open())}/{facility_data_now.effect})："
                    for name in economy.shops_open():
                        trade_draw_text += f"  {name}"
                trade_draw.text = trade_draw_text
                trade_draw.width = self.width
                trade_draw.draw()
                line_feed.draw()
                if building_service.can_build_shop():
                    button_draw = draw.CenterButton(
                        _("【修建】"),
                        _("\n【修建】"),
                        int(self.width / 5),
                        cmd_func=self.build_trade_sub_panel,
                        args=(facility_cid,),
                    )
                    button_draw.draw()
                    return_list.append(button_draw.return_text)
                line_feed.draw()

            line_feed.draw()
            back_draw = draw.CenterButton(_("[返回]"), _("返回"), window_width)
            back_draw.draw()
            return_list.append(back_draw.return_text)
            yrn = flow_handle.askfor_all(return_list)
            if yrn in return_list and yrn != button_draw.return_text:
                break

    def level_up(self, facility_cid: int) -> None:
        """
        调用 building_service.level_up 执行设施升级，成功时绘制升级完成提示并等待确认。
        升级被阻断时直接返回，不绘制提示。
        Keyword arguments:
        facility_cid -- int，当前等级对应的设施效果编号
        Return arguments:
        None -- 无返回值，成功时输出升级提示
        """
        done = building_service.level_up(facility_cid)
        if done.blockers:
            return
        line = draw.LineDraw("-", self.width)
        line.draw()
        info_draw = draw.WaitDraw()
        info_draw.text = _("\n{0}提升到{1}级了！\n").format(
            done.name, str(done.level)
        )
        info_draw.width = self.width
        info_draw.draw()

    def build_trade_sub_panel(self, facility_cid: int) -> None:
        """
        读取 building_service.buildable_shops() 列出贸易区当前可修建的子设施按钮，
        每 6 个按钮换行，选中后进入 sure_build_trade 修建确认界面。
        Keyword arguments:
        facility_cid -- int，贸易区当前的设施效果编号，仅用于拼接按钮前缀文本
        Return arguments:
        None -- 无返回值，等待玩家选择子设施或返回
        """
        while 1:
            return_list = []
            line = draw.LineDraw("-", self.width)
            line.draw()

            draw_count = 0
            for facility_open_cid in building_service.buildable_shops():
                open_data = game_config.config_facility_open[facility_open_cid]
                now_draw = draw.LeftButton(
                    f"[{facility_cid}]{open_data.name}",
                    f"\n{open_data.name}",
                    int(self.width / 6),
                    cmd_func=self.sure_build_trade,
                    args=(facility_open_cid,),
                )
                now_draw.draw()
                return_list.append(now_draw.return_text)
                draw_count += 1
                if draw_count % 6 == 0:
                    line_feed.draw()

            line_feed.draw()
            back_draw = draw.CenterButton(_("[返回]"), _("返回"), window_width)
            back_draw.draw()
            return_list.append(back_draw.return_text)
            yrn = flow_handle.askfor_all(return_list)
            if yrn == back_draw.return_text or yrn in return_list:
                break

    def sure_build_trade(self, facility_open_cid: int) -> None:
        """
        确定是否要升级设施
        Keyword arguments:
        facility_cid -- 建筑效果编号
        """
        open_data = game_config.config_facility_open[facility_open_cid]
        while 1:
            return_list = []
            line = draw.LineDraw("-", self.width)
            line.draw()

            info_draw = draw.NormalDraw()
            info_draw.text = _("\n是否要修建{0}？").format(open_data.name)
            info_draw.width = self.width
            info_draw.draw()

            line_feed.draw()
            line_feed.draw()

            button_draw = draw.CenterButton(
                _("【确定】"),
                _("\n【确定】"),
                int(int(self.width / 5)),
                cmd_func=self.build_trade,
                args=(facility_open_cid,),
            )
            button_draw.draw()
            return_list.append(button_draw.return_text)
            line_feed.draw()

            back_draw = draw.CenterButton(_("[返回]"), _("返回"), window_width)
            back_draw.draw()
            return_list.append(back_draw.return_text)
            yrn = flow_handle.askfor_all(return_list)
            if yrn == back_draw.return_text or yrn in return_list:
                break

    def build_trade(self, facility_open_cid: int) -> None:
        """
        调用 building_service.build_trade 修建指定贸易区子设施，成功时绘制完成提示并等待确认。
        修建未执行时直接返回，不绘制提示。
        Keyword arguments:
        facility_open_cid -- int，子设施在 config_facility_open 中的开放编号
        Return arguments:
        None -- 无返回值，成功时输出修建完成提示
        """
        done = building_service.build_trade(facility_open_cid)
        if not done.built:
            return
        line = draw.LineDraw("-", self.width)
        line.draw()
        info_draw = draw.WaitDraw()
        info_draw.text = _("\n{0}修建完成！\n").format(done.name)
        info_draw.width = self.width
        info_draw.draw()
