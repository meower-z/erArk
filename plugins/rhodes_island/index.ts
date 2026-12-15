import { contribute, definePlugin, type PluginDef } from "@erark/base";
import { CHARACTERS, ROOMS, worldPlugin } from "@erark/plugin-world";

export const rhodesIslandPlugin: PluginDef = definePlugin({
  id: "rhodes_island",
  requires: [worldPlugin],
  contributions: [
    contribute(ROOMS, "rhodes_island.dorm", {
      id: "dorm",
      name: "博士宿舍",
      exits: ["corridor"],
      tags: ["start", "sleep", "rest"],
    }),
    contribute(ROOMS, "rhodes_island.corridor", {
      id: "corridor",
      name: "罗德岛走廊",
      exits: ["dorm", "office", "canteen"],
      tags: [],
    }),
    contribute(ROOMS, "rhodes_island.office", {
      id: "office",
      name: "博士办公室",
      exits: ["corridor"],
      tags: ["rest", "work"],
    }),
    contribute(ROOMS, "rhodes_island.canteen", {
      id: "canteen",
      name: "罗德岛食堂",
      exits: ["corridor"],
      tags: ["rest", "meal"],
    }),
    contribute(CHARACTERS, "rhodes_island.amiya", {
      id: "amiya",
      name: "阿米娅",
      startRoom: "canteen",
      homeRoom: "office",
      talkLines: [
        "博士，刚才整理完今天的日程，正好能和您多聊一会儿。",
        "博士，罗德岛的大家都很放心您坐镇在这里呢。",
        "博士，只要能和您这样聊聊天，再忙也不觉得累了。",
      ],
      schedule: [
        { startMinute: 0, endMinute: 420, room: "corridor", activity: "夜间巡视" },
        { startMinute: 420, endMinute: 510, room: "canteen", activity: "享用早餐" },
        { startMinute: 510, endMinute: 720, room: "office", activity: "协助处理日常事务" },
        { startMinute: 720, endMinute: 810, room: "canteen", activity: "享用午餐" },
        { startMinute: 810, endMinute: 1080, room: "office", activity: "整理外勤简报" },
        { startMinute: 1080, endMinute: 1170, room: "canteen", activity: "享用晚餐" },
        { startMinute: 1170, endMinute: 1320, room: "corridor", activity: "巡视舰内走廊" },
        { startMinute: 1320, endMinute: 1440, room: "office", activity: "整理次日日程" },
      ],
    }),
    contribute(CHARACTERS, "rhodes_island.kaltsit", {
      id: "kaltsit",
      name: "凯尔希",
      startRoom: "office",
      homeRoom: "office",
      talkLines: [
        "博士，各部门的常规报告已经汇总完毕，没有异常情况。",
        "罗德岛的运转需要保持规律的节奏，你也别忘了留意自己的精力。",
        "既然你抽空过来，那我们就把近期的值守安排再核对一遍吧。",
      ],
      schedule: [
        { startMinute: 0, endMinute: 420, room: "corridor", activity: "夜间巡查" },
        { startMinute: 420, endMinute: 540, room: "office", activity: "核对舰务报告" },
        { startMinute: 540, endMinute: 720, room: "corridor", activity: "巡检各部门通道" },
        { startMinute: 720, endMinute: 780, room: "canteen", activity: "简餐" },
        { startMinute: 780, endMinute: 1050, room: "office", activity: "审阅医疗与行动记录" },
        { startMinute: 1050, endMinute: 1140, room: "canteen", activity: "晚餐" },
        { startMinute: 1140, endMinute: 1380, room: "office", activity: "夜间值班" },
        { startMinute: 1380, endMinute: 1440, room: "corridor", activity: "夜间巡查" },
      ],
    }),
  ],
});

export default rhodesIslandPlugin;
