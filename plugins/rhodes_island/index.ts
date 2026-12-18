import { contribute, definePlugin, type PluginDef } from "@erark/base";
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
  ],
});

export default rhodesIslandPlugin;
