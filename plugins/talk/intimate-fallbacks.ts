import type { NarrativePiece } from "@erark/protocol";

export type IntimateRefuseReason = "not_alone" | "mood" | "tired" | "trust";
export type IntimateEndReason = "voluntary" | "tired" | "privacy" | "left" | "mood" | "daily";

export interface IntimateFallback {
  readonly notice: string;
  readonly story?: readonly NarrativePiece[];
}

function withSpeech(notice: string, text: string, speaker: string, speech: string): IntimateFallback {
  return {
    notice,
    story: [
      { kind: "text", text },
      { kind: "speech", speaker, text: speech },
    ],
  };
}

export function inviteFallback(
  speaker: string,
  kind: "accept" | "refuse" | "interrupted",
  reason?: IntimateRefuseReason,
): IntimateFallback {
  if (kind === "interrupted") {
    return { notice: `${speaker}中途离开了房间，邀请只好暂告一段落。` };
  }
  if (kind === "accept") {
    return withSpeech(
      `你与${speaker}开始了只属于两人的亲密时光。`,
      `${speaker}确认只有你们两人后，温和地牵起你的手。`,
      speaker,
      "这里只有我们两个人……慢一点，按彼此都舒服的节奏来吧。",
    );
  }
  switch (reason) {
    case "not_alone":
      return withSpeech(
        `房间里还有旁人在场，${speaker}婉拒了你的邀请。`,
        `${speaker}略微示意门口与房间里的其他人，神色平静而克制。`,
        speaker,
        "这里现在还有旁人，等只有我们两个人的时候再说吧。",
      );
    case "tired":
      return withSpeech(
        `你看起来已经精疲力竭，${speaker}婉拒了邀请并劝你先休息。`,
        `${speaker}扶住你的肩头轻叹一声，把你稳稳按回座椅旁。`,
        speaker,
        "你已经太累了，博士。先好好休息恢复体力，以后有的是时间。",
      );
    case "mood":
      return withSpeech(
        `${speaker}眼下心绪未平，温和地婉拒了你的邀请。`,
        `${speaker}微微垂下视线，神色虽柔和却仍带着几分烦闷。`,
        speaker,
        "我现在心里还有些烦心事，暂时静不下心来……先陪我待一会儿吧。",
      );
    default:
      return withSpeech(
        `${speaker}希望等彼此状态更安稳些，婉拒了这次邀请。`,
        `${speaker}认真看着你，轻轻摇了摇头。`,
        speaker,
        "现在还不是最合适的时候，等我们彼此都更踏实些再说吧。",
      );
  }
}

export function waitStepFallback(speaker: string, step: number): IntimateFallback {
  if (step % 2 === 1) {
    return withSpeech(
      `你们在安静的私密房间里相依相伴，度过了温柔的五分钟。`,
      `室内灯光柔和，你们安静地靠在一起，彼此平稳的呼吸让时间缓缓流淌。`,
      speaker,
      "……不用急着说话，就这样靠在一起待一会儿，就让人很安心。",
    );
  }
  return withSpeech(
    `你们轻声低语、彼此依偎，又一起度过了安宁的五分钟。`,
    `${speaker}轻轻靠在你肩侧，指尖与你相扣，室内的气氛温暖而放松。`,
    speaker,
    "只要你随时想停下或者歇一会儿，直接告诉我就可以。",
  );
}

export function endFallback(speaker: string, reason: IntimateEndReason): IntimateFallback {
  switch (reason) {
    case "voluntary":
      return withSpeech(
        `你与${speaker}结束了亲密时光，整理好仪容回到日常节奏。`,
        `${speaker}替你理了理衣领，神情柔和。`,
        speaker,
        "今天就到这里吧。随时按自己的节奏停下，本来就是我们之间的默契。",
      );
    case "tired":
      return withSpeech(
        `彼此都已感到倦意，你与${speaker}温柔地结束了这段亲密时光。`,
        `察觉到疲惫渐深，${speaker}轻轻拍了拍你的手背，主动替你收好外套并结束了独处。`,
        speaker,
        "已经很累了，今天就到此为止吧。早点休息，别勉强自己。",
      );
    case "privacy":
      return withSpeech(
        `有人来到了房间里，你与${speaker}自然地结束了亲密独处，恢复日常状态。`,
        `门外传来脚步声，${speaker}神色很快恢复镇定，自然地与你拉开礼貌的距离。`,
        speaker,
        "有人过来了。我们先回到日常事务吧。",
      );
    case "left":
      return { notice: `${speaker}离开了房间，刚才的亲密时光随之结束。` };
    case "mood":
      return withSpeech(
        `状态与意愿发生了变化，你与${speaker}结束了刚才的亲密时光。`,
        `${speaker}轻轻起身整理好衣袖，神色回归克制。`,
        speaker,
        "先到这里吧，我们各自调整一下状态。",
      );
    default:
      return { notice: `你们结束了刚才的亲密独处，回到日常节奏中。` };
  }
}
