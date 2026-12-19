import { defineView, type ViewKey } from "@erark/protocol";

export const TALK_LABEL = "聊天";
export const TALK_ACTION = "talk.talk";

export const STROKE_ACTION = "talk.stroke";
export const STROKE_LABEL = "身体接触";

export const MASSAGE_ACTION = "talk.massage";
export const MASSAGE_LABEL = "按摩";

export const APOLOGIZE_ACTION = "talk.apologize";
export const APOLOGIZE_LABEL = "道歉";

export const LISTEN_COMPLAINT_ACTION = "talk.listen_complaint";
export const LISTEN_COMPLAINT_LABEL = "听牢骚";

export const GIVE_GIFT_ACTION = "talk.give_gift";
export const GIVE_GIFT_LABEL = "赠送礼物";

export const HAND_IN_HAND_ACTION = "talk.hand_in_hand";
export const HAND_IN_HAND_LABEL = "牵手";

export const EMBRACE_ACTION = "talk.embrace";
export const EMBRACE_LABEL = "拥抱";

export const KISS_ACTION = "talk.kiss";
export const KISS_LABEL = "亲吻";

export const CONFESSION_ACTION = "talk.confession";
export const CONFESSION_LABEL = "告白";

export const INVITE_H_ACTION = "talk.invite_h";
export const INVITE_H_LABEL = "邀请H";

export const H_WAIT_ACTION = "talk.h_wait";
export const H_WAIT_LABEL = "等待五分钟";

export const END_H_ACTION = "talk.end_h";
export const END_H_LABEL = "结束H";

export const INTIMATE_STATUS = "亲密中";

export type IntimateView = {
  readonly partner: string | null;
  readonly roomId: string | null;
  readonly steps: number;
};

export const INTIMATE_VIEW: ViewKey<IntimateView> = defineView<IntimateView>("talk.intimate");

export type MoodState = "good" | "calm" | "upset" | "angry";
export type RelationshipStage = "colleague" | "close" | "affection" | "lover";
export type RoomPrivacy = "public" | "quiet" | "private";
export type InteractionOutcome = "accept" | "refuse" | "leave";

export type RelationActionId =
  | typeof GIVE_GIFT_ACTION
  | typeof LISTEN_COMPLAINT_ACTION
  | typeof APOLOGIZE_ACTION
  | typeof STROKE_ACTION
  | typeof MASSAGE_ACTION
  | typeof HAND_IN_HAND_ACTION
  | typeof EMBRACE_ACTION
  | typeof KISS_ACTION
  | typeof CONFESSION_ACTION;

export const RELATION_ACTIONS: readonly { readonly action: RelationActionId; readonly label: string }[] = [
  { action: GIVE_GIFT_ACTION, label: GIVE_GIFT_LABEL },
  { action: LISTEN_COMPLAINT_ACTION, label: LISTEN_COMPLAINT_LABEL },
  { action: APOLOGIZE_ACTION, label: APOLOGIZE_LABEL },
  { action: STROKE_ACTION, label: STROKE_LABEL },
  { action: MASSAGE_ACTION, label: MASSAGE_LABEL },
  { action: HAND_IN_HAND_ACTION, label: HAND_IN_HAND_LABEL },
  { action: EMBRACE_ACTION, label: EMBRACE_LABEL },
  { action: KISS_ACTION, label: KISS_LABEL },
  { action: CONFESSION_ACTION, label: CONFESSION_LABEL },
];

const ADULT_RELATION_ACTIONS: ReadonlySet<string> = new Set([
  STROKE_ACTION,
  MASSAGE_ACTION,
  HAND_IN_HAND_ACTION,
  EMBRACE_ACTION,
  KISS_ACTION,
  CONFESSION_ACTION,
]);

export function isAdultRelationAction(action: string): boolean {
  return ADULT_RELATION_ACTIONS.has(action);
}

export function isIntimateAction(action: string): boolean {
  return (
    action === INVITE_H_ACTION ||
    action.startsWith(`${INVITE_H_ACTION}.`) ||
    action === H_WAIT_ACTION ||
    action === END_H_ACTION ||
    action.startsWith(`${END_H_ACTION}.`)
  );
}

export function talkChoiceId(id: string) {
  return `${TALK_ACTION}.${id}`;
}

export function relationChoiceId(action: RelationActionId, target: string) {
  return `${action}.${target}`;
}

export function inviteHChoiceId(target: string) {
  return `${INVITE_H_ACTION}.${target}`;
}

export function hWaitChoiceId(target: string) {
  return `${H_WAIT_ACTION}.${target}`;
}

export function endHChoiceId(target: string) {
  return `${END_H_ACTION}.${target}`;
}
