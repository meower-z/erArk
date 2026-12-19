import { contribute } from "@erark/base";
import {
  DIALOGUES,
  type DialogueEntry,
  END_H_ACTION,
  H_WAIT_ACTION,
  INVITE_H_ACTION,
  RELATION_PROFILES,
} from "@erark/plugin-talk";

function kaltsitLine(
  key: string,
  conditions: Omit<DialogueEntry, "characterId" | "pieces">,
  text: string,
  speech: string,
) {
  return contribute(DIALOGUES, `rhodes_island.kaltsit.${key}`, {
    ...conditions,
    characterId: "kaltsit",
    pieces: [
      { kind: "text", text },
      { kind: "speech", speaker: "凯尔希", text: speech },
    ],
  });
}

export const intimateContent = [
  contribute(RELATION_PROFILES, "rhodes_island.player", {
    characterId: "player",
    adult: true,
    romanceEligible: true,
  }),

  // Kal'tsit: explicit adult consensual H-cycle dialogue (non-explicit)
  kaltsitLine(
    "invite_h.accept",
    { action: INVITE_H_ACTION, outcome: "accept" },
    "凯尔希静静凝视着你，牵起你的手，神情温柔而笃定。",
    "这里只有我们两个人。既然你开口了，这段时间就完全属于我们……按彼此舒服的节奏慢慢来，博士。",
  ),
  kaltsitLine(
    "invite_h.refuse.not_alone",
    { action: `${INVITE_H_ACTION}.not_alone`, outcome: "refuse" },
    "凯尔希淡淡瞥了眼房间里的旁人与门外动静，语气平静而克制。",
    "现在并非独处的时候，博士。等只剩我们两个人再说吧。",
  ),
  kaltsitLine(
    "invite_h.refuse.tired",
    { action: `${INVITE_H_ACTION}.tired`, outcome: "refuse" },
    "凯尔希轻扣住你的手腕片刻，眉头微蹙，把你稳稳按回座椅旁。",
    "你的精力已经明显透支了。作为医疗负责人，我现在只批准你去休息，改日再谈。",
  ),
  kaltsitLine(
    "invite_h.refuse.mood",
    { action: `${INVITE_H_ACTION}.mood`, outcome: "refuse" },
    "凯尔希合上手边的病历轻叹一声，神色并未动怒，眼底却仍带着倦意。",
    "手头的烦闷还没完全散去，我现在静不下心来。先陪我坐一会儿吧。",
  ),
  kaltsitLine(
    "invite_h.refuse.trust",
    { action: `${INVITE_H_ACTION}.trust`, outcome: "refuse" },
    "凯尔希目光沉静地看着你，轻轻摇了摇头。",
    "不必急于一时，博士。等彼此的心境都更安稳踏实些再说。",
  ),
  kaltsitLine(
    "h_wait.1",
    { action: H_WAIT_ACTION, outcome: "accept" },
    "室内灯光柔和，凯尔希安静地靠在你身侧，彼此平稳的呼吸让紧绷的神经渐渐舒展。",
    "……很少有能彻底放下防备的时刻。就这样静静待在一起，已经足够让人安心了。",
  ),
  kaltsitLine(
    "h_wait.2",
    { action: H_WAIT_ACTION, outcome: "accept" },
    "凯尔希指尖轻轻回握着你的手，语调比平日低缓了许多，带着只向你展露的柔软。",
    "如果觉得累了，或者想随时停下来，直接开口就好。我一直都在听你的节奏。",
  ),
  kaltsitLine(
    "end_h.voluntary",
    { action: END_H_ACTION, outcome: "accept" },
    "凯尔希替你理了理领口，神情温和而从容。",
    "今天就到这里吧。能够随时停下、从容回到日常，本来就是彼此信任的证明。",
  ),
  kaltsitLine(
    "end_h.tired",
    { action: `${END_H_ACTION}.tired`, outcome: "accept" },
    "察觉到彼此呼吸渐沉、倦意涌上，凯尔希轻轻替你拢好外套，温和地结束了独处。",
    "精力消耗得差不多了。今天就到此为止，早点歇息吧，博士。",
  ),
  kaltsitLine(
    "end_h.privacy",
    { action: `${END_H_ACTION}.privacy`, outcome: "accept" },
    "门外传来脚步声与进门的动静，凯尔希迅速恢复一贯的镇定，自然地与你拉开礼貌的距离。",
    "有人过来了。先回到日常事务吧，博士。",
  ),
];
