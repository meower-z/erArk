import { contribute } from "@erark/base";
import { STORY_EVENTS } from "@erark/plugin-talk";

export const events = [
  contribute(STORY_EVENTS, "rhodes_island.event.day2_morning", {
    minDay: 2,
    periods: ["清晨", "上午"],
    rooms: ["dorm", "corridor"],
    notice: "【日常事件】新的一天",
    story: [
      {
        kind: "text",
        text: "经过一整晚的休整，罗德岛清晨的走廊重新热闹起来。门外传来轻快的敲门声，阿米娅探进头来向你问好。",
      },
      {
        kind: "speech",
        speaker: "阿米娅",
        text: "早安，博士！昨晚睡得好吗？今天罗德岛也一切如常，吃完早饭我们就开始新一天的工作吧。",
      },
    ],
  }),
  contribute(STORY_EVENTS, "rhodes_island.event.amiya_fav3", {
    characterId: "amiya",
    minFavorability: 3,
    notice: "【干员事件】阿米娅的咖啡",
    story: [
      { kind: "text", text: "刚结束一段忙碌，阿米娅端着两杯刚泡好的热咖啡走了过来，小心翼翼地递给你一杯。" },
      {
        kind: "speech",
        speaker: "阿米娅",
        text: "博士，您最近处理了好多事务呢。我学会了您习惯的口味，稍微歇一会儿再继续吧。",
      },
      { kind: "text", text: "杯壁传来的温度驱散了些许倦意，阿米娅在一旁安心地笑了。" },
    ],
  }),
  contribute(STORY_EVENTS, "rhodes_island.event.amiya_fav6", {
    characterId: "amiya",
    minFavorability: 6,
    notice: "【干员事件】罗德岛的约定",
    story: [
      { kind: "text", text: "闲聊渐深，阿米娅停下脚步，望着窗外缓缓掠过的荒原轮廓，声音轻而笃定。" },
      {
        kind: "speech",
        speaker: "阿米娅",
        text: "以前总觉得，要靠自己一个人撑起大家的期待。可现在只要回头看见博士在，就会觉得前方的路不再那么遥远。",
      },
      { kind: "speech", speaker: "阿米娅", text: "博士，谢谢您一直都在。罗德岛一定会成为大家真正的家。" },
    ],
  }),
  contribute(STORY_EVENTS, "rhodes_island.event.kaltsit_fav3", {
    characterId: "kaltsit",
    minFavorability: 3,
    notice: "【干员事件】凯尔希的医嘱",
    story: [
      {
        kind: "text",
        text: "你正准备翻开下一份批文，一只修长的手忽然轻轻按在了你的手背上。凯尔希神色平静，语气却不容置疑。",
      },
      {
        kind: "speech",
        speaker: "凯尔希",
        text: "休息十五分钟，站起来活动一下肩颈，呼吸点新鲜空气。过度透支换不来更高的决策质量。",
      },
      { kind: "text", text: "她难得没有继续长篇说教，只是递过来一杯温水，静静等你缓过神来。" },
    ],
  }),
  contribute(STORY_EVENTS, "rhodes_island.event.kaltsit_fav6", {
    characterId: "kaltsit",
    minFavorability: 6,
    notice: "【干员事件】并肩而行",
    story: [
      { kind: "text", text: "审阅完最后一份报告后，凯尔希合上文件夹，破天荒地没有立刻转身离开。" },
      {
        kind: "speech",
        speaker: "凯尔希",
        text: "曾经有很长一段时间，我习惯了把所有后果都一个人扛下来。直到最近，我才重新确信，把后背交给你并非赌博。",
      },
      { kind: "speech", speaker: "凯尔希", text: "晚安，博士——或者说，明天也请多指教。" },
    ],
  }),
];
