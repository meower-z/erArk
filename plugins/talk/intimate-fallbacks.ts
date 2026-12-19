export type IntimateRefuseReason = "not_alone" | "mood" | "tired" | "trust";
export type IntimateEndReason = "voluntary" | "tired" | "limit" | "privacy" | "left" | "mood" | "daily";

export function inviteNotice(
  speaker: string,
  kind: "accept" | "refuse" | "interrupted",
  reason?: IntimateRefuseReason,
): string {
  if (kind === "interrupted") {
    return `${speaker}中途离开了房间，邀请只好暂告一段落。`;
  }
  if (kind === "accept") {
    return `你与${speaker}开始了只属于两人的亲密时光。`;
  }
  switch (reason) {
    case "not_alone":
      return `房间里还有旁人在场，并非独处，${speaker}婉拒了你的邀请。`;
    case "tired":
      return `你看起来已经精疲力竭，${speaker}婉拒了邀请并劝你先休息。`;
    case "mood":
      return `${speaker}眼下心绪未平，婉拒了你的邀请。`;
    default:
      return `${speaker}希望等彼此状态更安稳些，婉拒了这次邀请。`;
  }
}

export function waitStepNotice(speaker: string): string {
  return `等待了五分钟，你与${speaker}仍在亲密独处中。`;
}

export function endNotice(speaker: string, reason: IntimateEndReason): string {
  switch (reason) {
    case "voluntary":
      return `你与${speaker}结束了亲密时光，回到日常节奏。`;
    case "tired":
      return `你已体力耗尽，与${speaker}结束了这段亲密时光。`;
    case "limit":
      return `本轮亲密独处已达回合上限，你与${speaker}结束了这段时光，回到日常节奏。`;
    case "privacy":
      return `有人来到了房间里，你与${speaker}结束了亲密独处，恢复日常状态。`;
    case "left":
      return `${speaker}离开了房间，刚才的亲密时光随之结束。`;
    case "mood":
      return `状态与意愿发生了变化，你与${speaker}结束了刚才的亲密时光。`;
    default:
      return `你们结束了刚才的亲密独处，回到日常节奏中。`;
  }
}
