import { contribute } from "@erark/base";
import { DIALOGUES, type DialogueEntry, TALK_ACTION } from "@erark/plugin-talk";

function line(
  characterId: "amiya" | "kaltsit",
  key: string,
  conditions: Omit<DialogueEntry, "characterId" | "pieces">,
  text: string,
  speech?: string,
) {
  const speaker = characterId === "amiya" ? "阿米娅" : "凯尔希";
  return contribute(DIALOGUES, `rhodes_island.${characterId}.${key}`, {
    ...conditions,
    characterId,
    pieces: speech
      ? [
          { kind: "text", text },
          { kind: "speech", speaker, text: speech },
        ]
      : [{ kind: "text", text }],
  });
}

export const kojo = [
  line(
    "amiya",
    "talk.general.1",
    { action: TALK_ACTION, minFavorability: 0 },
    "阿米娅合上手中的日程本，朝你露出安心的微笑。",
    "博士，今天的日程已经整理好了，有什么需要我先对接的吗？",
  ),
  line(
    "amiya",
    "talk.general.2",
    { action: TALK_ACTION, minFavorability: 0 },
    "阿米娅轻轻理了理手边的备忘录，认真地看着你。",
    "外勤干员们最近状态都很稳定，大家只要看到博士在舰桥和办公室坐镇，就会安心很多呢。",
  ),
  line(
    "amiya",
    "talk.general.3",
    { action: TALK_ACTION, minFavorability: 0 },
    "你们随口聊起了舰内近况，阿米娅的目光柔和下来。",
    "虽然偶尔还是会忙得团团转，但能像这样和博士聊上几句，心里就踏实多了。",
  ),
  line(
    "amiya",
    "talk.warm.1",
    { action: TALK_ACTION, minFavorability: 3 },
    "阿米娅歪了歪头，轻声说道。",
    "如果工作太多的话，请分给我一点吧。我也想成为博士可以依靠的人。",
  ),
  line(
    "amiya",
    "talk.warm.2",
    { action: TALK_ACTION, minFavorability: 3 },
    "谈到罗德岛的未来时，阿米娅的声音微微放轻，却格外坚定。",
    "虽然这也许是我的愿望，但我一直希望，罗德岛能成为大家的第二个故乡。",
  ),
  line(
    "amiya",
    "talk.close.1",
    { action: TALK_ACTION, minFavorability: 6 },
    "阿米娅望着你，眼底盛满毫无保留的信任。",
    "博士，无论接下来要面对怎样的路，我都会一直陪在您身边。我们说好了的。",
  ),
  line(
    "amiya",
    "talk.close.2",
    { action: TALK_ACTION, minFavorability: 6 },
    "阿米娅轻抚着手上的戒指，微笑着抬起头。",
    "凯尔希医生一直背负着太多东西，现在我长大了，也想和博士一起替她多分担一些。",
  ),
  line(
    "amiya",
    "talk.office",
    { action: TALK_ACTION, rooms: ["office"] },
    "阿米娅抱着一叠刚汇总好的简报放在桌角，探头看了看你。",
    "博士，今天信使们送来了新的情报。等您有空的时候，我们一起核对细节好吗？",
  ),
  line(
    "amiya",
    "talk.canteen",
    { action: TALK_ACTION, rooms: ["canteen"] },
    "食堂里飘着热腾腾的饭菜香气，阿米娅端着餐盘向你挥了挥手。",
    "博士也来吃饭吗？食堂的厨师们最近换了新菜式，趁热吃才好补充体力哦。",
  ),
  line(
    "amiya",
    "talk.night",
    { action: TALK_ACTION, periods: ["夜晚", "深夜"] },
    "夜色沉静，走廊外的灯光映在阿米娅略显倦意的眉眼上。",
    "已经这么晚了呢……博士，漫漫长夜之后总会迎来黎明，可今晚还是早点回去休息吧。",
  ),
  line(
    "amiya",
    "talk.tired",
    { action: TALK_ACTION, tired: true },
    "阿米娅注意到你眉间的倦色，连忙放轻了声音。",
    "博士，您的脸色看起来很累了。剩下的文件交给我整理就好，请一定先休息一会儿。",
  ),
  line(
    "kaltsit",
    "talk.general.1",
    { action: TALK_ACTION, minFavorability: 0 },
    "凯尔希从手中的报告上抬起视线，草绿色的眼眸冷静地审视着你。",
    "各部门的常规报告已经汇总完毕，没有异常。如果你没有其他要事，就按计划推进今天的工作。",
  ),
  line(
    "kaltsit",
    "talk.general.2",
    { action: TALK_ACTION, minFavorability: 0 },
    "凯尔希停下脚步，语调平淡而克制。",
    "罗德岛的运转依靠的是规律与秩序，而不是一时兴起的冲动。留意好你自己的精力分配。",
  ),
  line(
    "kaltsit",
    "talk.general.3",
    { action: TALK_ACTION, minFavorability: 0 },
    "凯尔希简短地翻过一页医疗记录。",
    "既然你抽空过来了，正好把近期的值守排班再确认一遍。",
  ),
  line(
    "kaltsit",
    "talk.warm.1",
    { action: TALK_ACTION, minFavorability: 3 },
    "凯尔希难得停下手里的笔，语气比往常缓和了些许。",
    "阿米娅最近的状态稳重了不少。有你在她身边分担，她的肩膀确实轻松了一些。",
  ),
  line(
    "kaltsit",
    "talk.warm.2",
    { action: TALK_ACTION, minFavorability: 3 },
    "凯尔希看着你，沉默片刻后轻轻点头。",
    "能记住自己该做的事，也能在需要时停下来调整节奏——你比我最初预想的更适应这里。",
  ),
  line(
    "kaltsit",
    "talk.close.1",
    { action: TALK_ACTION, minFavorability: 6 },
    "凯尔希放缓了语速，眼底的戒备几乎消散殆尽。",
    "大地上的生命总是顽强而脆弱。既然你选择留在这里守护罗德岛，那接下来的路，我们就继续并肩走下去吧。",
  ),
  line(
    "kaltsit",
    "talk.close.2",
    { action: TALK_ACTION, minFavorability: 6 },
    "凯尔希微微颔首，难得流露出一丝柔和。",
    "谢谢你，博士，替我接下了这么多本该由我独自面对的事务。",
  ),
  line(
    "kaltsit",
    "talk.office",
    { action: TALK_ACTION, rooms: ["office"] },
    "凯尔希将一份医疗与后勤简报整齐地摆在办公桌上。",
    "罗德岛的核心始终是医疗部门。无论外勤如何扩张，不要忽视后方的诊疗与药物储备。",
  ),
  line(
    "kaltsit",
    "talk.canteen",
    { action: TALK_ACTION, rooms: ["canteen"] },
    "凯尔希端着一杯黑咖啡坐在靠窗的角落，淡淡地瞥了你一眼。",
    "按时进食是维持基础判断力的前提。别指望单靠咖啡撑过一整天。",
  ),
  line(
    "kaltsit",
    "talk.night",
    { action: TALK_ACTION, periods: ["夜晚", "深夜"] },
    "深夜的舱室格外安静，凯尔希一边整理值班记录一边看向你。",
    "与矿石病的赛跑从不区分昼夜，但人的身体有极限。今天的事务先到此为止，回宿舍休息吧。",
  ),
  line(
    "kaltsit",
    "talk.tired",
    { action: TALK_ACTION, tired: true },
    "凯尔希皱了皱眉，直接按住了你准备拿文件的手。",
    "你的专注力已经明显下降了。立刻停手去休息，这是医疗负责人的医嘱。",
  ),
  line(
    "amiya",
    "react.work",
    { action: "stamina.work" },
    "埋头处理公务时，你一抬头正好对上阿米娅关切的目光，她悄悄把一杯温热的咖啡放到你手边。",
    "博士辛苦啦，累了的话记得稍微歇一会儿哦。",
  ),
  line(
    "amiya",
    "react.meal",
    { action: "stamina.meal" },
    "阿米娅坐在桌对面陪你一起吃完了这顿饭，聊起食堂的新菜式，气氛轻松了不少。",
    "和博士一起吃饭，总觉得饭菜都更香了呢。",
  ),
  line(
    "amiya",
    "react.rest",
    { action: "stamina.rest" },
    "你靠在椅背上闭目养神时，阿米娅放轻了翻动文件的声音，静静守在一旁。",
  ),
  line(
    "kaltsit",
    "react.work",
    { action: "stamina.work" },
    "凯尔希在一旁同步核对着医疗部门的批复，顺手将整理好的附件递到你面前。",
    "效率不错。把这两份签完，上午的积压就能清掉大半。",
  ),
  line("kaltsit", "react.meal", { action: "stamina.meal" }, "凯尔希安静地用完简餐，临起身前顺手帮你续了半杯温水。"),
  line(
    "kaltsit",
    "react.rest",
    { action: "stamina.rest" },
    "凯尔希起身接了杯咖啡，也顺带递给你一杯，随后在你身旁坐下片刻。",
    "十五分钟的静休足够让神经缓过来。别急着立刻回去看文件。",
  ),
];
