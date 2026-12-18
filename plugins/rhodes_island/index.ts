import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { SCHEDULES } from "@erark/plugin-schedule";
import { STAMINA_ROOMS } from "@erark/plugin-stamina";
import { CHARACTERS, PLAYER_START, ROOMS, worldPlugin } from "@erark/plugin-world";

export const rhodesIslandPlugin: PluginDef = definePlugin({
  id: "rhodes_island",
  requires: [worldPlugin],
  contributions: [
    contribute(PLAYER_START, "rhodes_island.start", { name: "博士", startRoom: "dorm" }),
    contribute(ROOMS, "rhodes_island.dorm", {
      id: "dorm",
      name: "博士宿舍",
      exits: ["corridor"],
    }),
    contribute(ROOMS, "rhodes_island.corridor", {
      id: "corridor",
      name: "罗德岛走廊",
      exits: ["dorm", "office", "canteen"],
    }),
    contribute(ROOMS, "rhodes_island.office", {
      id: "office",
      name: "博士办公室",
      exits: ["corridor"],
    }),
    contribute(ROOMS, "rhodes_island.canteen", {
      id: "canteen",
      name: "罗德岛食堂",
      exits: ["corridor"],
    }),
    contribute(STAMINA_ROOMS, "rhodes_island.dorm", { roomId: "dorm", activities: ["sleep", "rest"] }),
    contribute(STAMINA_ROOMS, "rhodes_island.office", { roomId: "office", activities: ["rest", "work"] }),
    contribute(STAMINA_ROOMS, "rhodes_island.canteen", { roomId: "canteen", activities: ["rest", "meal"] }),
    contribute(CHARACTERS, "rhodes_island.amiya", {
      id: "amiya",
      name: "阿米娅",
      startRoom: "canteen",
      talkLines: [
        "博士，刚才整理完今天的日程，正好能和您多聊一会儿。",
        "博士，罗德岛的大家都很放心您坐镇在这里呢。",
        "博士，只要能和您这样聊聊天，再忙也不觉得累了。",
      ],
    }),
    contribute(CHARACTERS, "rhodes_island.kaltsit", {
      id: "kaltsit",
      name: "凯尔希",
      startRoom: "office",
      talkLines: [
        "博士，各部门的常规报告已经汇总完毕，没有异常情况。",
        "罗德岛的运转需要保持规律的节奏，你也别忘了留意自己的精力。",
        "既然你抽空过来，那我们就把近期的值守安排再核对一遍吧。",
      ],
    }),
    contribute(SCHEDULES, "rhodes_island.amiya", {
      characterId: "amiya",
      slots: [
        { from: 0, to: 420, room: "corridor", label: "夜间巡视" },
        { from: 420, to: 510, room: "canteen", label: "享用早餐" },
        { from: 510, to: 720, room: "office", label: "协助处理日常事务" },
        { from: 720, to: 810, room: "canteen", label: "享用午餐" },
        { from: 810, to: 1080, room: "office", label: "整理外勤简报" },
        { from: 1080, to: 1170, room: "canteen", label: "享用晚餐" },
        { from: 1170, to: 1320, room: "corridor", label: "巡视舰内走廊" },
        { from: 1320, to: 1440, room: "office", label: "整理次日日程" },
      ],
    }),
    contribute(SCHEDULES, "rhodes_island.kaltsit", {
      characterId: "kaltsit",
      slots: [
        { from: 0, to: 420, room: "corridor", label: "夜间巡查" },
        { from: 420, to: 540, room: "office", label: "核对舰务报告" },
        { from: 540, to: 720, room: "corridor", label: "巡检各部门通道" },
        { from: 720, to: 780, room: "canteen", label: "简餐" },
        { from: 780, to: 1050, room: "office", label: "审阅医疗与行动记录" },
        { from: 1050, to: 1140, room: "canteen", label: "晚餐" },
        { from: 1140, to: 1380, room: "office", label: "夜间值班" },
        { from: 1380, to: 1440, room: "corridor", label: "夜间巡查" },
      ],
    }),
  ],
});

export default rhodesIslandPlugin;
